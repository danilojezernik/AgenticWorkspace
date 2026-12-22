"""Git actions: stage, unstage, commit, fetch, pull, push, merge. Each is started only by the user; nothing runs
through a shell.

Force push, reset, clean and branch deletion do NOT exist here."""
from __future__ import annotations

import re
from dataclasses import dataclass

from agenticworkspace.core import proc
from agenticworkspace.git import branches
from agenticworkspace.git.errors import GitError, bad_name, classify, classify_text
from agenticworkspace.git.runner import GitRunner, for_project, nul_paths
from agenticworkspace.git.status import get_status
from agenticworkspace.i18n import t, tn
from agenticworkspace.projects.service import ProjectContext

NET_TIMEOUT = 180


@dataclass(frozen=True)
class ActionResult:
    """Outcome of a Git action for a notice: a short message, Git's original output and an optional second line."""
    action: str
    summary: str                 # short message for the user
    output: str = ""             # Git's original output (bottom panel)
    caption: str = ""            # second line of the notice (e.g. id and subject of a commit)


@dataclass(frozen=True)
class PushPlan:
    """What push would do with the current branch: upstream, remotes, commits ahead of upstream and known remote
    branches."""
    branch: str | None
    upstream: str | None
    remotes: list[str]
    needs_upstream: bool
    ahead: int | None = None            # commits ahead of upstream (None = no upstream or unknown)
    remote_branches: tuple[str, ...] = ()   # known remote branches (`origin/dev`, from refs/remotes; without `HEAD`)

    def _owner(self, name: str) -> str | None:
        """The remote `origin/dev` belongs to; longest match, because a remote name can contain `/`."""
        return next((r for r in sorted(self.remotes, key=len, reverse=True) if name.startswith(r + "/")), None)

    @property
    def upstream_remote(self) -> str | None:
        """The upstream's remote (`origin` from `origin/dev`)."""
        return self._owner(self.upstream) if self.upstream else None

    def branches_on(self, remote: str) -> list[str]:
        """Names of the branches we know on `remote` (without the remote prefix), alphabetically."""
        return sorted((b[len(remote) + 1:] for b in self.remote_branches if self._owner(b) == remote), key=str.lower)

    def is_new(self, remote: str, target: str) -> bool:
        """Push creates a branch: `target` is not among the known branches of `remote` (state at the last fetch)."""
        return target not in self.branches_on(remote)

    def default_target(self, remote: str) -> str | None:
        """Default target branch: the upstream on the upstream's remote, else the local branch name."""
        return self.target_branch if remote == self.upstream_remote else self.branch

    @property
    def default_remote(self) -> str | None:
        return self.upstream_remote or ("origin" if "origin" in self.remotes else
                                        (self.remotes[0] if self.remotes else None))

    @property
    def target_branch(self) -> str | None:
        """Branch name on the remote: from the upstream, else the same as the local one."""
        remote = self.upstream_remote
        if self.upstream and remote:
            return self.upstream[len(remote) + 1:]
        return self.branch


@dataclass(frozen=True)
class OutgoingCommit:
    """A commit the push target does not have yet (a row of the "Push commits" window)."""
    sha: str
    short: str
    author: str
    time: int                           # unix (author time)
    subject: str
    parents: tuple[str, ...] = ()       # full parent ids (for "Push up to this commit" on merge commits)


_UNMATCHED = re.compile(r"pathspec '(.*?)' did not match")


def _run_paths(git: GitRunner, args: list[str], paths: list[str]) -> None:
    """A command with paths over stdin. A name that is not UTF-8 shows as "�" in the status and Git cannot find it: an
    explanation instead of the raw "pathspec … did not match" — only for a path Git really names in the error ("�" can
    also be part of a real name)."""
    try:
        git.run(args, stdin=nul_paths(paths))
    except GitError as exc:
        unmatched = _UNMATCHED.findall(f"{exc.message}\n{exc.detail}")
        bad = next((p for p in unmatched if "�" in p and p in paths), None)
        if bad is not None:
            raise bad_name(bad) from exc
        raise


def _bad_in_index(git: GitRunner, paths: list[str]) -> str | None:
    """A path from `paths` that is in the index under a name that is not UTF-8 (Git is called only if some path has
    "�")."""
    if not any("�" in p for p in paths):
        return None
    bad = set()
    for raw in git.run(["ls-files", "-z"]).stdout.split(b"\0"):
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            bad.add(raw.decode("utf-8", errors="replace"))
    return next((p for p in paths if p in bad), None)


def redacted_output(result) -> str:
    """Git output for "Messages": credentials (URL with a token, `remote:` lines) masked."""
    return proc.redact(result.text() + "\n" + result.error_text()).strip()


# --- stage / unstage ----------------------------------------------------------------------------------------------

def stage(ctx: ProjectContext, paths: list[str], git: GitRunner | None = None) -> ActionResult:
    """`git add -A` for the chosen paths; the paths go over stdin (NUL), not as command arguments."""
    git = for_project(ctx, git)
    if not paths:
        return ActionResult("stage", t("git.stage.none"))
    _run_paths(git, ["add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul"], paths)
    return ActionResult("stage", t("git.stage.done", n=len(paths)))


def stage_all(ctx: ProjectContext, git: GitRunner | None = None) -> ActionResult:
    git = for_project(ctx, git)
    git.run(["add", "-A"])
    return ActionResult("stage", t("git.stage.all"))


def unstage(ctx: ProjectContext, paths: list[str], git: GitRunner | None = None) -> ActionResult:
    """Removes the chosen paths from the stage: `restore --staged`, before the first commit (no HEAD) `rm --cached`."""
    git = for_project(ctx, git)
    if not paths:
        return ActionResult("unstage", t("git.unstage.none"))
    if branches.has_commits(git):
        _run_paths(git, ["restore", "--staged", "--pathspec-from-file=-", "--pathspec-file-nul"], paths)
    else:                                                       # the first commit does not exist yet: no HEAD
        bad = _bad_in_index(git, paths)                         # --ignore-unmatch would silently skip such a path
        if bad is not None:
            raise bad_name(bad)
        _run_paths(git, ["rm", "--cached", "-r", "-q", "--ignore-unmatch", "--pathspec-from-file=-",
                         "--pathspec-file-nul"], paths)
    return ActionResult("unstage", t("git.unstage.done", n=len(paths)))


def unstage_all(ctx: ProjectContext, git: GitRunner | None = None) -> ActionResult:
    """Empties the staging area; before the first commit (no HEAD) with `rm --cached`."""
    git = for_project(ctx, git)
    if branches.has_commits(git):
        git.run(["restore", "--staged", "--", "."])
    else:
        git.run(["rm", "--cached", "-r", "-q", "--ignore-unmatch", "--", "."])
    return ActionResult("unstage", t("git.unstage.all"))


# --- commit -------------------------------------------------------------------------------------------------------

def commit(ctx: ProjectContext, message: str, git: GitRunner | None = None) -> ActionResult:
    """Commit from staged changes only (no `-a`). The message goes over stdin."""
    git = for_project(ctx, git)
    message = (message or "").strip()
    if not message:
        raise GitError("empty_message", t("git.error.empty_message"), t("git.commit.describe_hint"))
    if not get_status(ctx, git).staged:
        raise GitError("nothing", t("git.commit.nothing_staged"), t("git.error.nothing_hint"))
    result = git.run(["commit", "-F", "-"], stdin=message.encode("utf-8"))
    first = result.text().strip().splitlines()[0] if result.text().strip() else t("git.commit.done")
    return ActionResult("commit", t("git.commit.done_summary", summary=first), redacted_output(result))


# --- fetch / pull / push ------------------------------------------------------------------------------------------

def fetch(ctx: ProjectContext, git: GitRunner | None = None) -> ActionResult:
    """`fetch --all --prune` for all remotes; without a remote the same error as in Git."""
    git = for_project(ctx, git)
    if not branches.remotes(ctx, git):
        raise classify_text("fatal: No remote repository specified")
    result = git.run(["fetch", "--all", "--prune"], timeout=NET_TIMEOUT)
    out = redacted_output(result)
    return ActionResult("fetch", t("git.fetch.done") if out else t("git.fetch.done_nothing"), out)


def pull_mode(ctx: ProjectContext, git: GitRunner | None = None) -> str:
    """Pull mode from the configuration: `rebase` (pull.rebase = true/merges/interactive/…) or `merge` (default)."""
    git = for_project(ctx, git)
    value = git.run(["config", "--get", "pull.rebase"], check=False).text().strip().lower()
    return "rebase" if value and value not in ("false", "0", "no", "off") else "merge"


def pull(ctx: ProjectContext, git: GitRunner | None = None) -> ActionResult:
    """Pull with an explicit mode from the configuration — never an unexpected rebase."""
    git = for_project(ctx, git)
    st = get_status(ctx, git)
    if st.detached or not st.branch:
        raise GitError("detached", t("git.error.detached"), t("git.error.detached_pull_hint"))
    if not branches.remotes(ctx, git):
        raise classify_text("fatal: No remote repository specified")
    if not st.upstream:
        raise classify_text("There is no tracking information for the current branch.")
    mode = pull_mode(ctx, git)
    result = git.run(["pull", "--rebase" if mode == "rebase" else "--no-rebase", "--no-edit"],
                     timeout=NET_TIMEOUT, check=False)
    if result.code != 0:
        raise classify(result)
    out = redacted_output(result)
    mode = "rebase" if mode == "rebase" else "merge"
    done = t("git.pull.up_to_date", mode=mode) if "up to date" in out.lower() else t("git.pull.done", mode=mode)
    return ActionResult("pull", done, out)


def push_plan(ctx: ProjectContext, git: GitRunner | None = None) -> PushPlan:
    """Push plan from the status of the current branch and the known remote refs (no network)."""
    git = for_project(ctx, git)
    st = get_status(ctx, git)
    rem = list(branches.remotes(ctx, git))
    refs = git.run(["for-each-ref", "--format=%(refname)", "refs/remotes"]).text() if rem else ""
    known = tuple(r[len("refs/remotes/"):] for r in (x.strip() for x in refs.split("\n"))
                  if r.startswith("refs/remotes/") and not r.endswith("/HEAD"))
    return PushPlan(st.branch, st.upstream, rem, needs_upstream=bool(st.branch and not st.upstream),
                    ahead=st.ahead if st.upstream else None, remote_branches=known)


def _check_remote(plan: PushPlan, remote: str) -> str:
    if remote not in plan.remotes or remote.startswith("-"):
        raise GitError("no_remote", t("git.push.no_remote", remote=remote), t("git.push.no_remote_hint"))
    return remote


_REF_FORBIDDEN = "~^:?*[\\"


def target_problem(name: str) -> str:
    """Why the target branch name on the remote is not valid (empty = it is): the rules of `git check-ref-format
    --branch`, no leading `-` (it does not become a command option) and no `HEAD`. Without calling Git — also for live
    checking in the window."""
    if not name:
        return t("git.push.target.empty")
    if name.startswith("-"):
        return t("git.push.target.dash")
    if any(ch.isspace() for ch in name):
        return t("git.push.target.space")
    bad = next((ch for ch in name if ord(ch) < 32 or ord(ch) == 127 or ch in _REF_FORBIDDEN), None)
    if bad is not None:
        return t("git.push.target.char", char=bad) if bad.isprintable() else t("git.push.target.control")
    if ".." in name or "@{" in name:
        return t("git.push.target.char", char=".." if ".." in name else "@{")
    if name in ("@", "HEAD"):
        return t("git.push.target.reserved", name=name)
    if name.startswith("/") or name.endswith("/") or "//" in name:
        return t("git.push.target.slash")
    if name.endswith("."):
        return t("git.push.target.dot_end")
    if any(part.startswith(".") for part in name.split("/")):
        return t("git.push.target.dot_part")
    if any(part.endswith(".lock") for part in name.split("/")):
        return t("git.push.target.lock")
    return ""


def check_target(name: str | None) -> str:
    """A valid push target branch name or GitError("bad_branch") with the reason."""
    problem = target_problem(name or "")
    if problem:
        raise GitError("bad_branch", t("git.push.target.bad"), problem)
    return name or ""


def _outgoing(git: GitRunner, plan: PushPlan, remote: str, target: str, head: str = "HEAD", *,
              limit: int = 200) -> list[OutgoingCommit]:
    """Commits from `head` back that `remote`/`target` does not have yet (newest first)."""
    if (plan.upstream and plan.upstream_remote == remote and target == plan.target_branch
            and branches.probe(git, ["rev-parse", "--verify", "-q", "@{upstream}"])):
        rng = [f"@{{upstream}}..{head}"]
    elif branches.probe(git, ["rev-parse", "--verify", "-q", f"refs/remotes/{remote}/{target}"]):
        rng = [f"refs/remotes/{remote}/{target}..{head}"]
    else:                                       # the branch is not on the remote yet: everything no remote ref contains
        rng = [head, "--not", f"--remotes={remote}"]
    out = git.run(["log", "--format=%H%x00%h%x00%an%x00%at%x00%P%x00%s", f"--max-count={int(limit)}", *rng,
                   "--"]).text()
    commits = []
    for line in out.split("\n"):        # not splitlines(): it also breaks on \x0b, \x0c, \x85 in a commit subject
        p = line.rstrip("\r").split("\0")
        if len(p) == 6:
            commits.append(OutgoingCommit(p[0], p[1], p[2], int(p[3] or 0), p[5], tuple(p[4].split())))
    return commits


def outgoing(ctx: ProjectContext, remote: str | None = None, target: str | None = None, *, limit: int = 200,
             git: GitRunner | None = None) -> list[OutgoingCommit]:
    """Commits of the current branch that `remote`/`target` does not have yet (newest first) — what push will send.
    `target` defaults to the upstream on the upstream's remote, else the local branch name. Read only."""
    git = for_project(ctx, git)
    plan = push_plan(ctx, git)
    if plan.branch is None or not plan.remotes or not branches.has_commits(git):
        return []
    remote = _check_remote(plan, remote or plan.default_remote or "")
    return _outgoing(git, plan, remote, check_target(target or plan.default_target(remote)), limit=limit)


def push(ctx: ProjectContext, *, set_upstream: bool = False, remote: str | None = None, tags: bool = False,
         target: str | None = None, upto: str | None = None, git: GitRunner | None = None) -> ActionResult:
    """A plain push (never force) of the current branch to `remote`/`target`: `git push <remote>
    refs/heads/<branch>:refs/heads/<target>`. Without an upstream push refuses with `no_upstream`; the caller offers
    `set_upstream=True` (the upstream becomes `<remote>/<target>`). Another remote or target does not change the
    upstream. `tags`: `--follow-tags`. `upto`: sends only up to this commit (it must be among the commits to push). When
    there is nothing to send, it refuses with `nothing_to_push`."""
    git = for_project(ctx, git)
    plan = push_plan(ctx, git)
    if plan.branch is None:
        raise GitError("detached", t("git.error.detached"), t("git.error.detached_push_hint"))
    if not plan.remotes:
        raise classify_text("fatal: No configured push destination.")
    if plan.needs_upstream and not set_upstream:
        raise classify_text("fatal: The current branch has no upstream branch.")
    rem = _check_remote(plan, remote or plan.default_remote or "")
    dest = check_target(target or plan.default_target(rem))
    where = f"{rem}/{dest}"
    if not branches.has_commits(git):
        raise GitError("nothing_to_push", t("git.push.nothing"), t("git.error.first_commit_hint"))
    pending = _outgoing(git, plan, rem, dest)
    # a new target branch with no new commits (all already on the remote) is still created, e.g. a fresh branch
    if not pending and branches.probe(git, ["rev-parse", "--verify", "-q", f"refs/remotes/{rem}/{dest}"]):
        raise GitError("nothing_to_push", t("git.push.nothing"), t("git.push.same_hint", branch=plan.branch,
                                                                     where=where))
    src = f"refs/heads/{plan.branch}"
    if upto is not None and (not pending or upto != pending[0].sha):
        if upto not in {c.sha for c in pending}:
            raise GitError("bad_commit", t("git.push.bad_upto"), t("git.push.bad_upto_hint"))
        src = upto
        pending = _outgoing(git, plan, rem, dest, upto)
    args = ["push", *(["--follow-tags"] if tags else []),
            *(["--set-upstream"] if set_upstream and src != upto else []), rem, f"{src}:refs/heads/{dest}"]
    result = git.run(args, timeout=NET_TIMEOUT)
    out = redacted_output(result)
    unlinked = ""
    if set_upstream and src == upto:            # source is a commit, not a branch: --set-upstream would not set it
        # `--`: the branch name is no switch (`-x` may come from update-ref); a failure (remote without tracking branch
        # `refs/remotes/<r>/<target>`, e.g. a narrower remote.<r>.fetch) is told by the summary, not only the output
        linked = git.run(["branch", f"--set-upstream-to={rem}/{dest}", "--", plan.branch], check=False)
        out = "\n".join(x for x in (out, redacted_output(linked)) if x)
        if linked.code != 0:
            unlinked = " — " + t("git.push.upstream_not_set")
    if "Everything up-to-date" in result.error_text():     # LC_ALL=C; stale refs/remotes: the "new" one exists
        if not set_upstream:
            raise GitError("nothing_to_push", t("git.push.nothing"), t("git.push.stale_hint", where=where))
        note = unlinked or " — " + t("git.push.upstream_set")
        return ActionResult("push", t("git.push.remote_same", where=where, note=note), out)
    if not pending:
        short = git.run(["rev-parse", "--short", "HEAD"]).text().strip()
        return ActionResult("push", t("git.push.new_branch", where=where, short=short, note=unlinked), out)
    upto_note = " " + t("git.push.upto", short=pending[0].short) if src == upto else ""
    return ActionResult("push", tn("git.push.done", len(pending), where=where, note=upto_note + unlinked), out)


# --- merge --------------------------------------------------------------------------------------------------------

def merge(ctx: ProjectContext, branch: str, git: GitRunner | None = None) -> ActionResult:
    """Merges the chosen branch into the current one. Conflict → GitError("conflict"); the operation is not aborted
    automatically."""
    git = for_project(ctx, git)
    branch = (branch or "").strip()
    if not branch or branch.startswith("-"):
        raise GitError("bad_branch", t("git.branch.bad_name"))
    st = get_status(ctx, git)
    if st.detached or not st.branch:
        raise GitError("detached", t("git.error.detached"), t("git.error.detached_merge_hint"))
    if branch == st.branch:
        raise GitError("same_branch", t("git.preview.same_branch"), t("git.preview.same_branch_hint"))
    result = git.run(["merge", "--no-edit", branch], check=False)
    if result.code != 0:
        raise classify(result)
    out = redacted_output(result)
    return ActionResult("merge", t("git.merge.done", branch=branch, into=st.branch), out)


def push_blocked(st) -> str:
    """Why push has nothing to send now (empty = it has): a detached HEAD or a branch equal to its upstream. From the
    last status (`RepoStatus`), without calling Git — for a disabled button and a tooltip."""
    if st is None or not st.is_repo:
        return ""
    if not st.branch:
        return t("git.push.blocked_detached")
    if st.upstream and st.ahead == 0:
        return t("git.push.blocked_same", upstream=st.upstream)
    return ""


def push_offered(st, has_remote: bool) -> bool:
    """Whether the notice after a merge offers "Push": a branch (not a detached HEAD), at least one remote and something
    to send (or no upstream yet — the first push)."""
    return st is not None and st.is_repo and bool(st.branch) and has_remote and not push_blocked(st)


def push_offer(ctx: ProjectContext, git: GitRunner | None = None):
    """Fresh status after a merge if a push makes sense (`push_offered`), else None."""
    git = for_project(ctx, git)
    st = get_status(ctx, git, untracked=False)
    return st if push_offered(st, bool(branches.remotes(ctx, git))) else None

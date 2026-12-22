"""URLs of the project's pages on GitHub (branch code, pull requests, Actions) from the remotes — no network or
sign-in.

The browser gets only `https://github.com/` + a checked `owner/repo` (+ path): a credential from the remote URL does
not get into the address, and a foreign host or an invalid name means there are no links.
"""
import re
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

GITHUB = "https://github.com/"
_SEGMENT = re.compile(r"[A-Za-z0-9._-]+")
_SCP = re.compile(r"(?:[^@/:]+@)?github\.com:(.+)", re.IGNORECASE)


@dataclass(frozen=True)
class GitHubLinks:
    """GitHub links for the menu: code (on the upstream branch if it is on the remote), pull requests, Actions."""
    slug: str            # "owner/repo"
    branch: str | None   # branch on the remote (upstream), None = not on the chosen remote
    code: str
    pulls: str
    actions: str


def _slug_from_path(path: str) -> str | None:
    path = path.rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    parts = path.split("/")
    if len(parts) != 2 or not all(_SEGMENT.fullmatch(p) and p not in (".", "..") for p in parts):
        return None
    return "/".join(parts)


def repo_slug(remote_url: str) -> str | None:
    """`"owner/repo"` for a remote on github.com (HTTPS, `git@github.com:`, `ssh://`), else None."""
    url = remote_url.strip()
    scp = _SCP.fullmatch(url)
    if scp:
        return _slug_from_path(scp.group(1))
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https", "ssh") or host != "github.com":
        return None
    if parts.query or parts.fragment or "?" in url or "#" in url:
        return None
    return _slug_from_path(parts.path.removeprefix("/"))


def _upstream_remote(remotes: dict[str, str], upstream: str | None) -> str | None:
    """The remote the upstream is on (`name/branch`); a remote name may contain `/`, hence the longest match."""
    if not upstream:
        return None
    names = [name for name in remotes if upstream.startswith(name + "/")]
    return max(names, key=len) if names else None


def pick_remote(remotes: dict[str, str], upstream: str | None) -> tuple[str, str] | None:
    """`(remote_name, slug)`: the upstream's remote → `origin` → the first by name; each only if it is on github.com."""
    for name in (_upstream_remote(remotes, upstream), "origin", *sorted(remotes)):
        if name in remotes:
            slug = repo_slug(remotes[name])
            if slug:
                return name, slug
    return None


def links_for(remotes: dict[str, str], upstream: str | None) -> GitHubLinks | None:
    """Links for a GitHub remote (chosen by `pick_remote`); None if no remote is on github.com."""
    picked = pick_remote(remotes, upstream)
    if picked is None:
        return None
    name, slug = picked
    branch = upstream[len(name) + 1:] if _upstream_remote(remotes, upstream) == name else None
    if branch and any(part in ("", ".", "..") for part in branch.split("/")):
        branch = None       # upstream from a hand-edited .git/config: the path would lead out of the repository
    base = GITHUB + slug
    code = f"{base}/tree/{quote(branch, safe='/')}" if branch else base
    return GitHubLinks(slug, branch or None, code, base + "/pulls", base + "/actions")

"""URLs of GitHub pages from the project's remotes: no network, no credentials in the URL."""
from agenticworkspace.github.links import GitHubLinks, links_for, pick_remote, repo_slug


def test_slug_remote_forms():
    for url in ("https://github.com/ana/demo.git", "https://github.com/ana/demo", "https://github.com/ana/demo/",
                "http://github.com/ana/demo.git", "git@github.com:ana/demo.git", "ssh://git@github.com/ana/demo.git",
                "ssh://git@github.com:22/ana/demo.git", "https://GitHub.com/ana/demo.git"):
        assert repo_slug(url) == "ana/demo", url
    assert repo_slug("https://github.com/a-b.c/x_y.z.git") == "a-b.c/x_y.z"


def test_slug_without_credentials():
    assert repo_slug("https://ana:" + "ghp_SKRIVNO123" + "@github.com/ana/demo.git") == "ana/demo"
    assert repo_slug("https://x-access-token:" + "tok" + "@github.com/ana/demo") == "ana/demo"


def test_slug_foreign_or_invalid():
    for url in ("https://gitlab.com/ana/demo.git", "https://github.com.evil.si/ana/demo", "git@moj-github:ana/demo.git",
                "https://api.github.com/ana/demo", "https://github.com/ana", "https://github.com/ana/demo/tree/main",
                "https://github.com/ana/de mo", "https://github.com/ana/demo?x=1", "C:/repo/demo", "../remote.git", ""):
        assert repo_slug(url) is None, url


def test_remote_choice():
    gh, gl = "https://github.com/ana/demo.git", "https://gitlab.com/ana/demo.git"
    assert pick_remote({"origin": gh, "fork": "git@github.com:bor/demo.git"}, "fork/dev") == ("fork", "bor/demo")
    assert pick_remote({"origin": gh, "fork": "git@github.com:bor/demo.git"}, None) == ("origin", "ana/demo")
    assert pick_remote({"zz": "https://github.com/c/d", "aa": "https://github.com/a/b", "origin": gl}, None) \
        == ("aa", "a/b")
    assert pick_remote({"team/x": "https://github.com/t/x"}, "team/x/dev") == ("team/x", "t/x")   # a name with "/"
    assert pick_remote({"origin": gl}, "origin/main") is None
    assert pick_remote({}, None) is None


def test_links_branch_and_pages():
    links = links_for({"origin": "https://github.com/ana/demo.git"}, "origin/feature/a#1")
    assert links == GitHubLinks("ana/demo", "feature/a#1", "https://github.com/ana/demo/tree/feature/a%231",
                                "https://github.com/ana/demo/pulls", "https://github.com/ana/demo/actions")


def test_links_without_upstream():
    links = links_for({"origin": "https://github.com/ana/demo.git"}, None)
    assert links.branch is None and links.code == "https://github.com/ana/demo"


def test_links_upstream_on_other_remote():
    links = links_for({"origin": "https://github.com/ana/demo.git", "lab": "https://gitlab.com/ana/demo.git"},
                      "lab/dev")
    assert links.slug == "ana/demo" and links.branch is None and links.code == "https://github.com/ana/demo"


def test_links_without_credentials():
    links = links_for({"origin": "https://ana:" + "ghp_SKRIVNO123" + "@github.com/ana/demo.git"}, "origin/main")
    assert links.code == "https://github.com/ana/demo/tree/main"
    for url in (links.code, links.pulls, links.actions):
        assert url.startswith("https://github.com/ana/demo/") and "@" not in url
    assert "ghp_" not in repr(links) and "SKRIVNO" not in repr(links)


def test_links_branch_cannot_leave_repository():
    """Upstream from a hand-edited .git/config: `..`, `.` or empty segments would lead the URL elsewhere."""
    for upstream in ("origin/../../settings/tokens", "origin/a/../../../x", "origin/./x", "origin/a//b", "origin/a/"):
        links = links_for({"origin": "https://github.com/ana/demo.git"}, upstream)
        assert links.branch is None and links.code == "https://github.com/ana/demo", upstream
    assert links_for({"origin": "https://github.com/ana/demo.git"}, "origin/v1..2").branch == "v1..2"


def test_links_without_github_remote():
    assert links_for({"origin": "https://gitlab.com/ana/demo.git"}, "origin/main") is None

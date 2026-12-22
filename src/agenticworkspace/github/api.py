"""GitHub REST with the token stored in the app (without the gh tool). The token goes only into the `Authorization`
header of requests to `https://api.github.com/` (see `http.py`: no redirects); error messages do not contain it."""
from __future__ import annotations

from urllib.parse import urlencode

from agenticworkspace.github import http
from agenticworkspace.github.gh import GhError, Repo, parse_repos
from agenticworkspace.i18n import t

API = "https://api.github.com"
INVALID = "github.token.invalid"


class Unauthorized(GhError):
    """GitHub rejected the token (HTTP 401)."""


def _get(token: str, path: str, query: dict[str, str] | None = None, timeout: float = 20) -> http.Response:
    url = f"{API}{path}" + (f"?{urlencode(query)}" if query else "")
    try:
        resp = http.request("GET", url, timeout=timeout, headers={
            "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"})
    except http.HttpError as exc:
        raise GhError(t("github.unreachable", error=exc)) from None
    if resp.status == 401:
        raise Unauthorized(t(INVALID))
    return resp


def user(token: str) -> str:
    """User name of the token's owner. `Unauthorized` if the token is not valid; `GhError` on other errors."""
    resp = _get(token, "/user")
    data = resp.json()
    if resp.status != 200 or not isinstance(data, dict) or not data.get("login"):
        raise GhError(t("github.api.no_user", status=resp.status))
    return str(data["login"])


def list_repos(token: str, *, pages: int = 5) -> list[Repo]:
    """Accessible repositories (own, collaborator, organisations) — the same parameters as with the gh tool."""
    repos: list[Repo] = []
    for page in range(1, pages + 1):
        resp = _get(token, "/user/repos", {"per_page": "100", "page": str(page), "sort": "updated",
                                           "affiliation": "owner,collaborator,organization_member"}, timeout=60)
        if resp.status == 403:
            raise GhError(t("github.api.forbidden"))
        data = resp.json()
        if resp.status != 200:
            raise GhError(t("github.api.repos_failed", status=resp.status))
        if not isinstance(data, list):
            raise GhError(t("github.unexpected"))
        repos.extend(parse_repos(data))
        if len(data) < 100:
            break
    return repos

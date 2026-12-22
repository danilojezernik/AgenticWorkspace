"""Security of the local server: DNS rebinding — requests with a foreign `Host` must be rejected (403/421).

The NiceGUI server runs on 127.0.0.1, but without a `Host` check a web page using DNS rebinding (or another local
process with a fake name) could open the workspace page and through it the terminal/Git."""
import pytest
from nicegui.testing import User

from agenticworkspace import settings

FOREIGN_HOSTS = ["evil.example:8000", "evil.example", "attacker.test:80", "127.0.0.1.evil.example:8000"]


@pytest.mark.parametrize("path", ["/", "/work", "/settings"])
@pytest.mark.parametrize("host", FOREIGN_HOSTS)
async def test_foreign_host_is_rejected(user: User, host: str, path: str) -> None:
    settings.set("app.first_run_done", True)
    response = await user.http_client.get(path, headers={"Host": host}, follow_redirects=False)
    assert response.status_code in (400, 403, 421), (
        f"{path} s Host={host} vrne {response.status_code} namesto zavrnitve (DNS rebinding)"
    )


@pytest.mark.parametrize("host", ["127.0.0.1:8000", "localhost:8000"])
async def test_local_host_is_allowed(user: User, host: str) -> None:
    settings.set("app.first_run_done", True)
    response = await user.http_client.get("/", headers={"Host": host}, follow_redirects=False)
    assert response.status_code == 200

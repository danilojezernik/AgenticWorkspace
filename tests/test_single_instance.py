import subprocess
import sys
import uuid

import pytest

from agenticworkspace import single_instance


def test_show_request(tmp_path):
    assert single_instance.take_show_request(tmp_path) is None
    single_instance.request_show(tmp_path)
    assert single_instance.take_show_request(tmp_path) == ""            # only show the window
    assert single_instance.take_show_request(tmp_path) is None


def test_show_request_carries_the_folder(tmp_path):
    folder = "C:\\code\\Café project"
    single_instance.request_show(tmp_path, folder)
    assert single_instance.take_show_request(tmp_path) == folder
    assert single_instance.take_show_request(tmp_path) is None
    assert list(tmp_path.iterdir()) == []                                # no leftovers in the data folder


def test_show_request_retries_a_busy_file(tmp_path, monkeypatch):
    # Windows: the first instance (or an antivirus) has the request file open for a moment → access denied
    real_replace, calls = single_instance.os.replace, []

    def busy_twice(src, dst):
        calls.append(dst)
        if len(calls) <= 2:
            raise PermissionError(5, "Access is denied")
        real_replace(src, dst)

    monkeypatch.setattr(single_instance.os, "replace", busy_twice)
    assert single_instance.request_show(tmp_path, "C:\\code") is True
    monkeypatch.setattr(single_instance.os, "replace", real_replace)
    assert single_instance.take_show_request(tmp_path) == "C:\\code"


def test_show_request_gives_up_without_leftovers(tmp_path, monkeypatch):
    def always_busy(src, dst):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(single_instance, "RETRY_S", 0.0)
    monkeypatch.setattr(single_instance.os, "replace", always_busy)
    assert single_instance.request_show(tmp_path, "C:\\code") is False
    assert list(tmp_path.iterdir()) == []


def test_show_request_reaches_an_older_running_version(tmp_path):
    """An instance of a version before the English names watches only its old file name (an empty file); a current
    instance takes both requests."""
    assert single_instance.request_show(tmp_path, "C:\\code") is True
    assert (tmp_path / single_instance.LEGACY_SHOW_REQUEST).read_bytes() == b""
    assert single_instance.take_show_request(tmp_path) == "C:\\code"
    assert list(tmp_path.iterdir()) == []


def test_lone_legacy_request_is_cleared_without_showing(tmp_path):
    """Left over when the current instance took its request first: cleared, no window shown for it."""
    (tmp_path / single_instance.LEGACY_SHOW_REQUEST).touch()
    assert single_instance.take_show_request(tmp_path) is None
    assert list(tmp_path.iterdir()) == []


def test_newer_show_request_wins(tmp_path):
    single_instance.request_show(tmp_path, "C:\\first")
    single_instance.request_show(tmp_path, "C:\\second")
    assert single_instance.take_show_request(tmp_path) == "C:\\second"


@pytest.mark.skipif(sys.platform != "win32", reason="mutex Windows")
def test_second_process_sees_running_instance():
    app_id = str(uuid.uuid4())
    assert single_instance.acquire(app_id) is True
    assert single_instance.acquire(app_id) is True            # the same process again
    probe = ("import sys; from agenticworkspace import single_instance as s; "
             f"sys.exit(0 if s.acquire('{app_id}') else 3)")
    assert subprocess.run([sys.executable, "-c", probe], timeout=60).returncode == 3


@pytest.mark.skipif(sys.platform != "win32", reason="mutex Windows")
def test_is_running_only_looks():
    app_id = str(uuid.uuid4())
    assert single_instance.is_running(app_id) is False
    assert single_instance.is_running(app_id) is False        # looking does not create the mutex
    probe = ("import sys, time; from agenticworkspace import single_instance as s; "
             f"s.acquire('{app_id}'); print('ok', flush=True); time.sleep(30)")
    proc = subprocess.Popen([sys.executable, "-c", probe], stdout=subprocess.PIPE)
    try:
        assert proc.stdout.readline().strip() == b"ok"
        assert single_instance.is_running(app_id) is True
    finally:
        proc.kill()
        proc.wait(timeout=30)

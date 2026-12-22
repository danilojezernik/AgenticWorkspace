from agenticworkspace.core import proc
from agenticworkspace.projects import browse

UBUNTU = r"\\wsl.localhost\Ubuntu" + "\\"


class WslRunner:
    def run(self, argv, **kw):
        if argv[:2] == ["wsl.exe", "-l"]:
            return proc.Result(argv, 0, "Ubuntu\r\n".encode("utf-16-le"))
        return proc.Result(argv, 127)


def test_places_include_wsl_distributions():
    places = browse.places(WslRunner())
    assert places[0].kind == "home"
    assert any(m.kind == "drive" for m in places)
    assert browse.Place("WSL: Ubuntu", UBUNTU, "wsl") in places


def test_listing_subfolders_sorted_without_files(tmp_path):
    (tmp_path / "beta").mkdir()
    (tmp_path / "Alfa").mkdir()
    (tmp_path / "datoteka.txt").write_text("x")
    output = browse.listing(str(tmp_path))
    assert output.dirs == ["Alfa", "beta"]
    assert output.error is None
    assert output.parent == str(tmp_path.parent)


def test_listing_missing(tmp_path):
    output = browse.listing(str(tmp_path / "ni"))
    assert output.error and "ne obstaja" in output.error
    assert output.parent == str(tmp_path)


def test_listing_limits_count(tmp_path, monkeypatch):
    monkeypatch.setattr(browse, "LIMIT", 2)
    for name in "abc":
        (tmp_path / name).mkdir()
    output = browse.listing(str(tmp_path))
    assert output.dirs == ["a", "b"] and output.more == 1


def test_root_has_no_parent():
    assert browse.parent_of("C:\\") is None
    assert browse.parent_of(UBUNTU) is None
    assert browse.parent_of(UBUNTU + "home") == UBUNTU
    assert browse.parent_of(r"C:\a\b") == r"C:\a"


def test_unreachable_distribution(monkeypatch):
    monkeypatch.setattr(browse.os.path, "isdir", lambda path: False)      # no real UNC call
    output = browse.listing(r"\\wsl.localhost\NiTakeDistribucije-aw" + "\\")
    assert output.error and "ni dosegljiva" in output.error


def test_wsl_start_only_user(tmp_path):
    (tmp_path / "home" / "dani").mkdir(parents=True)
    assert browse.wsl_start(str(tmp_path)) == str(tmp_path / "home" / "dani")
    (tmp_path / "home" / "lost+found").mkdir()
    (tmp_path / "home" / ".skrito").mkdir()
    assert browse.wsl_start(str(tmp_path)) == str(tmp_path / "home" / "dani")
    (tmp_path / "home" / "drugi").mkdir()
    assert browse.wsl_start(str(tmp_path)) == str(tmp_path)


def test_drives_without_os_listdrives():
    drives = browse.drives()
    assert drives and all(len(d) == 3 and d.endswith(":\\") for d in drives)


def test_wsl_path_tries_other_host(monkeypatch):
    old = r"\\wsl$\Ubuntu\home\x"
    monkeypatch.setattr(browse.os.path, "isdir", lambda p: p == old)
    assert browse._reachable(r"\\wsl.localhost\Ubuntu\home\x") == old


def test_listing_empty_or_relative_input_hides_process_folder():
    assert browse.listing("  ").error.startswith("Vpiši pot")
    assert "celotno pot" in browse.listing("src").error


def test_listing_drive_letter_means_root():
    disk = browse.drives()[0]
    assert browse.listing(disk[:2]).path == disk


def test_listing_unreadable_folder(tmp_path, monkeypatch):
    def reject(_path):
        raise PermissionError(13, "Dostop zavrnjen")
    monkeypatch.setattr(browse.os, "scandir", reject)
    assert "ni mogoče prebrati" in browse.listing(str(tmp_path)).error


def test_start_folder_nearest_existing(tmp_path):
    assert browse.start_dir(str(tmp_path / "ni" / "tega")) == str(tmp_path)
    assert browse.start_dir(None) == str(browse.Path.home())
    assert browse.start_dir("relativna") == str(browse.Path.home())

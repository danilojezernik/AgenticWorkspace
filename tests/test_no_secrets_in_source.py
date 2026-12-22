"""The package source has no URLs with a password: the Studio installer build scans every file of `src/<package>`
(comments too) and rejects `scheme://<user>:<password>@` as a secret ("password in URI"). Examples with passwords
belong in tests, assembled from pieces. The test is deliberately stricter than Studio: it does not exempt
placeholders (e.g. `password`)."""
import re
from pathlib import Path

import agenticworkspace

# the same rule as the Studio detector (studio/security/secrets.py, _URI)
_URI = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s:/@'\"]+:([^\s@/'\"]+)@")
_MAX_BYTES = 2 * 1024 * 1024       # Studio does not read larger files


def test_package_source_has_no_password_in_url():
    assert _URI.search("x https://u:" + "p@ss@host")      # the regex still catches the case that made the build fail
    root = Path(agenticworkspace.__file__).parent
    hits = []
    for p in sorted(root.rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts or p.stat().st_size > _MAX_BYTES:
            continue
        for n, line in enumerate(p.read_bytes().decode("utf-8", errors="replace").splitlines(), 1):
            if any(not m.group(1).startswith("$") for m in _URI.finditer(line)):
                hits.append(f"{p.relative_to(root).as_posix()}:{n}")
    assert hits == []

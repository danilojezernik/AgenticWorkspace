"""Guard for the split of the main window: every `self.x`, `self.ws.x.y` and `ws.x` in the `ui/workspace` package
exists.

The project has no type checker; a method moved to another class that still calls `self.fail` instead of
`self.ws.actions.fail` would fail only on a click on a rare action. The test catches that without running the UI."""
from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "src" / "agenticworkspace" / "ui" / "workspace"


def _tip(ann: ast.expr | None) -> str | None:
    """Class name from an annotation: `Chrome` → Chrome, `MergeTab | None` → MergeTab, anything else → None."""
    if isinstance(ann, ast.Name):
        return ann.id
    return _tip(ann.left) if isinstance(ann, ast.BinOp) else None


def _chain(node: ast.Attribute) -> tuple[str, list[str]] | None:
    """`self.a.b` → ("self", ["a", "b"]); `ws.a` → ("ws", ["a"]); anything else → None."""
    names: list[str] = []
    while isinstance(node, ast.Attribute):
        names.append(node.attr)
        node = node.value
    return (node.id, names[::-1]) if isinstance(node, ast.Name) and node.id in ("self", "ws") else None


def problems(sources: dict[str, str]) -> list[str]:
    """`file:line: Class.name` for every name the code reads or writes through `self`/`ws` that the class does not
    define (a method, a class annotation or `self.name = …` anywhere in the class)."""
    trees = {name: ast.parse(code) for name, code in sources.items()}
    members: dict[str, set[str]] = {}
    types: dict[str, dict[str, str]] = {}
    for tree in trees.values():
        for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
            c, t = members.setdefault(cls.name, set()), types.setdefault(cls.name, {"ws": "Workspace"})
            for n in cls.body:
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    c.add(n.name)
                elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                    c.add(n.target.id)
                    if (name := _tip(n.annotation)) is not None:
                        t[n.target.id] = name
            for n in ast.walk(cls):
                if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store) \
                        and isinstance(n.value, ast.Name) and n.value.id == "self":
                    c.add(n.attr)
                if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Attribute) \
                        and (name := _tip(n.annotation)) is not None:
                    t[n.target.attr] = name
    out: set[str] = set()

    def check(root: ast.AST, class_name: str | None, file_name: str) -> None:
        for n in ast.walk(root):
            v = _chain(n) if isinstance(n, ast.Attribute) else None
            if v is None:
                continue
            cur = class_name if v[0] == "self" else "Workspace"
            for link in v[1]:
                if cur is None or cur not in members:
                    break
                if link not in members[cur]:
                    out.add(f"{file_name}:{n.lineno}: {cur}.{link}")
                    break
                cur = types[cur].get(link)

    for name, tree in trees.items():
        for n in tree.body:
            if isinstance(n, ast.ClassDef):
                check(n, n.name, name)
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                check(n, None, name)
    return sorted(out)


def _package() -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(PACKAGE.glob("*.py"))}


def test_package_has_assembler() -> None:
    assert "class Workspace" in _package()["page.py"]


def test_all_attributes_exist() -> None:
    assert problems(_package()) == []


def test_guard_catches_missing_name() -> None:
    source = ("class Workspace:\n    actions: GitActions\n"
           "class GitActions:\n    def __init__(self, ws):\n        self.ws = ws\n"
           "    def fail(self):\n        self.ws.actions.fail()\n        self.report()\n        self.ws.refresh()\n")
    assert problems({"x.py": source}) == ["x.py:8: GitActions.report", "x.py:9: Workspace.refresh"]

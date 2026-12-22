"""The split centre's model: a tree of splits and tab groups (design 2026-11-29-razdeljen-urejevalnik).

Pure Python without UI. A tree leaf is a group (`Group`) with tab keys in order, an inner node is a split (`Split`)
with an orientation and a ratio. `rects()` computes where each group is (in % of the container), so `EditorGroups`
draws them as siblings, not nested. Every key is in exactly one group; only the only group may be empty."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Literal

Direction = Literal["right", "down"]
Side = Literal["left", "right", "top", "bottom"]  # side of a group where a drag places a tab (assets/drag.js)
MIN_RATIO = 5.0
MAX_RATIO = 95.0


@dataclass
class Group:
    id: str
    keys: list[str] = field(default_factory=list)
    active: str | None = None


@dataclass
class Split:
    id: str
    horizontal: bool  # True: rows one under the other (horizontal splitter); False: columns side by side
    ratio: float  # % of the first child, 0–100
    first: Node
    second: Node


Node = Group | Split


@dataclass
class Rect:
    left: float
    top: float
    width: float
    height: float


@dataclass
class Sep:
    split_id: str
    horizontal: bool
    rect: Rect  # the split's rectangle that the splitter divides
    ratio: float = 50.0  # % of the first child (the splitter's position in the rectangle)


def _clamp(ratio: float) -> float:
    return min(MAX_RATIO, max(MIN_RATIO, float(ratio)))


class GroupTree:
    def __init__(self) -> None:
        self.root: Node = Group("g1")
        self.active_id = "g1"
        self._next_group = 2
        self._next_split = 1

    # --- reading ---
    def _walk(self, node: Node | None = None) -> Iterator[Node]:
        node = self.root if node is None else node
        yield node
        if isinstance(node, Split):
            yield from self._walk(node.first)
            yield from self._walk(node.second)

    def groups(self, node: Node | None = None) -> list[Group]:
        return [n for n in self._walk(node) if isinstance(n, Group)]

    def group(self, gid: str) -> Group:
        for g in self.groups():
            if g.id == gid:
                return g
        raise KeyError(gid)

    def group_of(self, key: str) -> Group | None:
        for g in self.groups():
            if key in g.keys:
                return g
        return None

    def active_group(self) -> Group:
        return self.group(self.active_id)

    def _split(self, split_id: str) -> Split | None:
        for n in self._walk():
            if isinstance(n, Split) and n.id == split_id:
                return n
        return None

    def _parent(self, child: Node) -> Split | None:
        for n in self._walk():
            if isinstance(n, Split) and (n.first is child or n.second is child):
                return n
        return None

    def _replace(self, old: Node, new: Node) -> None:
        parent = self._parent(old)
        if parent is None:
            self.root = new
        elif parent.first is old:
            parent.first = new
        else:
            parent.second = new

    # --- changes -----
    def add(self, key: str, gid: str | None = None) -> Group:
        """Adds a key to the end of group `gid` (the active one by default) and activates it; an existing key is only
        activated where it is (the same file is not in two groups)."""
        if self.group_of(key) is not None:
            return self.activate(key)
        g = self.group(gid) if gid is not None else self.active_group()
        g.keys.append(key)
        g.active = key
        self.active_id = g.id
        return g

    def activate(self, key: str) -> Group:
        g = self.group_of(key)
        if g is None:
            raise KeyError(key)
        g.active = key
        self.active_id = g.id
        return g

    def _take(self, g: Group, key: str) -> None:
        """Takes a key out of its group; the left neighbour (or the new first) becomes active."""
        i = g.keys.index(key)
        g.keys.pop(i)
        if g.active == key:
            g.active = g.keys[i - 1] if i > 0 else (g.keys[0] if g.keys else None)

    def _drop_group(self, g: Group) -> None:
        """Removes a group; its sibling takes the space, its first group becomes active."""
        parent = self._parent(g)
        if parent is None:
            return  # the only group stays (empty state)
        sibling = parent.second if parent.first is g else parent.first
        self._replace(parent, sibling)
        if self.active_id == g.id:
            self.active_id = self.groups(sibling)[0].id

    def remove(self, key: str) -> None:
        g = self.group_of(key)
        if g is None:
            return
        self._take(g, key)
        if not g.keys:
            self._drop_group(g)

    def split(self, key: str, direction: Direction) -> Group:
        """A new group right of/below the key's group (50 %), the key moves into it and it becomes active (menu)."""
        g = self.group_of(key)
        if g is None:
            raise KeyError(key)
        return self.place(key, g.id, "right" if direction == "right" else "bottom")

    def place(self, key: str, gid: str, side: Side) -> Group:
        """Places a key next to group `gid` on side `side` (dragging to an edge): the group splits 50 %, the new group
        with the key is on that side and becomes active. A source group left empty disappears (its neighbour takes the
        space). The only tab cannot be placed next to its own group (the result would be the same) → ValueError."""
        src = self.group_of(key)
        if src is None:
            raise KeyError(key)
        dst = self.group(gid)
        if src is dst and len(src.keys) < 2:
            raise ValueError("the only tab of a group cannot be split")
        self._take(src, key)
        if not src.keys:
            self._drop_group(src)           # src is not dst: the split collapses before we replace the target
        new = Group(f"g{self._next_group}", [key], key)
        self._next_group += 1
        first, second = (new, dst) if side in ("left", "top") else (dst, new)
        node = Split(f"s{self._next_split}", side in ("top", "bottom"), 50.0, first, second)
        self._next_split += 1
        self._replace(dst, node)
        self.active_id = new.id
        return new

    def move(self, key: str, gid: str, before: str | None = None) -> Group:
        """Moves a key into group `gid` before key `before` (not in the target or None → to the end; equal to the key in
        its own group → stays in place) and activates it; within the same group this reorders (dragging in the row). A
        group left empty disappears."""
        src = self.group_of(key)
        if src is None:
            raise KeyError(key)
        dst = self.group(gid)
        if before == key and src is dst:
            return self.activate(key)
        self._take(src, key)
        if not src.keys and src is not dst:
            self._drop_group(src)
        i = dst.keys.index(before) if before in dst.keys else len(dst.keys)
        dst.keys.insert(i, key)
        dst.active = key
        self.active_id = dst.id
        return dst

    def merge_all(self) -> Group:
        """All keys into the first group (group order from the top left); the active key stays active."""
        groups = self.groups()
        target = groups[0]
        active_key = self.active_group().active
        target.keys = [k for g in groups for k in g.keys]
        target.active = active_key if active_key is not None else (target.keys[0] if target.keys else None)
        self.root = target
        self.active_id = target.id
        return target

    def rename_key(self, old: str, new: str) -> None:
        g = self.group_of(old)
        if g is None:
            return
        g.keys[g.keys.index(old)] = new
        if g.active == old:
            g.active = new

    def set_ratio(self, split_id: str, ratio: float) -> None:
        """The split ratio, limited to 5–95 % (the splitter's JS enforces minimum sizes in px); an unknown id is
        ignored."""
        s = self._split(split_id)
        if s is not None:
            s.ratio = _clamp(ratio)

    # --- geometry -----
    def _layout(self, node: Node, r: Rect, out_g: dict[str, Rect], out_s: list[Sep]) -> None:
        if isinstance(node, Group):
            out_g[node.id] = r
            return
        out_s.append(Sep(node.id, node.horizontal, r, node.ratio))
        if node.horizontal:
            h = r.height * node.ratio / 100
            self._layout(node.first, Rect(r.left, r.top, r.width, h), out_g, out_s)
            self._layout(node.second, Rect(r.left, r.top + h, r.width, r.height - h), out_g, out_s)
        else:
            w = r.width * node.ratio / 100
            self._layout(node.first, Rect(r.left, r.top, w, r.height), out_g, out_s)
            self._layout(node.second, Rect(r.left + w, r.top, r.width - w, r.height), out_g, out_s)

    def rects(self) -> dict[str, Rect]:
        out: dict[str, Rect] = {}
        self._layout(self.root, Rect(0.0, 0.0, 100.0, 100.0), out, [])
        return out

    def separators(self) -> list[Sep]:
        out: list[Sep] = []
        self._layout(self.root, Rect(0.0, 0.0, 100.0, 100.0), {}, out)
        return out

    # --- persistence ---
    def _dump(self, node: Node) -> dict:
        if isinstance(node, Group):
            return {"type": "group", "id": node.id, "keys": list(node.keys), "active": node.active}
        return {"type": "split", "id": node.id, "horizontal": node.horizontal, "ratio": node.ratio,
                "first": self._dump(node.first), "second": self._dump(node.second)}

    def snapshot(self) -> dict:
        """A description of the layout for remembering (JSON)."""
        return {"root": self._dump(self.root), "active": self.active_id,
                "next_group": self._next_group, "next_split": self._next_split}

    @classmethod
    def from_snapshot(cls, data: object, keep: Callable[[str], bool]) -> GroupTree:
        """Builds the tree from `snapshot()`; leaves out keys `keep` rejects, does not create empty groups, collapses a
        split with one child. An invalid record → a new empty tree."""
        tree = cls()
        try:
            seen: set[str] = set()
            ids: set[str] = set()
            root = tree._load(data["root"], keep, seen, ids)  # type: ignore[index]
        except (KeyError, TypeError, ValueError, AttributeError):
            return cls()
        if root is None:
            return tree
        tree.root = root
        group_ids = [g.id for g in tree.groups()]
        active = data.get("active")  # type: ignore[union-attr]
        tree.active_id = active if active in group_ids else group_ids[0]

        def _next(prefix: str, stored: object) -> int:
            nums = [int(m.group(1)) for i in ids if (m := re.fullmatch(rf"{prefix}(\d+)", i))]
            base = max(nums, default=0) + 1
            return max(base, stored) if isinstance(stored, int) else base

        tree._next_group = _next("g", data.get("next_group"))  # type: ignore[union-attr]
        tree._next_split = _next("s", data.get("next_split"))  # type: ignore[union-attr]
        return tree

    def _load(self, d: object, keep: Callable[[str], bool], seen: set[str], ids: set[str]) -> Node | None:
        if not isinstance(d, dict) or not isinstance(d.get("id"), str) or d["id"] in ids:
            raise ValueError("invalid node")
        ids.add(d["id"])
        if d.get("type") == "group":
            raw = d["keys"]
            if not isinstance(raw, list) or not all(isinstance(k, str) for k in raw):
                raise ValueError("invalid keys")
            keys: list[str] = []
            for k in raw:
                if k not in seen and keep(k):
                    seen.add(k)
                    keys.append(k)
            if not keys:
                return None
            want = d.get("active")
            if want in keys:
                return Group(d["id"], keys, want)
            # the active one is gone: the left neighbour (as on closing), otherwise the first
            left = [k for k in keys if want in raw and raw.index(k) < raw.index(want)]
            return Group(d["id"], keys, left[-1] if left else keys[0])
        if d.get("type") == "split":
            first = self._load(d["first"], keep, seen, ids)
            second = self._load(d["second"], keep, seen, ids)
            if first is None or second is None:
                return first if second is None else second
            return Split(d["id"], bool(d["horizontal"]), _clamp(d["ratio"]), first, second)
        raise ValueError("unknown node kind")

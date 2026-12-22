"""GroupTree: the tree of splits and tab groups in the centre (design 2026-11-29-razdeljen-urejevalnik)."""
import json

import pytest

from agenticworkspace.ui.components.group_tree import GroupTree, Rect


def test_new_tree_has_one_empty_active_group():
    t = GroupTree()
    [g] = t.groups()
    assert g.keys == [] and t.active_id == g.id


def test_add_goes_to_active_and_becomes_active():
    t = GroupTree()
    g = t.add("a.py")
    t.add("b.py")
    assert g.keys == ["a.py", "b.py"] and g.active == "b.py" and t.group_of("a.py") is g


def test_add_existing_only_activates_it_in_its_group():
    t = GroupTree()
    for k in "abc":
        t.add(k)
    t.split("c", "right")
    left, right = t.groups()
    assert t.active_id == right.id
    assert t.add("a") is left and left.keys == ["a", "b"] and left.active == "a" and t.active_id == left.id


def test_split_right_moves_key_to_new_group_on_right():
    t = GroupTree()
    t.add("a")
    t.add("b")
    new = t.split("b", "right")
    left, right = t.groups()
    assert (left.keys, right.keys) == (["a"], ["b"]) and right is new and t.active_id == new.id
    assert t.rects()[left.id] == Rect(0, 0, 50, 100) and t.rects()[right.id] == Rect(50, 0, 50, 100)


def test_split_down_in_right_group_nests():  # the pattern from the screenshot: three columns, the right one split
    t = GroupTree()
    for k in "abcd":
        t.add(k)
    t.split("d", "right")  # [a,b,c] | [d]
    t.split("c", "right")  # ([a,b] | [c]) | [d]
    t.move("b", t.group_of("d").id)  # ([a] | [c]) | [d,b]
    t.split("b", "down")  # ([a] | [c]) | ([d] / [b])
    assert [g.keys for g in t.groups()] == [["a"], ["c"], ["d"], ["b"]]
    r = t.rects()
    top, bottom = t.groups()[2:]
    assert r[top.id].top == 0 and r[bottom.id].top == 50 and r[top.id].left == r[bottom.id].left
    assert r[top.id].height == 50 and r[bottom.id].width == r[top.id].width


def test_split_only_key_not_allowed():
    t = GroupTree()
    t.add("a")
    with pytest.raises(ValueError):
        t.split("a", "right")


def test_remove_last_in_group_collapses_split():
    t = GroupTree()
    t.add("a")
    t.add("b")
    t.split("b", "right")
    t.remove("b")
    [g] = t.groups()
    assert g.keys == ["a"] and t.active_id == g.id and t.separators() == []
    assert t.rects()[g.id] == Rect(0, 0, 100, 100)


def test_remove_group_activates_first_group_of_sibling():
    t = GroupTree()
    for k in "abc":
        t.add(k)
    t.split("c", "right")  # [a,b] | [c]
    t.split("b", "down")  # ([a] / [b]) | [c]
    t.activate("b")
    t.remove("b")  # sibling [a] takes the space
    assert t.active_id == t.group_of("a").id


def test_remove_active_activates_left_neighbour():
    t = GroupTree()
    for k in "abc":
        t.add(k)
    t.activate("b")
    t.remove("b")
    assert t.groups()[0].active == "a"


def test_remove_first_active_activates_right_neighbour():
    t = GroupTree()
    for k in "abc":
        t.add(k)
    t.activate("a")
    t.remove("a")
    assert t.groups()[0].active == "b"


def test_last_group_stays_empty():
    t = GroupTree()
    t.add("a")
    t.remove("a")
    [g] = t.groups()
    assert g.keys == [] and g.active is None


def test_remove_unknown_does_nothing():
    t = GroupTree()
    t.add("a")
    t.remove("x")
    assert t.groups()[0].keys == ["a"]


def test_move_to_end_of_target_and_active():
    t = GroupTree()
    for k in "abc":
        t.add(k)
    t.split("c", "right")
    left, right = t.groups()
    t.move("a", right.id)
    assert left.keys == ["b"] and right.keys == ["c", "a"] and right.active == "a" and t.active_id == right.id


def test_move_last_out_of_group_removes_it():
    t = GroupTree()
    for k in "ab":
        t.add(k)
    t.split("b", "right")
    left, right = t.groups()
    t.move("b", left.id)
    [g] = t.groups()
    assert g is left and g.keys == ["a", "b"] and t.active_id == left.id


def test_merge_all_in_group_order_and_keeps_active():
    t = GroupTree()
    for k in "abc":
        t.add(k)
    t.split("b", "right")
    t.split("c", "down")  # ([a] / [c]) | [b]
    t.activate("c")
    g = t.merge_all()
    assert g.keys == ["a", "c", "b"] and g.active == "c" and len(t.groups()) == 1


def test_rename_key_keeps_place():
    t = GroupTree()
    for k in "ab":
        t.add(k)
    t.rename_key("a", "x")
    g = t.groups()[0]
    assert g.keys == ["x", "b"] and t.group_of("x") is g and t.group_of("a") is None


def test_rename_active_keeps_active():
    t = GroupTree()
    t.add("a")
    t.rename_key("a", "x")
    assert t.groups()[0].active == "x"


def test_set_ratio_in_separators():
    t = GroupTree()
    for k in "ab":
        t.add(k)
    t.split("b", "right")
    [sep] = t.separators()
    assert sep.horizontal is False and sep.rect == Rect(0, 0, 100, 100)
    t.set_ratio(sep.split_id, 30)
    left, right = t.groups()
    assert t.rects()[left.id].width == 30 and t.rects()[right.id].left == 30


def test_set_ratio_clamps_to_5_to_95():
    t = GroupTree()
    for k in "ab":
        t.add(k)
    t.split("b", "right")
    [sep] = t.separators()
    t.set_ratio(sep.split_id, 0)
    assert t.rects()[t.groups()[0].id].width == 5
    t.set_ratio(sep.split_id, 120)
    assert t.rects()[t.groups()[0].id].width == 95


def test_separator_of_nested_split_has_its_split_rect():
    t = GroupTree()
    for k in "abc":
        t.add(k)
    t.split("c", "right")
    t.move("b", t.group_of("c").id)
    t.split("b", "down")  # [a] | ([c] / [b])
    seps = t.separators()
    assert len(seps) == 2
    inner = [s for s in seps if s.horizontal][0]
    assert inner.rect == Rect(50, 0, 50, 100)


def test_snapshot_and_restore_skips_missing():
    t = GroupTree()
    for k in "abc":
        t.add(k)
    t.split("c", "right")
    t.set_ratio(t.separators()[0].split_id, 40)
    o = GroupTree.from_snapshot(t.snapshot(), keep=lambda k: k != "c")
    [g] = o.groups()
    assert g.keys == ["a", "b"]  # a group with only "c" is not created
    o2 = GroupTree.from_snapshot(t.snapshot(), keep=lambda k: True)
    assert [g.keys for g in o2.groups()] == [["a", "b"], ["c"]] and o2.rects()[o2.groups()[0].id].width == 40
    assert o2.active_id == o2.groups()[1].id


def test_restore_active_key_that_is_gone():
    t = GroupTree()
    for k in "ab":
        t.add(k)
    o = GroupTree.from_snapshot(t.snapshot(), keep=lambda k: k != "b")
    assert o.groups()[0].active == "a"


def test_restore_continues_id_counter():
    t = GroupTree()
    for k in "ab":
        t.add(k)
    t.split("b", "right")
    o = GroupTree.from_snapshot(t.snapshot(), keep=lambda k: True)
    o.add("c", o.groups()[0].id)
    new = o.split("c", "down")
    ids = [g.id for g in o.groups()]
    assert len(set(ids)) == len(ids) and new.id not in {"g1", "g2"}


def test_restore_invalid_record_gives_new_tree():
    for data in (None, {}, {"root": "x"}, {"root": {"type": "nekaj"}}, []):
        o = GroupTree.from_snapshot(data, keep=lambda k: True)
        [g] = o.groups()
        assert g.keys == [] and o.active_id == g.id


def test_restore_duplicate_key_keeps_it_once():
    data = {"root": {"type": "split", "id": "s1", "horizontal": False, "ratio": 50,
                     "first": {"type": "group", "id": "g1", "keys": ["a"], "active": "a"},
                     "second": {"type": "group", "id": "g2", "keys": ["a", "b"], "active": "a"}},
            "active": "g2", "next": 3}
    o = GroupTree.from_snapshot(data, keep=lambda k: True)
    assert [g.keys for g in o.groups()] == [["a"], ["b"]]


def test_snapshot_je_json():
    t = GroupTree()
    t.add("a")
    json.dumps(t.snapshot())


# --- dragging tabs (design 2026-11-29-vlecenje-zavihkov) --------
def _two() -> GroupTree:
    """g1 [a, b] | g2 [c]"""
    t = GroupTree()
    for k in "abc":
        t.add(k)
    t.split("c", "right")
    return t


@pytest.mark.parametrize("side, rect", [("left", Rect(50, 0, 25, 100)), ("right", Rect(75, 0, 25, 100)),
                                        ("top", Rect(50, 0, 50, 50)), ("bottom", Rect(50, 50, 50, 50))])
def test_place_on_all_sides_of_other_group(side, rect):
    t = _two()
    new = t.place("a", "g2", side)
    assert new.keys == ["a"] and new.active == "a" and t.active_id == new.id
    assert t.rects()[new.id] == rect and t.group("g1").keys == ["b"]


def test_place_only_key_at_edge_of_other_source_disappears():
    t = GroupTree()
    t.add("a")
    t.add("b")
    t.split("b", "right")                                   # g1 [a] | g2 [b]
    new = t.place("a", "g2", "bottom")
    assert [g.keys for g in t.groups()] == [["b"], ["a"]]
    assert t.rects() == {"g2": Rect(0, 0, 100, 50), new.id: Rect(0, 50, 100, 50)}
    assert t.root.horizontal is True


def test_place_into_own_group_left():
    t = GroupTree()
    t.add("a")
    t.add("b")
    new = t.place("b", "g1", "left")
    assert [g.keys for g in t.groups()] == [["b"], ["a"]] and t.rects()[new.id] == Rect(0, 0, 50, 100)


def test_place_only_key_into_own_refuses():
    t = GroupTree()
    t.add("a")
    with pytest.raises(ValueError):
        t.place("a", "g1", "right")


def test_place_unknown_key_or_group():
    t = _two()
    with pytest.raises(KeyError):
        t.place("x", "g2", "left")
    with pytest.raises(KeyError):
        t.place("a", "g9", "left")


def test_move_before_key_between_groups():
    t = _two()
    t.add("d", "g2")                                        # g2 [c, d]
    t.move("a", "g2", before="d")
    assert t.group("g2").keys == ["c", "a", "d"] and t.group("g2").active == "a" and t.active_id == "g2"


def test_move_before_reorders_forward_and_back():
    t = GroupTree()
    for k in "abcd":
        t.add(k)
    t.move("a", "g1", before="d")
    assert t.group("g1").keys == ["b", "c", "a", "d"]
    t.move("d", "g1", before="b")
    assert t.group("g1").keys == ["d", "b", "c", "a"]
    t.move("b", "g1")                                       # no before: the end
    assert t.group("g1").keys == ["d", "c", "a", "b"]


def test_move_before_unknown_or_itself():
    t = GroupTree()
    for k in "abc":
        t.add(k)
    t.move("a", "g1", before="x")                           # unknown → the end
    assert t.group("g1").keys == ["b", "c", "a"]
    t.move("c", "g1", before="c")                           # before itself → in place
    assert t.group("g1").keys == ["b", "c", "a"]


def test_move_before_itself_into_other_group_goes_to_end():
    """`before` equal to the key is "in place" only in its own group; it is not in another group → the end, like
    unknown."""
    t = _two()
    t.move("a", "g2", before="a")
    assert t.group("g1").keys == ["b"] and t.group("g2").keys == ["c", "a"] and t.active_id == "g2"


def test_snapshot_po_place():
    t = _two()
    t.place("a", "g2", "top")
    restored = GroupTree.from_snapshot(json.loads(json.dumps(t.snapshot())), keep=lambda _k: True)
    assert restored.snapshot() == t.snapshot()

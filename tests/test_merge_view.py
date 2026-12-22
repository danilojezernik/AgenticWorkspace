"""Three-way Merge: side state from the index, side ↔ result links (conflicts and non-conflicting changes), anchors for
synchronized scrolling and arrows next to a conflict (click order)."""
from agenticworkspace.git import sides
from agenticworkspace.merge import view
from agenticworkspace.merge.session import MergeSession

BASE = "a\nb\nc\nd\ne\nf\ng\n"
LEFT = "a\nB-levo\nc\nd\ne\nf\ng\nlevo-konec\n"          # conflict in b + a line added at the end
RIGHT = "a\nB-desno\nc\nd\nE-desno\nf\ng\n"             # conflict in b + a change of e
MERGED = ("a\n<<<<<<< HEAD\nB-levo\n=======\nB-desno\n>>>>>>> feature\nc\nd\nE-desno\nf\ng\nlevo-konec\n")


def test_side_state_from_stages():
    b, x, y = ("100644", "aaa"), ("100644", "bbb"), ("100644", "ccc")
    assert sides.from_stages({1: b, 2: x, 3: y}, 2).state == "modified"
    assert sides.from_stages({1: b, 2: b, 3: y}, 2).state == "unchanged"
    assert sides.from_stages({1: b, 3: y}, 2).state == "deleted"
    assert sides.from_stages({2: x, 3: y}, 3).state == "added"
    assert sides.from_stages({2: x}, 3).state == "missing"
    assert not sides.from_stages({1: b, 3: y}, 2).exists and sides.from_stages({1: b, 2: x}, 2).exists


def test_rename_completes_state():
    pairs = [("stara.txt", "nova.txt")]
    assert sides.with_renames("nova.txt", sides.SideState("added"), pairs) == sides.SideState("renamed_from",
                                                                                               "stara.txt")
    moved = sides.with_renames("stara.txt", sides.SideState("deleted"), pairs)
    assert moved == sides.SideState("renamed_to", "nova.txt") and "nova.txt" in moved.text and not moved.exists
    assert sides.with_renames("drugo.txt", sides.SideState("modified"), pairs).state == "modified"


def _links(m: view.SideMap):
    return {(k.kind, k.state, k.change) for k in m.links}


def monotone(anchors):
    return all(a0 <= b0 and a1 <= b1 for (a0, a1), (b0, b1) in zip(anchors, anchors[1:], strict=False))


def test_links_conflict_and_applied_changes():
    s = MergeSession.from_text(MERGED)
    left = view.build(s, "left", LEFT, BASE)
    right = view.build(s, "right", RIGHT, BASE)
    assert left.exact and right.exact
    assert ("conflict", "unresolved", "") in _links(left)
    assert ("change", "applied", "added") in _links(left)          # the left end is in the result
    assert ("change", "applied", "modified") in _links(right)      # the right E is in the result
    k = next(x for x in left.links if x.kind == "conflict")
    assert LEFT.split("\n")[k.side[0]:k.side[1]] == ["B-levo"]
    assert monotone(left.anchors) and monotone(right.anchors)
    assert left.anchors[0] == (0, 0)


def test_missing_change_and_transfer_as_one_step():
    s = MergeSession.from_text(MERGED)
    s.apply_edit(s.shown_text().replace("levo-konec\n", ""))          # the user deleted the line
    left = view.build(s, "left", LEFT, BASE)
    miss = next(x for x in left.links if x.kind == "change")
    assert miss.state == "missing" and miss.change == "added"
    lines = LEFT.split("\n")[miss.side[0]:miss.side[1]]
    assert s.replace_lines(miss.result[0], miss.result[1], lines)
    assert "levo-konec" in s.text()
    assert next(x for x in view.build(s, "left", LEFT, BASE).links if x.kind == "change").state == "applied"
    assert s.undo() and "levo-konec" not in s.text()            # the transfer is one undo step
    assert s.unresolved_count == 1                               # the conflict stays unresolved


def test_side_deletion_applied_missing_and_transfer():
    base = "1\n2\n3\n4\n5\n6\n7\n8\n"
    right = "1\nR\n3\n4\n6\n7\n8\n"                               # the right side deleted "5"
    merged = "1\n<<<<<<< HEAD\nL\n=======\nR\n>>>>>>> feature\n3\n4\n6\n7\n8\n"

    def deleted(s):
        return next(x for x in view.build(s, "right", right, base).links if x.change == "deleted")

    s = MergeSession.from_text(merged)
    assert deleted(s).state == "applied"                          # Git carried the deletion over
    assert s.apply_edit(s.shown_text().replace("4\n6\n", "4\n5\n6\n"))  # the user restored the line
    miss = deleted(s)
    assert miss.state == "missing" and s.shown_text().split("\n")[miss.result[0]:miss.result[1]] == ["5"]
    assert s.replace_lines(miss.result[0], miss.result[1], right.split("\n")[miss.side[0]:miss.side[1]])
    assert "\n5\n" not in s.text() and deleted(s).state == "applied"


def test_arrows_click_order():
    s = MergeSession.from_text(MERGED)
    assert s.apply_side(0, "right") == "right"
    assert view.build(s, "right", RIGHT, BASE).links[0].state == "used"
    assert next(x for x in view.build(s, "left", LEFT, BASE).links if x.kind == "conflict").state == "other"
    # tone of the side lines: an applied side in the resolved tone, an unused one not
    assert any("aw-cm-cf--used" in c for c in view.side_lines(view.build(s, "right", RIGHT, BASE)).values())
    assert not any("aw-cm-cf--used" in c for c in view.side_lines(view.build(s, "left", LEFT, BASE)).values())
    unresolved = view.side_lines(view.build(MergeSession.from_text(MERGED), "right", RIGHT, BASE))
    assert not any("aw-cm-cf--used" in c or "aw-cm-cf--done" in c for c in unresolved.values())
    assert s.apply_side(0, "left") == "both_rl"                  # the second arrow adds left AFTER right
    text = s.text()
    assert text.index("B-desno") < text.index("B-levo") and "<<<<<<<" not in text
    assert s.apply_side(0, "left") is None                       # the side is already in the result
    assert "levo-konec" in text and "E-desno" in text            # non-conflicting changes stay
    s2 = MergeSession.from_text(MERGED)
    s2.apply_side(0, "left")
    assert s2.apply_side(0, "right") == "both_lr"
    assert s2.text().index("B-levo") < s2.text().index("B-desno")


def test_without_actual_side_view_from_markers():
    s = MergeSession.from_text(MERGED)
    m = view.build(s, "left", None, BASE)
    assert not m.exact and [k.kind for k in m.links] == ["conflict"]
    lines = view.side_lines(m)
    assert lines and all(isinstance(v, str) for v in lines.values())


def test_middle_shows_base_and_link_points_to_it():
    s = MergeSession.from_text(MERGED)
    s.set_ancestors([(("B-levo",), ("B-desno",), ("b",))])
    assert s.shown_text().split("\n")[1] == "b" and "<<<<<<<" not in s.shown_text()
    for side, real in (("left", LEFT), ("right", RIGHT)):
        m = view.build(s, side, real, BASE)
        k = next(x for x in m.links if x.kind == "conflict")
        assert k.result == (1, 2) and k.state == "unresolved"
        assert m.anchors[-1][1] == len(s.shown_text().split("\n")) and monotone(m.anchors)
    # without a base the unresolved part in the middle is empty: the link points at the place (empty range)
    s2 = MergeSession.from_text(MERGED)
    assert next(x for x in view.build(s2, "left", LEFT, BASE).links if x.kind == "conflict").result == (1, 1)


def test_rejected_conflict_side():
    s = MergeSession.from_text(MERGED)
    assert s.ignore_side(0, "left")

    def state(side, real):
        return next(x for x in view.build(s, side, real, BASE).links if x.kind == "conflict").state

    assert state("left", LEFT) == "ignored" and state("right", RIGHT) == "unresolved"
    assert any("aw-cm-cf--done" in c for c in view.side_lines(view.build(s, "left", LEFT, BASE)).values())
    assert s.ignore_side(0, "right")                             # both rejected → resolved with the middle
    assert state("left", LEFT) == "manual" and s.unresolved_count == 0


def test_rejected_non_conflicting_change_vanishes_ids_stay():
    base = "1\n2\n3\n4\n5\n6\n7\n8\n9\n"
    left = "1\nL2\n3\n4\n5\n6\n7\nL8\n9\n"                  # two non-conflicting changes
    s = MergeSession.from_text(base)                             # none in the result yet
    before = [k for k in view.build(s, "left", left, base).links if k.kind == "change"]
    assert [k.id for k in before] == ["s0", "s1"] and all(k.state == "missing" for k in before)
    assert s.skip_change("left", *before[0].side)
    after = [k for k in view.build(s, "left", left, base).links if k.kind == "change"]
    assert [k.id for k in after] == ["s1"] and after[0].side == before[1].side
    assert s.undo() and len(view.build(s, "left", left, base).links) == 2


def test_wand_takes_missing_changes_of_both_sides_as_one_step():
    base = "".join(f"{i}\n" for i in range(1, 10))
    left = base.replace("2\n", "L2\n")
    right = base.replace("8\n", "R8\n")
    s = MergeSession.from_text(base)
    with s.batch():
        assert view.apply_missing(s, {"left": left, "right": right}, base) == 2
        assert s.auto_resolve() == 0
    assert s.shown_text() == base.replace("2\n", "L2\n").replace("8\n", "R8\n")
    assert s.undo() and s.shown_text() == base and not s.can_undo()

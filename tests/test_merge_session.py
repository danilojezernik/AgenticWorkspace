from agenticworkspace.merge import markers
from agenticworkspace.merge.session import MergeSession

SAMPLE = (
    "a\nb\n<<<<<<< HEAD\nleft1\n=======\nright1\n>>>>>>> feature\nmid\n"
    "<<<<<<< HEAD\nleft2\nleft2b\n=======\nright2\n>>>>>>> feature\nend\n"
)


def test_parse_two_parts_and_render_equal():
    s = MergeSession.from_text(SAMPLE)
    assert len(s.hunks()) == 2
    assert s.text() == SAMPLE
    assert s.unresolved_count == 2
    h = s.hunks()[0]
    assert (h.left, h.right, h.left_label, h.right_label) == (("left1",), ("right1",), "HEAD", "feature")


def test_unclosed_block_stays_text():
    t = "x\n<<<<<<< a\nfoo\n"
    assert MergeSession.from_text(t).hunks() == []
    assert markers.has_markers(t) is False
    assert markers.has_markers(SAMPLE)


def test_left_right_both_keep_non_conflicting():
    s = MergeSession.from_text(SAMPLE)
    s.resolve(0, "left")
    s.resolve(1, "both_rl")
    assert s.text() == "a\nb\nleft1\nmid\nright2\nleft2\nleft2b\nend\n"
    assert s.unresolved_count == 0
    s.resolve(0, "right")
    assert s.text().startswith("a\nb\nright1\nmid")


def test_undo_redo_in_reset():
    s = MergeSession.from_text(SAMPLE)
    s.resolve(0, "left")
    assert s.undo() and s.text() == SAMPLE
    assert s.redo() and s.unresolved_count == 1
    s.reset(0)
    assert s.unresolved_count == 2
    assert not MergeSession.from_text(SAMPLE).undo()


def test_regions():
    s = MergeSession.from_text(SAMPLE)
    # an unresolved part without a base is empty in the middle (end < start)
    assert [(r.start, r.end) for r in s.regions("result")] == [(3, 2), (4, 3)]
    assert [(r.start, r.end) for r in s.regions("left")] == [(3, 3), (5, 6)]
    s.resolve(0, "both_lr")
    r = s.regions("result")
    assert (r[0].start, r[0].end, r[0].resolved) == (3, 4, True)


DIFF3 = "a\n<<<<<<< HEAD\nl\n||||||| base\nb\n=======\nr\n>>>>>>> x\nz\n"


def test_middle_shows_base_file_keeps_markers():
    s = MergeSession.from_text(DIFF3)
    assert s.shown_text() == "a\nb\nz\n"                  # middle: the common ancestor, no markers
    assert s.text() == DIFF3                                # file: markers and both sides
    assert MergeSession.from_text(SAMPLE).shown_text() == "a\nb\nmid\nend\n"   # no base: empty
    s.resolve(0, "left")
    assert s.shown_text() == s.text() == "a\nl\nz\n"


def test_display_base_from_stages():
    s = MergeSession.from_text(SAMPLE)
    s.set_ancestors([(("left1",), ("right1",), ("stara1",)), (("tuje",), ("tuje",), ("x",))])
    assert s.shown_text() == "a\nb\nstara1\nmid\nend\n"
    assert s.text() == SAMPLE and not s.can_undo()          # the file does not change, not an undo step


def test_manual_fix_in_resolved_part_and_in_text():
    s = MergeSession.from_text(SAMPLE)
    s.resolve(0, "left")
    t = s.shown_text().replace("left1", "left1 popravljeno")
    assert s.apply_edit(t)
    assert s.shown_text() == t and s.hunks()[0].resolution == "manual"
    t2 = t.replace("mid", "sredina")
    s.apply_edit(t2)
    assert s.shown_text() == t2 and s.unresolved_count == 1
    assert "sredina" in s.text() and "<<<<<<< HEAD\nleft2" in s.text()
    assert s.apply_edit(t2) is False


def test_manual_fix_of_unresolved_part_stays_conflict():
    s = MergeSession.from_text(DIFF3)
    assert s.apply_edit("a\nb popravljen\nz\n")
    h = s.hunks()[0]
    assert s.unresolved_count == 1 and h.work == ("b popravljen",) and s.has_work
    assert s.text() == DIFF3                                # the sides and markers stay in the file
    assert s.shown_text() == "a\nb popravljen\nz\n"
    s.reset(0)
    assert s.shown_text() == "a\nb\nz\n" and not s.has_work


def test_edit_across_parts_keeps_conflicts():
    s = MergeSession.from_text(DIFF3)
    assert s.apply_edit("novo\n")                           # everything selected and replaced
    assert s.unresolved_count == 1 and s.shown_text() == "novo\n"
    assert "<<<<<<< HEAD\nl\n" in s.text() and ">>>>>>> x" in s.text()
    assert s.undo() and s.shown_text() == "a\nb\nz\n"


def test_insert_at_empty_unresolved_part_goes_into_text():
    s = MergeSession.from_text(SAMPLE)
    s.apply_edit("a\nb\nvmes\nmid\nend\n")
    assert s.unresolved_count == 2 and all(h.work is None for h in s.hunks())


def test_side_rejection():
    s = MergeSession.from_text(DIFF3)
    assert s.ignore_side(0, "left") and s.unresolved_count == 1
    assert s.hunks()[0].ignored == frozenset({"left"})
    assert s.ignore_side(0, "left") is False
    assert s.ignore_side(0, "right")                        # both rejected: the middle applies
    h = s.hunks()[0]
    assert h.resolution == "manual" and h.manual == ("b",) and s.text() == "a\nb\nz\n"
    assert s.undo() and s.undo() and s.text() == DIFF3
    s.ignore_side(0, "right")
    assert s.apply_side(0, "left") == "left" and s.text() == "a\nl\nz\n"   # one rejected, the other applied
    assert s.ignore_side(0, "right") is False               # a resolved part is not rejected


def test_skipped_changes_are_part_of_undo():
    s = MergeSession.from_text(DIFF3)
    assert s.skip_change("left", 4, 5) and ("left", 4, 5) in s.skipped
    assert s.skip_change("left", 4, 5) is False
    assert s.undo() and not s.skipped and s.redo() and s.skipped


def test_one_undo_step_for_group():
    s = MergeSession.from_text(SAMPLE)
    with s.batch():
        s.resolve(0, "left")
        s.resolve(1, "right")
    assert s.unresolved_count == 0 and s.undo() and s.unresolved_count == 2 and not s.can_undo()
    with s.batch():
        pass
    assert not s.can_undo()                                 # an empty group is not a step


def test_undo_merges_consecutive_edits():
    s = MergeSession.from_text(SAMPLE)
    s.resolve(0, "left")
    t = s.shown_text()
    s.apply_edit(t.replace("left1", "left1x"))
    s.apply_edit(t.replace("left1", "left1xy"))
    s.undo()
    assert s.shown_text() == t


def test_simple_conflicts():
    def one(left, base, right):
        s = MergeSession.from_text(f"<<<<<<< A\n{left}\n||||||| O\n{base}\n=======\n{right}\n>>>>>>> B\n")
        return s.auto_resolve(), s

    n, s = one("x = 1", "x = 0", "x = 1")                   # the sides are equal
    assert n == 1 and s.text() == "x = 1\n" and s.hunks()[0].resolution == "left"
    n, s = one("x = 0", "x = 0", "x = 2")                   # only the right one changed
    assert n == 1 and s.hunks()[0].resolution == "right"
    n, s = one("def f(a, b, c):", "def f(a, b):", "def g(a, b):")       # different words of the same line
    assert n == 1 and s.text() == "def g(a, b, c):\n" and s.hunks()[0].resolution == "manual"
    assert s.undo() and s.unresolved_count == 1
    n, s = one("x = 1", "x = 0", "x = 2")                   # a real conflict stays
    assert n == 0 and s.unresolved_count == 1 and not s.can_undo()
    s = MergeSession.from_text(SAMPLE)                      # no base: no guessing
    assert s.auto_resolve() == 0


def test_base_diff3():
    t = "<<<<<<< HEAD\nl\n||||||| base\nb\n=======\nr\n>>>>>>> x\n"
    s = MergeSession.from_text(t)
    assert s.hunks()[0].base == ("b",) and s.text() == t and s.base_text() == "b\n"


def test_base_joined_from_consecutive_parts_without_guessing():
    text = ("glava\n<<<<<<< a\nL1\nvmes\nL2\n=======\nR1\nvmes\nR2\n>>>>>>> b\nrep\n"
                "<<<<<<< a\nL3\n=======\nR3\n>>>>>>> b\n")
    s = MergeSession.from_text(text)
    s.set_ancestors([(("glava",),) * 3, (("L1",), ("R1",), ("B1",)), (("vmes",),) * 3, (("L2",), ("R2",), ("B2",)),
                     (("rep",),) * 3, (("L3x",), ("R3",), ("B3",))])
    first, second = s.hunks()
    assert first.ancestor == ("B1", "vmes", "B2")
    assert second.ancestor is None                    # the sides do not match: no base rather than a wrong base


def test_word_merge_edge_cases():
    from agenticworkspace.merge import auto
    assert auto.merge(("a b c",), ("a X c",), ("a X c",)) == ("a X c",)             # equal sides
    assert auto.merge(None, ("x",), ("y",)) is None                                   # no guessing without a base
    assert auto.merge(("x",), (), ("x",)) == ()                                       # one side deleted
    assert auto.merge(("f(a, b)", "g()"), ("f(a2, b)", "g()"), ("f(a, b)", "g(1)")) == ("f(a2, b)", "g(1)")
    assert auto.merge(("a b",), ("a1 b",), ("a2 b",)) is None                         # the same word: a real conflict
    assert auto.merge(("a b",), ("a x b",), ("a y b",)) is None                       # insertions at the same place
    long = tuple("x" for _ in range(auto.MAX_TOKENS))
    assert auto.merge(long, long[:-1] + ("y",), ("z",) + long[1:]) is None         # above the limit no merge


def test_base_not_matched_at_wrong_place_for_equal_blocks():
    """The first conflict in the output with the base has no part of its own (a different split); an equal later block
    has other surroundings, so the first stays without a base and does not take someone else's."""
    block = "<<<<<<< a\nL\n=======\nR\n>>>>>>> b\n"
    s = MergeSession.from_text("prej1\n" + block + "vmes\n" + block + "konec\n")
    s.set_ancestors([(("prej1",),) * 3, (("L", "x"), ("R",), ("B0",)), (("vmes",),) * 3,
                     (("L",), ("R",), ("B2",)), (("konec",),) * 3])
    first, second = s.hunks()
    assert first.ancestor is None and second.ancestor == ("B2",)
    # a neighboring conflict the user already resolved into text: the surroundings on that side are not compared
    s = MergeSession.from_text("reseno\n" + block + "konec\n")
    s.set_ancestors([(("X",), ("Y",), ("Z",)), (("L",), ("R",), ("B",)), (("konec",),) * 3])
    assert s.hunks()[0].ancestor == ("B",)


def test_wand_tells_no_lines_from_empty_line():
    from agenticworkspace.merge import auto
    assert auto.merge(("a", "", "b"), ("a", "b"), ("a", "", "b", "c")) == ("a", "b", "c")
    assert auto.merge(("",), ("x",), ("", "y")) == ("x", "y")      # a base of "one empty line" is not "no lines"
    assert auto.merge((), ("",), ("", "")) is None                 # no base: additions on both sides
    assert auto.merge(("a", ""), ("a",), ("b", "")) is None        # touching changes stay a conflict


def test_wand_resolves_part_user_returned_to_base():
    s = MergeSession.from_text("a\n<<<<<<< x\nB\n||||||| o\nA\n=======\nA\n>>>>>>> y\nz\n")
    assert s.apply_edit("a\nA popravljeno\nz\n") and s.has_work
    assert s.apply_edit("a\nA\nz\n") and not s.has_work             # the middle is the base again: no manual middle
    assert s.auto_resolve() == 1 and s.text() == "a\nB\nz\n"

"""Merge Tool gutter buttons and tones (ui/components/merge_links.py)."""
import pytest

from agenticworkspace.merge.view import Link
from agenticworkspace.ui.components.merge_links import link_acts, link_class


def _k(state: str) -> Link:
    return Link("k1", "conflict", 1, (2, 4), (2, 3), state)


def _s(state: str, change: str = "modified") -> Link:
    return Link("s0", "change", 0, (2, 4), (2, 3), state, change)


def test_unresolved_conflict_has_arrow_and_reject():
    acts = link_acts(_k("unresolved"), "left")
    assert [(a["act"], a["glyph"]) for a in acts] == [("apply", "»"), ("ignore", "×")]
    assert "konflikt 2" in acts[1]["label"] and "levo" in acts[1]["label"]
    assert [a["glyph"] for a in link_acts(_k("unresolved"), "right")] == ["«", "×"]


def test_rejected_side_has_no_buttons_and_has_tone():
    assert link_acts(_k("ignored"), "left") == []
    assert link_class(_k("ignored")) == "other"


@pytest.mark.parametrize("state", ["used", "other", "manual"])
def test_resolved_conflict_has_no_reject(state):
    assert all(a["act"] != "ignore" for a in link_acts(_k(state), "right"))


def test_missing_change_has_arrow_and_reject():
    acts = link_acts(_s("missing", "added"), "right")
    assert [(a["act"], a["glyph"]) for a in acts] == [("apply", "«"), ("ignore", "×")]
    assert "dodane vrstice" in acts[1]["label"]
    assert link_acts(_s("applied"), "right") == []


def test_button_labels_differ():
    for k in (_k("unresolved"), _s("missing")):
        labels = [a["label"] for a in link_acts(k, "left")]
        assert len(set(labels)) == len(labels)

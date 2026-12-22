"""Main window state (`WorkspaceState`): defaults as before in the dicts, an unknown field is an error."""
import pytest

from agenticworkspace.ui.workspace.state import WorkspaceState


def test_default_state_matches_former_dicts() -> None:
    st = WorkspaceState()
    assert (st.view, st.branch, st.status) == ("project", "", None)
    assert (st.sync_due, st.syncing, st.last_sync) == (True, False, 0.0)
    assert not (st.busy or st.acting or st.offline or st.torn or st.restoring)
    assert (st.op, st.conflict_files, st.counts, st.shown_tasks, st.shown_agents) == (None, (), None, None, None)
    assert st.open_projects == [] and st.open_projects is not WorkspaceState().open_projects


def test_unknown_field_raises() -> None:
    with pytest.raises(AttributeError):
        WorkspaceState().sync_dew = True

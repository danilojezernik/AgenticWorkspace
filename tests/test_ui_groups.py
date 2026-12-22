"""EditorGroups: tab groups in the centre as siblings in one container (design 2026-11-29-razdeljen-urejevalnik)."""
from nicegui import Client, ui
from nicegui import events as ng_events
from nicegui.testing import User, UserInteraction

from agenticworkspace import i18n
from agenticworkspace.ui.components.editor_groups import EditorGroups
from agenticworkspace.ui.components.hidden_tabs import HiddenTabs, tab_title
from conftest import wait_until


def _page(path: str, agents: bool = False) -> dict:
    """A test page with EditorGroups and recording callbacks (`agents`: "+" also offers agents)."""
    st: dict = {"calls": []}

    @ui.page(path)
    def page():
        async def open_file() -> None:
            st["calls"].append(("file", None))

        def new_agent(agent_id: str, gid: str, all_permissions: bool) -> None:
            st["calls"].append((f"agent:{agent_id}{':all' if all_permissions else ''}", gid))

        extra = {"on_new_agent": new_agent} if agents else {}
        with ui.element("div").style("width:1200px;height:700px"):
            st["g"] = EditorGroups(on_new_task=lambda gid: st["calls"].append(("task", gid)),
                                   on_new_terminal=lambda gid: st["calls"].append(("terminal", gid)),
                                   on_open_file=open_file,
                                   on_change=lambda: st["calls"].append(("change", None)), **extra)
    return st


def _add(g: EditorGroups, key: str, gid: str | None = None):
    tabs, panels = g.host(gid)
    with tabs:
        tab = ui.tab(key)
    with panels, ui.tab_panel(key) as panel:
        ui.label(f"vsebina {key}")
    g.register(key, gid)
    return tab, panel


def _fire(user: User, tip: str, args: dict) -> None:
    """A page event (`emitEvent` from groups.js) through the layout's listeners."""
    layout = user.client.layout
    ev = ng_events.GenericEventArguments(sender=layout, client=user.client, args=args)
    for listener in list(layout._event_listeners.values()):
        if listener.type == tip:
            listener.handler(ev)


async def test_one_group_and_empty_state(user: User) -> None:
    st = _page("/groups-empty")
    await user.open("/groups-empty")
    await user.should_see(marker="empty-center")
    await user.should_see(marker="group:g1")
    _add(st["g"], "a.py")
    await user.should_not_see(marker="empty-center")
    assert st["g"].active_key() == "a.py"


async def test_split_does_not_redraw_neighbours(user: User) -> None:
    st = _page("/groups-split")
    await user.open("/groups-split")
    g: EditorGroups = st["g"]
    _add(g, "a")
    tab_b, _ = _add(g, "b")
    tabs1, panels1 = g.host("g1")
    stars_tabs, stars_panels = tabs1.parent_slot.parent, panels1.parent_slot.parent
    g.tree.split("b", "right")
    g.refresh_layout()
    assert g.host("g1") == (tabs1, panels1)
    assert tabs1.parent_slot.parent is stars_tabs and panels1.parent_slot.parent is stars_panels
    await user.should_see(marker="group:g2")
    await user.should_see(marker="separator:s1")
    assert tab_b.parent_slot.parent is g.host("g2")[0]
    assert g.active_key() == "b"


async def test_relocate_moves_tab_and_panel(user: User) -> None:
    st = _page("/groups-relocate")
    await user.open("/groups-relocate")
    g: EditorGroups = st["g"]
    _add(g, "a")
    tab_b, panel_b = _add(g, "b")
    _add(g, "c")
    g.tree.split("c", "right")
    g.refresh_layout()
    g.relocate("b", "g2", tab_b, panel_b)
    tabs2, panels2 = g.host("g2")
    assert tab_b.parent_slot.parent is tabs2 and panel_b.parent_slot.parent is panels2
    assert g.tree.group_of("b").id == "g2" and tabs2.value == "b" and g.host("g1")[0].value == "a"


async def test_relocate_into_own_group_only_activates(user: User) -> None:
    """The "Move to …" menu does not offer the own group; if it comes, the tab stays in place and becomes active."""
    st = _page("/groups-relocate-own")
    await user.open("/groups-relocate-own")
    g: EditorGroups = st["g"]
    tab_a, panel_a = _add(g, "a")
    _add(g, "b")
    _add(g, "c")
    g.relocate("a", "g1", tab_a, panel_a)
    assert g.tree.group("g1").keys == ["a", "b", "c"] and g.active_key() == "a"


async def test_layout_change_brings_active_tabs_into_view(user: User, monkeypatch) -> None:
    """After a split (and every layout change) groups.js brings each group's active tab into view; without a layout
    change (only a tab switch) there is no call — Quasar does that itself."""
    st = _page("/groups-reveal")
    await user.open("/groups-reveal")
    g: EditorGroups = st["g"]
    calls: list[str] = []
    monkeypatch.setattr(type(user.client), "run_javascript",
                        lambda self, code, **_kw: calls.append(code))
    _add(g, "a")
    _add(g, "b")
    g.activate("a")
    g.refresh_layout()                                  # the same layout: no call
    assert not [k for k in calls if "awGroups.reveal" in k]
    g.tree.split("b", "right")
    g.refresh_layout()
    assert [k for k in calls if f"awGroups.reveal('{g.root.html_id}')" in k]


async def test_fresh_page_brings_active_tabs_into_view(user: User, monkeypatch) -> None:
    """The first build (and a layout restore) runs before the page connects: the `reveal` call is still emitted (NiceGUI
    sends it on connecting), otherwise groups.js would not watch the rows and the active tab would not stay in view
    after a width change."""
    st = _page("/groups-reveal-start")
    calls: list[str] = []
    monkeypatch.setattr(Client, "run_javascript", lambda self, code, **_kw: calls.append(code))
    await user.open("/groups-reveal-start")
    g: EditorGroups = st["g"]
    assert [k for k in calls if f"awGroups.reveal('{g.root.html_id}')" in k]


def _hidden(user: User, gid: str, *tabs: ui.element, ids: list[str] | None = None) -> ui.menu:
    """Click ▾ of group `gid`; the browser (`awTabs.hidden`) reports the ids of tabs that are not fully visible."""
    btn = next(iter(user.find(marker=f"hidden-tabs:{gid}").elements))
    UserInteraction(user, {btn}, None).trigger("click", {"ids": ids if ids is not None else [t.html_id for t in tabs]})
    return next(e for e in btn.descendants() if isinstance(e, ui.menu))


def _items(menu: ui.menu) -> list[tuple[str, str]]:
    """(marker, caption) of the hidden tabs menu items."""
    return [(", ".join(e._markers), next(s.text for s in e.descendants() if isinstance(s, ui.item_section)))
            for e in menu.descendants() if isinstance(e, ui.menu_item)]


async def test_hidden_tabs_menu_and_choice(user: User) -> None:
    """▾ lists the tabs the browser reported as hidden (by caption, not key); it discards unknown ids; a choice
    activates the tab. Another click rebuilds the menu (the items are not duplicated)."""
    st = _page("/groups-hidden")
    await user.open("/groups-hidden")
    g: EditorGroups = st["g"]
    _add(g, "a")
    tab_b, _ = _add(g, "b")
    tab_c, _ = _add(g, "c")
    g.activate("a")
    menu = _hidden(user, "g1", ids=[tab_b.html_id, tab_c.html_id, "c999999"])
    assert _items(menu) == [("hidden-tab:b", "b"), ("hidden-tab:c", "c")]
    assert menu.value is True
    menu.close()  # click outside; a ▾ click with the menu open closes it
    menu = _hidden(user, "g1", tab_b, tab_c)
    assert len(_items(menu)) == 2
    user.find(marker="hidden-tab:c").click()
    assert g.active_key() == "c"


async def test_hidden_tabs_toggle_and_aria_expanded(user: User) -> None:
    """▾ is a toggle like other buttons with a menu: a click while the menu is open closes it (Quasar does not count a
    click on the anchor as a click outside, so it would stay open); `aria-expanded` follows the menu (also when closed
    by a click outside)."""
    st = _page("/groups-hidden-toggle")
    await user.open("/groups-hidden-toggle")
    g: EditorGroups = st["g"]
    _add(g, "a")
    tab_b, _ = _add(g, "b")
    g.activate("a")
    btn = next(iter(user.find(marker="hidden-tabs:g1").elements))
    assert btn.props.get("aria-expanded") == "false"
    menu = _hidden(user, "g1", tab_b)
    assert menu.value is True and btn.props.get("aria-expanded") == "true"
    menu = _hidden(user, "g1", tab_b)
    assert menu.value is False and btn.props.get("aria-expanded") == "false"
    menu = _hidden(user, "g1", tab_b)
    menu.close()                                                # click outside (Esc, another element)
    assert btn.props.get("aria-expanded") == "false"


async def test_tab_title_skips_empty_label(user: User) -> None:
    """The tab's name in the ▾ menu is the first NON-empty label; without one the caption or the name — never an empty
    item."""
    st: dict = {}

    @ui.page("/tab-title-empty")
    def page():
        with ui.tabs():
            st["z_imenom"] = ui.tab("k1", label="")
            with st["z_imenom"]:
                ui.label("")
                ui.label("main.py")
            st["brez"] = ui.tab("k2", label="")
            with st["brez"]:
                ui.label("  ")

    await user.open("/tab-title-empty")
    assert tab_title(st["z_imenom"]) == "main.py"
    assert tab_title(st["brez"]) == "k2"


async def test_hidden_tabs_empty_list_does_not_open(user: User) -> None:
    """Everything fit meanwhile (or a click without a measurement): the menu does not open and has no items."""
    st = _page("/groups-hidden-empty")
    await user.open("/groups-hidden-empty")
    g: EditorGroups = st["g"]
    _add(g, "a")
    menu = _hidden(user, "g1")
    assert menu.value is False and _items(menu) == []
    user.find(marker="hidden-tabs:g1").click()              # click without arguments
    assert menu.value is False


async def test_hidden_tab_closed_while_menu_open(user: User) -> None:
    """The tab closes while the menu is open: choosing its item does nothing."""
    st = _page("/groups-hidden-closed")
    await user.open("/groups-hidden-closed")
    g: EditorGroups = st["g"]
    _add(g, "a")
    tab_b, panel_b = _add(g, "b")
    g.activate("a")
    _hidden(user, "g1", tab_b)
    g.discard("b", tab_b, panel_b)
    user.find(marker="hidden-tab:b").click()
    assert g.active_key() == "a" and g.tree.group_of("b") is None


async def test_hidden_tab_closed_while_menu_open_does_not_call_choice(user: User) -> None:
    """General (applies also to the dock, where `on_pick` = `set_value` without a check): a tab that disappeared from
    the row while the menu was open does not call `on_pick` — otherwise the row would get a value without a tab (empty
    dock)."""
    chosen: list[str] = []
    st: dict = {}

    @ui.page("/hidden-general")
    def page():
        with ui.row().classes("aw-tabgroup"):
            st["tabs"] = ui.tabs().classes("aw-tabs")
            with st["tabs"]:
                st["a"] = ui.tab("a")
                st["b"] = ui.tab("b")
            HiddenTabs(st["tabs"], chosen.append, mark="hidden-tabs:test")

    await user.open("/hidden-general")
    btn = next(iter(user.find(marker="hidden-tabs:test").elements))
    UserInteraction(user, {btn}, None).trigger("click", {"ids": [st["a"].html_id, st["b"].html_id]})
    st["tabs"].remove(st["b"])
    user.find(marker="hidden-tab:b").click()
    user.find(marker="hidden-tab:a").click()
    assert chosen == ["a"]


async def test_hidden_tabs_foreign_row(user: User) -> None:
    """The menu of this group discards a tab id from another group."""
    st = _page("/groups-hidden-foreign")
    await user.open("/groups-hidden-foreign")
    g: EditorGroups = st["g"]
    _add(g, "a")
    tab_b, _ = _add(g, "b")
    g.tree.split("b", "right")
    g.refresh_layout()
    menu = _hidden(user, "g1", tab_b)
    assert _items(menu) == [] and menu.value is False


async def test_relocate_into_group_that_is_gone(user: User) -> None:
    """The "Move to" submenu remembers the group on opening; if it disappeared meanwhile, the move does nothing."""
    st = _page("/groups-relocate-gone")
    await user.open("/groups-relocate-gone")
    g: EditorGroups = st["g"]
    _add(g, "a")
    tab_b, panel_b = _add(g, "b")
    tab_c, panel_c = _add(g, "c")
    g.tree.split("c", "right")
    g.refresh_layout()                            # tab b's submenu would offer "next to c" (g2)
    g.discard("c", tab_c, panel_c)                # g2 disappears meanwhile
    calls = len(st["calls"])
    g.relocate("b", "g2", tab_b, panel_b)
    assert [x.keys for x in g.tree.groups()] == [["a", "b"]] and g.active_key() == "b"
    assert tab_b.parent_slot.parent is g.host("g1")[0] and len(st["calls"]) == calls


async def test_menu_counts_only_loaded_tabs(user: User) -> None:
    """During a layout restore the tree also has keys of files still loading (without a tab): the menu does not count
    them, and a group with them has the file name, not the path, in "Move to"."""
    st = _page("/groups-menu-loading")
    await user.open("/groups-menu-loading")
    g: EditorGroups = st["g"]
    _add(g, "a")
    _add(g, "c")
    g.tree.split("c", "right")
    g.refresh_layout()
    g.tree.add("b", "g1")                     # still loading
    g.tree.add("pod/d.py", "g2")              # still loading, active in g2
    g.activate("a")
    UserInteraction(user, {g.tab("a")}, None).trigger("contextmenu", {"x": 1, "y": 1})
    for m in ("tab-split-right:a", "tab-split-down:a", "tab-close-others:a"):
        assert next(iter(user.find(marker=m).elements)).props.get("disable") is True, m
    await user.should_see("ob d.py")


async def test_plus_in_group_calls_with_group_id(user: User) -> None:
    st = _page("/groups-plus")
    await user.open("/groups-plus")
    g: EditorGroups = st["g"]
    _add(g, "a")
    _add(g, "b")
    g.tree.split("b", "right")
    g.refresh_layout()
    menu = next(iter(user.find(marker="center-new-menu:g2").elements))
    menu.open()
    user.find(marker="center-new-task:g2").click()
    menu.open()
    user.find(marker="center-new-terminal:g2").click()
    await wait_until(lambda: [k for k in st["calls"] if k[0] != "change"] == [("task", "g2"), ("terminal", "g2")])


async def test_plus_in_group_offers_agents_with_group_id(user: User) -> None:
    """The centre's "+" offers the same agents as the dock's "+" (the `AGENTS` registry); the choice gets the agent's
    and the group's id."""
    st = _page("/groups-plus-agents", agents=True)
    await user.open("/groups-plus-agents")
    g: EditorGroups = st["g"]
    _add(g, "a")
    _add(g, "b")
    g.tree.split("b", "right")
    g.refresh_layout()
    menu = next(iter(user.find(marker="center-new-menu:g2").elements))
    items = [c for c in menu.default_slot.children if isinstance(c, ui.menu_item)]
    assert [next(iter(c.default_slot.children)).text for c in items] == \
        ["Nova naloga", "Nov terminal", "Claude Code v terminalu", "Claude Code v terminalu – vsa dovoljenja",
         "Codex v terminalu"]
    menu.open()
    user.find(marker="center-agent-all:claude:g2").click()
    await wait_until(lambda: ("agent:claude:all", "g2") in st["calls"])
    menu.open()
    user.find(marker="center-agent:codex:g2").click()
    await wait_until(lambda: ("agent:codex", "g2") in st["calls"])


async def test_empty_center_offers_agents(user: User) -> None:
    """Besides "New task" (the only primary button) the empty state has the agents from `AGENTS` — like the "+" menu; a
    click starts the agent in the first group. Claude Code first asks how: as usual or with all permissions."""
    st = _page("/groups-empty-agents", agents=True)
    await user.open("/groups-empty-agents")
    await user.should_see(marker="empty-center")
    buttons = {spec: next(iter(user.find(marker=f"empty-agent:{spec}").elements)) for spec in ("claude", "codex")}
    assert [g.props.get("label") for g in buttons.values()] == ["Claude Code v terminalu", "Codex v terminalu"]
    assert all("aw-btn--pri" not in g.classes for g in buttons.values())
    user.find(marker="empty-agent:codex").click()
    await wait_until(lambda: ("agent:codex", "g1") in st["calls"])
    user.find(marker="empty-agent:claude").click()
    await user.should_see("Običajno", marker="empty-agent-start:claude")
    assert not [c for c in st["calls"] if c[0].startswith("agent:claude")]
    user.find(marker="empty-agent-start:claude").click()
    await wait_until(lambda: ("agent:claude", "g1") in st["calls"])
    user.find(marker="empty-agent:claude").click()
    await user.should_see("Vsa dovoljenja", marker="empty-agent-all:claude")
    user.find(marker="empty-agent-all:claude").click()
    await wait_until(lambda: ("agent:claude:all", "g1") in st["calls"])


async def test_empty_center_without_agents(user: User) -> None:
    _page("/groups-empty-without-agents")
    await user.open("/groups-empty-without-agents")
    await user.should_see(marker="empty-center")
    await user.should_not_see(marker="empty-agent:claude")


async def test_mouse_press_in_center_closes_tab_menu(user: User) -> None:
    """The tab menu has `no-parent-event` (the anchor is the whole centre): a mouse press in the centre closes it
    itself, otherwise it would stay open on a click in the editor or another tab; it opens with hide → show (a second
    right click moves it)."""
    st = _page("/groups-menu-close")
    await user.open("/groups-menu-close")
    g: EditorGroups = st["g"]
    press = [lst.js_handler for lst in g.root._event_listeners.values() if lst.type == "mousedown"]
    assert press == [f"() => getElement({g._menu.id})?.hide()"]


async def test_plus_in_group_without_agents_only_task_and_terminal(user: User) -> None:
    """Without `on_new_agent` (embedding without an agent session) the menu stays New task · New terminal."""
    _page("/groups-plus-without-agents")
    await user.open("/groups-plus-without-agents")
    menu = next(iter(user.find(marker="center-new-menu:g1").elements))
    items = [c for c in menu.default_slot.children if isinstance(c, ui.menu_item)]
    assert [next(iter(c.default_slot.children)).text for c in items] == ["Nova naloga", "Nov terminal"]


async def test_aw_group_ratio_updates_tree(user: User) -> None:
    st = _page("/groups-ratio")
    await user.open("/groups-ratio")
    g: EditorGroups = st["g"]
    _add(g, "a")
    _add(g, "b")
    g.tree.split("b", "right")
    g.refresh_layout()
    _fire(user, "aw_group_ratio", {"root": g.root.html_id, "split": "s1", "ratio": 30})
    assert g.tree.rects()["g1"].width == 30
    assert g.view("g1").style["width"].startswith("calc(30%") and g.view("g2").style["left"].startswith("calc(30%")
    _fire(user, "aw_group_ratio", {"root": "c-drug", "split": "s1", "ratio": 70})  # another container: ignore
    assert g.tree.rects()["g1"].width == 30


async def test_discard_last_hides_group(user: User) -> None:
    st = _page("/groups-discard")
    await user.open("/groups-discard")
    g: EditorGroups = st["g"]
    _add(g, "a")
    tab_b, panel_b = _add(g, "b")
    g.tree.split("b", "right")
    g.refresh_layout()
    await user.should_see(marker="group:g2")
    g.discard("b", tab_b, panel_b)
    await user.should_not_see(marker="group:g2")
    await user.should_not_see(marker="separator:s1")
    assert g.active_key() == "a" and g.tree.active_id == "g1"


async def test_click_in_inactive_group_activates_it(user: User) -> None:
    st = _page("/groups-click")
    await user.open("/groups-click")
    g: EditorGroups = st["g"]
    _add(g, "a")
    _add(g, "b")
    g.tree.split("b", "right")
    g.refresh_layout()
    assert g.tree.active_id == "g2"
    user.find(marker="group:g1").trigger("pointerdown")
    assert g.tree.active_id == "g1" and g.active_key() == "a"
    assert "aw-cgroup--on" in g.view("g1").classes and "aw-cgroup--on" not in g.view("g2").classes


async def test_programmatic_change_in_inactive_group_keeps_it_inactive(user: User) -> None:
    """Focus 2: closing a tab in an inactive group (e.g. the tree deletes a file) leaves the active group."""
    st = _page("/groups-inactive")
    await user.open("/groups-inactive")
    g: EditorGroups = st["g"]
    tab_a, panel_a = _add(g, "a")
    _add(g, "b")
    _add(g, "c")
    g.tree.split("c", "right")
    g.refresh_layout()
    g.discard("a", tab_a, panel_a)
    assert g.tree.active_id == "g2" and g.host("g1")[0].value == "b" and g.active_key() == "c"


async def test_cycle_in_active_group_among_given(user: User) -> None:
    st = _page("/groups-cycle")
    await user.open("/groups-cycle")
    g: EditorGroups = st["g"]
    for k in ("a", "b", "c", "d"):
        _add(g, k)
    g.tree.split("d", "right")
    g.refresh_layout()
    g.activate("a")
    g.cycle(1, ["a", "c", "d"])
    assert g.active_key() == "c"
    g.cycle(1, ["a", "c", "d"])
    assert g.active_key() == "a"       # "d" is in another group
    g.cycle(-1, ["a", "c", "d"])
    assert g.active_key() == "c"


# --- dragging tabs (design 2026-11-29-vlecenje-zavihkov) --------
def _drop(user: User, g: EditorGroups, key: str, gid: str, where: str, before: str | None = None,
           override: dict | None = None) -> None:
    """The `aw_tab_drop` event as drag.js emits it (tabs by html id); `override` overrides the arguments."""
    args = {"root": g.root.html_id, "tab": g.tab(key).html_id, "gid": gid, "where": where,
            "before": g.tab(before).html_id if before is not None else None}
    args.update(override or {})
    _fire(user, "aw_tab_drop", args)


async def test_aw_tab_drop_left_splits_target(user: User) -> None:
    st = _page("/drag-left")
    await user.open("/drag-left")
    g: EditorGroups = st["g"]
    for k in "abc":
        _add(g, k)
    g.tree.split("c", "right")
    g.refresh_layout()
    _drop(user, g, "b", "g2", "left")
    assert [x.keys for x in g.tree.groups()] == [["a"], ["b"], ["c"]] and g.active_key() == "b"
    assert g.tab("b").parent_slot.parent is g.host(g.tree.group_of("b").id)[0]


async def test_aw_tab_drop_row_reorders_without_moving_panel(user: User) -> None:
    st = _page("/drag-row")
    await user.open("/drag-row")
    g: EditorGroups = st["g"]
    _add(g, "a")
    _add(g, "b")
    _, panel_c = _add(g, "c")
    _drop(user, g, "c", "g1", "tabs", before="a")
    assert g.tree.group("g1").keys == ["c", "a", "b"]
    assert [t.props.get("name") for t in g.host("g1")[0].default_slot.children] == ["c", "a", "b"]
    assert panel_c.parent_slot.parent is g.host("g1")[1]


async def test_aw_tab_drop_center_to_end(user: User) -> None:
    st = _page("/drag-center")
    await user.open("/drag-center")
    g: EditorGroups = st["g"]
    for k in "abc":
        _add(g, k)
    g.tree.split("c", "right")
    g.refresh_layout()
    _drop(user, g, "a", "g2", "center")
    assert [x.keys for x in g.tree.groups()] == [["b"], ["c", "a"]] and g.active_key() == "a"


async def test_aw_tab_drop_invalid_ignored(user: User) -> None:
    st = _page("/drag-invalid")
    await user.open("/drag-invalid")
    g: EditorGroups = st["g"]
    _add(g, "a")
    _add(g, "b")
    g.tree.split("b", "right")                              # g1 [a] | g2 [b]
    g.refresh_layout()
    before = g.tree.snapshot()
    for where, gid, kw in [("left", "g2", {"root": "c-drug"}), ("left", "g2", {"tab": "c999999"}),
                         ("left", "g9", {}), ("diagonal", "g2", {}), ("center", "g1", {}), ("left", "g1", {}),
                         ("tabs", "g1", {"before": "c999999"})]:
        _drop(user, g, "a", gid, where, override=kw)
        assert g.tree.snapshot() == before, (where, gid, kw)


async def test_aw_tab_drop_stale_before_ignored(user: User) -> None:
    """Tab `before` closed during the drag: the drop is ignored (not placed at the end)."""
    st = _page("/drag-stale-before")
    await user.open("/drag-stale-before")
    g: EditorGroups = st["g"]
    for k in "abc":
        _add(g, k)
    before = g.tree.snapshot()
    _drop(user, g, "a", "g1", "tabs", override={"before": "c999999"})
    assert g.tree.snapshot() == before


async def test_drop_in_row_brings_active_into_view(user: User, monkeypatch) -> None:
    st = _page("/drag-reveal")
    await user.open("/drag-reveal")
    g: EditorGroups = st["g"]
    for k in "abc":
        _add(g, k)
    calls: list[str] = []
    monkeypatch.setattr(type(user.client), "run_javascript", lambda self, code, **_kw: calls.append(code))
    _drop(user, g, "c", "g1", "tabs", before="a")         # the same layout, a different order
    assert [k for k in calls if f"awGroups.reveal('{g.root.html_id}')" in k]


async def test_tab_has_drag_listener(user: User) -> None:
    st = _page("/drag-listener")
    await user.open("/drag-listener")
    g: EditorGroups = st["g"]
    _add(g, "a")
    assert any(ls.type == "pointerdown" and "awDrag.start" in (ls.js_handler or "")
               for ls in g.tab("a")._event_listeners.values())


async def test_hidden_tabs_label_in_ui_language(user: User) -> None:
    """The ▾ button's aria-label and tooltip come from the catalogue (English UI: "Hidden tabs")."""
    i18n.init("en")

    @ui.page("/hidden-tabs-en")
    def page():
        with ui.row().classes("aw-tabgroup"):
            tabs = ui.tabs().classes("aw-tabs")
            with tabs:
                ui.tab("a")
            HiddenTabs(tabs, lambda _name: None, mark="hidden-tabs-en")

    await user.open("/hidden-tabs-en")
    btn = next(iter(user.find(marker="hidden-tabs-en").elements))
    assert btn.props["aria-label"] == "Hidden tabs"
    assert [e.text for e in btn.descendants() if isinstance(e, ui.tooltip)] == ["Hidden tabs"]

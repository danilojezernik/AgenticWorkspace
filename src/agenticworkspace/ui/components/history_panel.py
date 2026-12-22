"""The "Prompt history" view of the left panel (DESIGN §4.1, left panel): sent Chat messages of the project by day,
search, a click inserts the text into the Chat input, "Open chat", "Clear" with confirmation. Data:
`chat/history.py`."""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from nicegui import run, ui

from agenticworkspace.chat import history
from agenticworkspace.i18n import t, tn
from agenticworkspace.models import PromptHistory
from agenticworkspace.ui.components import dialogs, theme

_log = logging.getLogger("agenticworkspace.history")

SHOWN = 200             # at most this many entries drawn (search narrows)
TIP_MAX = 400           # text characters in a row's tooltip
EMPTY = "prompt_history.empty"
LOAD_FAILED = "prompt_history.load_failed"


def local(at: datetime) -> datetime:
    """Entry time in the local zone (SQLite returns UTC time without a zone)."""
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone()


def day_label(day: date, today: date) -> str:
    """Group header: "Today", "Yesterday", else "Mon, 14 Dec" (with the year if not this year)."""
    if day == today:
        return t("format.day.today")
    if day == today - timedelta(days=1):
        return t("format.day.yesterday")
    wd, mon = t(f"format.weekday_short.{day.weekday()}"), t(f"format.month_short.{day.month}")
    if day.year == today.year:
        return t("format.weekday_date", wd=wd, d=day.day, m=day.month, mon=mon)
    return t("format.weekday_date_year", wd=wd, d=day.day, m=day.month, y=day.year, mon=mon)


def images_label(n: int) -> str:
    """"1 image", "2 images" … — plural forms from the catalog (Slovene has a dual)."""
    return tn("prompt_history.images", n)


def first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


class HistoryPanel:
    """The project's entries. `on_insert(text)` inserts into the Chat input, `on_open(chat_record_id)` opens the chat,
    `title_of(chat_record_id)` = title of the open chat or None (closed — the "Open chat" button is not drawn)."""

    def __init__(self, project_id: int, project_name: str, *, on_insert: Callable[[str], Any],
                 on_open: Callable[[int], Any], title_of: Callable[[int], str | None]) -> None:
        self.project_id = project_id
        self.project_name = project_name
        self.on_insert = on_insert
        self.on_open = on_open
        self.title_of = title_of
        self.query = ""
        self.search: ui.input | None = None
        self.clear_btn: ui.button | None = None
        self.body: ui.column | None = None
        self._gen = 0                           # the latest read: an older response does not overwrite a newer one

    def build(self) -> None:
        with ui.column().classes("aw-hist w-full gap-0").mark("history-view"):
            with ui.row().classes("aw-hist-bar no-wrap"):
                self.search = ui.input(placeholder=t("prompt_history.search")) \
                    .props("outlined dense clearable debounce=250") \
                    .classes("aw-field aw-hist-search").mark("history-search")
                theme.attrs(self.search, {"aria-label": t("prompt_history.search")})
                self.search.on_value_change(lambda e: self._set_query(e.value or ""))
                self.clear_btn = ui.button(icon="delete_sweep", color=None, on_click=self.confirm_clear) \
                    .classes("aw-btn aw-btn--ghost aw-btn--icon") \
                    .props("flat").mark("history-clear")
                theme.attrs(self.clear_btn, {"aria-label": t("prompt_history.clear_tip")})
                with self.clear_btn:
                    ui.tooltip(t("prompt_history.clear_tip"))
            self.body = ui.column().classes("aw-hist-list w-full gap-0").props("role=list")
            theme.attrs(self.body, {"aria-label": t("prompt_history.list_label")})

    async def _set_query(self, value: str) -> None:
        self.query = value
        await self.refresh()

    async def refresh(self) -> None:
        self._gen += 1
        gen, query = self._gen, self.query
        try:
            rows, total, everything = await run.io_bound(history.find, self.project_id, query, SHOWN)
        except Exception:  # noqa: BLE001 — the view shows the error, the app goes on
            _log.warning("Could not read the prompt history.", exc_info=True)
            rows, total, everything = None, 0, 0
        if gen != self._gen or self.body is None or self.body.is_deleted:
            return                                  # a newer read meanwhile or a closed page
        if self.clear_btn is not None:
            self.clear_btn.set_enabled(everything > 0)
        self.body.clear()
        with self.body:
            if rows is None:
                theme.empty("error_outline", t(LOAD_FAILED), action=(t("common.retry"), "refresh", self.refresh))
            else:
                self._fill(rows, total)

    def _fill(self, rows: list[PromptHistory], total: int) -> None:
        if not rows:
            if self.query.strip():
                theme.empty("search_off", t("prompt_history.no_matches", query=self.query.strip()),
                            action=(t("prompt_history.clear_search"), "close", self._reset_query))
            else:
                theme.empty("history", t(EMPTY))
            return
        today = datetime.now().astimezone().date()
        days: dict[date, list[PromptHistory]] = {}
        for r in rows:
            days.setdefault(local(r.at).date(), []).append(r)
        for day, items in days.items():
            with ui.row().classes("aw-ghead"):
                ui.label(day_label(day, today))
                ui.label(str(len(items))).classes("aw-count")
            for r in items:
                self._row(r)
        if total > len(rows):
            ui.label(t("prompt_history.more", shown=len(rows), total=total)).classes("aw-note aw-hist-more")

    def _reset_query(self) -> None:
        if self.search is not None:
            self.search.set_value("")           # triggers `_set_query`

    def _row(self, r: PromptHistory) -> None:
        at = local(r.at)
        line = first_line(r.text) or images_label(r.images)
        title = self.title_of(r.chat_record_id) if r.chat_record_id is not None else None
        tip = r.text[:TIP_MAX] + ("…" if len(r.text) > TIP_MAX else "")
        tip += "\n\n" + (t("prompt_history.tip_chat", title=title) if title is not None
                         else t("prompt_history.tip_chat_closed"))
        if r.images:
            tip += " · " + tn("prompt_history.tip_images", r.images)
        tip += "\n" + t("prompt_history.tip_insert")
        with ui.element("div").classes("aw-row aw-hist-row").props("role=listitem tabindex=0") \
                .mark(f"history-row:{r.id}") as row:
            theme.attrs(row, {"title": tip, "aria-label": t("prompt_history.row_label", time=f"{at:%H:%M}", text=line)})
            ui.label(f"{at:%H:%M}").classes("aw-hist-time aw-num")
            ui.label(line).classes("aw-name aw-hist-text")
            if r.images:
                with ui.row().classes("aw-hist-imgs no-wrap"):
                    ui.icon("image")
                    ui.label(str(r.images))
            if title is not None:
                rid = r.chat_record_id
                btn = ui.button(icon="open_in_new", color=None, on_click=lambda _e, c=rid: self.on_open(c)) \
                    .classes("aw-btn aw-btn--ghost aw-btn--icon aw-hist-open").props("flat") \
                    .on("click.stop", lambda: None).mark(f"history-open:{r.id}")
                theme.attrs(btn, {"aria-label": t("prompt_history.open_chat_label", title=title)})
                with btn:
                    ui.tooltip(t("prompt_history.open_chat"))
        row.on("click", lambda _e, text=r.text: self.on_insert(text))
        row.on("keydown.enter.self", lambda _e, text=r.text: self.on_insert(text))

    async def confirm_clear(self) -> None:
        dialog, card = dialogs.dialog_card(t("prompt_history.clear_title"), size=None,
                                           marker="history-clear-dialog")
        with dialog, card:
            ui.label(t("prompt_history.clear_question", name=self.project_name))
            ok = dialogs.dialog_buttons(dialog, t("common.clear"), "history-clear-confirm", cancel_value=False)
            assert ok is not None
            ok.on_click(lambda: dialog.submit(True))
        result = bool(await dialog)
        dialog.delete()                         # the old dialog must not stay in the page (duplicate markers)
        if result:
            await run.io_bound(history.clear, self.project_id)
            await self.refresh()

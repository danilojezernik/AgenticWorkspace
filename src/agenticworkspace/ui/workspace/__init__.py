"""Main window `/work`: title bar, left rail, panels with saved sizes, tree, editor tabs."""
from __future__ import annotations

from nicegui import Client, run, ui
from starlette.responses import RedirectResponse

from agenticworkspace.projects import service
from agenticworkspace.ui.components import theme

from . import page


def register() -> None:
    @ui.page("/work")
    async def work(client: Client, project: int | None = None):
        project_id = project if project is not None else service.last_project_id()
        ctx = None
        if project_id is not None:
            try:
                ctx = await run.io_bound(service.context, project_id)
            except KeyError:
                ctx = None
        if ctx is None or not await run.io_bound(ctx.root.is_dir):
            return RedirectResponse("/")
        try:
            await _build(client, ctx)
        finally:
            theme.splash_done(client)           # the splash image goes away once the screen is built


async def _build(client: Client, ctx: service.ProjectContext) -> None:
    """Build the page; `work` calls it through this module's globals so a test can replace it."""
    await page.Workspace(client, ctx).build()

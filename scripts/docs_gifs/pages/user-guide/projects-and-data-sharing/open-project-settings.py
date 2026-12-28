#!/usr/bin/env python3
"""Record switching Settings to the Project tab with a smoothly moving cursor.

Run from the repository root:

    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=open-project-settings
    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=open-project-settings PREVIEW=1
    task docs-record SCRIPT=projects-and-data-sharing GIF=open-project-settings ARGS=--move-ms=1600

Install Chromium with ``task docs-record-install``.
Authentication uses QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD from the root
.env or environment, or an existing session supplied with --storage-state.
The admin must own "admin's project", which every recording starts in.
The macro changes no data, so it needs no API setup and can be rerun as is.
The video starts on Settings with the Appearance tab open, switches to the Project tab,
and holds on the project member list. --preview only hovers the Project tab.
Recordings are saved under .tmp/docs-gifs/user-guide/projects-and-data-sharing/. GIF
conversion needs ffmpeg.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from common import (
    build_parser,
    glide,
    load_env,
    park_cursor,
    parse_args,
    project_id,
    record,
    run,
    ui_base,
)

if TYPE_CHECKING:
    import argparse

    from common import Cursor

PROJECT_ID = project_id()
PROJECT_NAME = "admin's project"
PROJECT_STORAGE_KEY = "qdash_current_project_id"


def settings_tab(page: Any, name: str, *, active: bool = False) -> Any:
    """Return the Settings tab with the given label, optionally only when active."""
    selector = ".tabs a.tab.tab-active" if active else ".tabs a.tab"
    return page.locator(selector).filter(has_text=name)


async def open_settings_page(page: Any, start_url: str) -> Cursor:
    """Load Settings on the Appearance tab in admin's project before recording starts."""
    # Open Settings and confirm the login succeeded.
    await page.goto(start_url, wait_until="networkidle")
    if "/login" in page.url:
        raise SystemExit("Login failed; check QDASH_ADMIN_PASSWORD in .env")
    # Wait for Settings to render on the Appearance tab.
    await settings_tab(page, "Appearance", active=True).wait_for(state="visible")
    await settings_tab(page, "Project").wait_for(state="visible")
    # Wait until the current project settles on admin's project.
    for _ in range(120):
        stored = await page.evaluate(f"localStorage.getItem({PROJECT_STORAGE_KEY!r})")
        if stored == PROJECT_ID and f"project={PROJECT_ID}" in page.url:
            break
        await page.wait_for_timeout(250)
    else:
        raise SystemExit(f"Settings did not settle on {PROJECT_NAME!r} within 30 s")
    # Park the cursor at its start position.
    await page.wait_for_timeout(800)
    return await park_cursor(page)


async def open_project_tab(page: Any, cursor: Cursor, *, preview: bool, move_ms: int) -> None:
    """Switch Settings to the Project tab and hold on the member list."""
    # Move to the Project tab; --preview stops here.
    tab = settings_tab(page, "Project")
    await page.wait_for_timeout(1200)
    await glide(page, tab, cursor, move_ms)
    if preview:
        await page.wait_for_timeout(1800)
        return
    # Open the Project tab and wait for admin's project member list.
    await tab.click()
    await settings_tab(page, "Project", active=True).wait_for(state="visible")
    await page.get_by_text("Owner controls", exact=True).wait_for(state="visible")
    if await page.get_by_text(PROJECT_NAME, exact=True).count() == 0:
        raise SystemExit(f"Settings is not showing {PROJECT_NAME!r}")
    await page.locator("table tbody tr").first.wait_for(state="visible")
    # Hold on the result.
    await page.wait_for_timeout(2200)


def main() -> None:
    """Parse recording options and record the macro."""
    parser = build_parser(__doc__, "Hover the Project tab without opening it")
    args: argparse.Namespace = parse_args(parser)
    env = load_env()
    start_url = f"{ui_base(env)}/settings?project={PROJECT_ID}"
    stem = "open-project-settings-preview" if args.preview else "open-project-settings"

    async def open_page(page: Any) -> Cursor:
        """Open the start screen for this macro."""
        return await open_settings_page(page, start_url)

    async def perform(page: Any, cursor: Cursor) -> None:
        """Run the recorded steps for this macro."""
        await open_project_tab(page, cursor, preview=args.preview, move_ms=args.move_ms)

    run(
        record(
            args,
            stem=stem,
            start_url=start_url,
            open_page=open_page,
            perform=perform,
            env=env,
            init_script=f"localStorage.setItem({PROJECT_STORAGE_KEY!r}, {PROJECT_ID!r});",
        )
    )


if __name__ == "__main__":
    main()

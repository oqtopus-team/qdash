#!/usr/bin/env python3
"""Record changing a project member's role in Settings with a smoothly moving cursor.

Run from the repository root:

    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=change-project-role
    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=change-project-role PREVIEW=1
    task docs-record SCRIPT=projects-and-data-sharing GIF=change-project-role ARGS=--move-ms=1600

Install Chromium with ``task docs-record-install``.
Authentication uses QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD from the root
.env or environment; the API setup always needs them, even with --storage-state.
The admin must own "admin's project", which every recording starts in.
john-smith must not exist yet. Before recording, the API setup creates the account and
makes it an active Editor of admin's project. The account is deleted afterwards, which also
removes its membership.
The video starts on Settings > Project and changes john-smith from Editor to Viewer;
the role select saves on change, so --preview only hovers it.
Recordings are saved under .tmp/docs-gifs/user-guide/projects-and-data-sharing/. GIF
conversion needs ffmpeg.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from common import (
    ApiClient,
    build_parser,
    glide,
    hover_option,
    load_env,
    member_row,
    park_cursor,
    parse_args,
    project_id,
    record,
    run,
    scratch_user,
    ui_base,
    use_in_page_pickers,
)

if TYPE_CHECKING:
    import argparse

    from common import Cursor

PROJECT_ID = project_id()
PROJECT_NAME = "admin's project"
PROJECT_STORAGE_KEY = "qdash_current_project_id"
USERNAME = "john-smith"
ACCOUNT = {"display_name": "John", "organization": "Example", "create_default_project": False}
MEMBERS_PATH = f"/projects/{PROJECT_ID}/members"


def settings_tab(page: Any, name: str, *, active: bool = False) -> Any:
    """Return the Settings tab with the given label, optionally only when active."""
    selector = ".tabs a.tab.tab-active" if active else ".tabs a.tab"
    return page.locator(selector).filter(has_text=name)


async def open_project_tab(page: Any, start_url: str) -> Cursor:
    """Load Settings > Project in admin's project before recording starts."""
    # Open Settings > Project and confirm the login succeeded.
    await page.goto(start_url, wait_until="networkidle")
    if "/login" in page.url:
        raise SystemExit("Login failed; check QDASH_ADMIN_PASSWORD in .env")
    # Wait for the Project tab to show admin's project.
    await settings_tab(page, "Project", active=True).wait_for(state="visible")
    await page.get_by_text("Owner controls", exact=True).wait_for(state="visible")
    if await page.get_by_text(PROJECT_NAME, exact=True).count() == 0:
        raise SystemExit(f"Settings is not showing {PROJECT_NAME!r}")
    # Wait until the current project settles on admin's project.
    for _ in range(120):
        stored = await page.evaluate(f"localStorage.getItem({PROJECT_STORAGE_KEY!r})")
        if stored == PROJECT_ID and f"project={PROJECT_ID}" in page.url:
            break
        await page.wait_for_timeout(250)
    else:
        raise SystemExit(f"Settings did not settle on {PROJECT_NAME!r} within 30 s")
    await use_in_page_pickers(page)
    # Park the cursor at its start position.
    await page.wait_for_timeout(800)
    return await park_cursor(page)


async def change_role(page: Any, cursor: Cursor, *, preview: bool, move_ms: int) -> None:
    """Change john-smith's role from Editor to Viewer on Settings > Project."""
    # Find john-smith's role select and check that it shows Editor.
    select = member_row(page, USERNAME).locator("select")
    await select.wait_for(state="visible")
    if await select.input_value() != "editor":
        raise SystemExit(f"{USERNAME!r} is not an Editor on screen; the setup did not apply")
    # Move to the role select and hover it; --preview stops here.
    await page.wait_for_timeout(1200)
    cursor = await glide(page, select, cursor, move_ms)
    await select.hover()
    if preview:
        await page.wait_for_timeout(1800)
        return
    # Open the role select and move to Viewer.
    option, _ = await hover_option(page, select, "viewer", cursor, move_ms)
    # Click Viewer and wait for the role change to save.
    async with page.expect_response(
        lambda r: r.request.method == "PATCH" and r.url.endswith(f"{MEMBERS_PATH}/{USERNAME}")
    ) as response_info:
        await option.click()
    response = await response_info.value
    if not response.ok:
        raise SystemExit(f"Role change failed with {response.status}: {await response.text()}")
    await page.wait_for_function(
        "el => el.value === 'viewer' && !el.disabled", arg=await select.element_handle()
    )
    # Hold on the result.
    await page.wait_for_timeout(2200)


def main() -> None:
    """Parse recording options, add john-smith, and record the macro."""
    parser = build_parser(__doc__, "Hover the role select without changing the role")
    args: argparse.Namespace = parse_args(parser)
    env = load_env()
    start_url = f"{ui_base(env)}/settings?tab=project&project={PROJECT_ID}"
    stem = "change-project-role-preview" if args.preview else "change-project-role"

    async def open_page(page: Any) -> Cursor:
        """Open the start screen for this macro."""
        return await open_project_tab(page, start_url)

    async def perform(page: Any, cursor: Cursor) -> None:
        """Run the recorded steps for this macro."""
        await change_role(page, cursor, preview=args.preview, move_ms=args.move_ms)

    with scratch_user(env, USERNAME, register=ACCOUNT):
        ApiClient.admin(env).request("POST", MEMBERS_PATH, {"username": USERNAME, "role": "editor"})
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

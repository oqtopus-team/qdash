#!/usr/bin/env python3
"""Record the Admin project list with a newly created project and its owner.

Run from the repository root:

    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=create-project
    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=create-project PREVIEW=1
    task docs-record SCRIPT=projects-and-data-sharing GIF=create-project ARGS=--move-ms=1600

Install Chromium with ``task docs-record-install``.
Authentication uses QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD from the root
.env or environment; an existing session can be supplied with --storage-state, but the
API setup still logs in with the .env credentials.

The Admin UI has no form for a named project. Its only creation control is the
"Create Default" button on a user without a default project, which creates
"<username>'s project" and sets it as that user's default project. A named project is
created with ``POST /projects``, which makes the calling system admin its owner.

The normal run therefore prepares the data before recording: it deletes every project
named "Fridge C Characterization" owned by the admin, then creates it again via the API
with a short description, so repeated runs end in the same state. The video starts on
Admin > Users, opens the Projects tab, points at the new row, and opens its Members
dialog to show admin as the owner. --preview changes no data and stops on the Projects
tab before opening the Members dialog. No other project, user, or membership changes.
Recordings are saved under .tmp/docs-gifs/user-guide/projects-and-data-sharing/. GIF
conversion needs ffmpeg.
"""

from __future__ import annotations

from typing import Any

from common import (
    ApiClient,
    Cursor,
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

ACTIVE_PROJECT_ID = project_id()
PROJECT_NAME = "Fridge C Characterization"
PROJECT_DESCRIPTION = "Third-fridge chip characterization"
STORAGE_KEY = "qdash_current_project_id"


def reset_project(env: dict[str, str]) -> str:
    """Delete any existing demo project and create it again; return the new project ID."""
    client = ApiClient.admin(env)
    admin = env["QDASH_ADMIN_USERNAME"]
    projects = client.request("GET", "/admin/projects")["projects"]
    # Delete any existing demo project, refusing if another user owns it.
    for project in projects:
        if project["name"] != PROJECT_NAME:
            continue
        if project["owner_username"] != admin:
            raise SystemExit(
                f"{PROJECT_NAME!r} ({project['project_id']}) is owned by "
                f"{project['owner_username']!r}; delete it manually before recording."
            )
        client.request("DELETE", f"/projects/{project['project_id']}")
    # Create the demo project again; the admin becomes its owner.
    created = client.request(
        "POST", "/projects", {"name": PROJECT_NAME, "description": PROJECT_DESCRIPTION}
    )
    return created["project_id"]


def projects_tab(page: Any) -> Any:
    """Return the Projects tab in the Admin tab bar."""
    return page.get_by_role("tab", name="Projects", exact=False)


def project_row(page: Any) -> Any:
    """Return the desktop table row of the demo project."""
    return page.locator("tbody tr").filter(has=page.get_by_text(PROJECT_NAME, exact=True))


async def open_admin_page(page: Any, url: str) -> Cursor:
    """Load Admin on the Users tab until the permission check settles."""
    # Open Admin and wait for the Users tab to pass the permission check.
    await page.goto(url, wait_until="networkidle")
    await page.get_by_role("button", name="Create User", exact=True).wait_for(state="visible")
    await page.get_by_text("Access denied", exact=False).wait_for(state="hidden")
    await projects_tab(page).wait_for(state="visible")
    # Park the cursor at its start position.
    return await park_cursor(page)


async def show_project(page: Any, cursor: Cursor, *, preview: bool, move_ms: int) -> None:
    """Open the Projects tab, point at the demo project, and show its owner in Members."""
    # Move to the Projects tab and open it.
    tab = projects_tab(page)
    await page.wait_for_timeout(1200)
    cursor = await glide(page, tab, cursor, move_ms)
    await tab.click()
    # Wait for the project list to render.
    await page.get_by_role("heading", name="Project management", exact=True).wait_for(
        state="visible"
    )
    await page.wait_for_timeout(600)
    row = project_row(page)
    # Stop early in --preview when the demo project row is missing.
    if preview and not await row.count():
        await page.wait_for_timeout(1800)
        return
    # Point at the project name, its owner, and the Members button.
    cursor = await glide(page, row.get_by_text(PROJECT_NAME, exact=True), cursor, move_ms)
    await page.wait_for_timeout(500)
    owner = row.locator("td.font-mono")
    cursor = await glide(page, owner, cursor, move_ms)
    await page.wait_for_timeout(500)
    members = row.get_by_role("button", name="Members", exact=True)
    cursor = await glide(page, members, cursor, move_ms)
    # Stop here in --preview before opening Members.
    if preview:
        await page.wait_for_timeout(1800)
        return
    # Open the Members dialog and wait for the owner row.
    await members.click()
    dialog = page.get_by_role("dialog")
    await dialog.get_by_text(f"Members of {PROJECT_NAME}", exact=True).wait_for(state="visible")
    owner_badge = dialog.locator("tbody tr").filter(has_text="owner").first
    await owner_badge.wait_for(state="visible")
    await page.wait_for_timeout(400)
    # Point at the owner row and hold on the result.
    await glide(page, owner_badge, cursor, move_ms)
    await page.wait_for_timeout(2200)


def main() -> None:
    """Parse recording options, prepare the demo project, and run the macro."""
    parser = build_parser(__doc__, "Change no data and stop before opening Members")
    args = parse_args(parser)
    env = load_env()
    if not args.preview:
        reset_project(env)
    url = f"{ui_base(env)}/admin?project={ACTIVE_PROJECT_ID}"

    async def open_page(page: Any) -> Cursor:
        """Open the Admin page before recording starts."""
        return await open_admin_page(page, url)

    async def perform(page: Any, cursor: Cursor) -> None:
        """Run the on-screen steps."""
        await show_project(page, cursor, preview=args.preview, move_ms=args.move_ms)

    stem = "create-project-preview" if args.preview else "create-project"
    run(
        record(
            args,
            stem=stem,
            start_url=url,
            open_page=open_page,
            perform=perform,
            env=env,
            init_script=f"localStorage.setItem({STORAGE_KEY!r}, {ACTIVE_PROJECT_ID!r});",
        )
    )


if __name__ == "__main__":
    main()

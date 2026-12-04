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
Before recording, the API setup makes john-smith an active Editor of admin's project
(inviting or re-inviting the user, or resetting the role, as needed), so the macro can
be rerun.
The setup also removes leftover rows of the demo user jane-doe (from
GIF=manage-project-members) from the members table: removal only marks a
membership revoked, so it deletes jane-doe's account when she has any membership record
in admin's project. GIF=manage-project-members recreates her on its next run.
The user john-smith must already exist; record GIF=create-user first.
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
    park_cursor,
    parse_args,
    project_id,
    record,
    run,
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
HIDDEN_USERNAME = "jane-doe"
MEMBERS_PATH = f"/projects/{PROJECT_ID}/members"


def prepare_membership(api: ApiClient) -> None:
    """Make john-smith an Editor of admin's project, inviting or updating as needed."""
    # Check that john-smith exists before touching the membership.
    users = api.request("GET", "/admin/users?limit=1000")["users"]
    if not any(user["username"] == USERNAME for user in users):
        raise SystemExit(
            f"User {USERNAME!r} does not exist. "
            "Run `task docs-record SCRIPT=authentication-and-users GIF=create-user` first."
        )
    # Look up john-smith's active membership, then invite or reset the role to Editor.
    members = api.request("GET", MEMBERS_PATH)["members"]
    current = next(
        (m for m in members if m["username"] == USERNAME and m["status"] == "active"), None
    )
    if current is None:
        api.request("POST", MEMBERS_PATH, {"username": USERNAME, "role": "editor"})
    elif current["role"] == "owner":
        raise SystemExit(f"{USERNAME!r} owns {PROJECT_NAME!r}; refusing to change ownership")
    elif current["role"] != "editor":
        api.request("PATCH", f"{MEMBERS_PATH}/{USERNAME}", {"role": "editor"})


def hide_demo_member(api: ApiClient) -> None:
    """Delete jane-doe when she has any membership record in admin's project.

    Revoked rows stay in the Settings list, so deleting the account is the only way to
    keep her out of the recording. Deleting a user also deletes the projects they own,
    so that case is refused.
    """
    # Check whether jane-doe has a membership record in admin's project.
    members = api.request("GET", MEMBERS_PATH)["members"]
    if not any(m["username"] == HIDDEN_USERNAME for m in members):
        return
    # Delete her account unless she owns a project.
    projects = api.request("GET", "/admin/projects?limit=1000")["projects"]
    owned = [p["name"] for p in projects if p.get("owner_username") == HIDDEN_USERNAME]
    if owned:
        raise SystemExit(f"{HIDDEN_USERNAME!r} owns {owned}; refusing to delete the user")
    api.request("DELETE", f"/admin/users/{HIDDEN_USERNAME}")


def member_row(page: Any, username: str) -> Any:
    """Return the members-table row for the given username."""
    return page.get_by_role("row").filter(has=page.get_by_role("cell", name=username, exact=True))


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
    """Parse recording options, prepare the members table, and record the macro."""
    parser = build_parser(__doc__, "Hover the role select without changing the role")
    args: argparse.Namespace = parse_args(parser)
    env = load_env()
    api = ApiClient.admin(env)
    hide_demo_member(api)
    prepare_membership(api)
    start_url = f"{ui_base(env)}/settings?tab=project&project={PROJECT_ID}"
    stem = "change-project-role-preview" if args.preview else "change-project-role"

    async def open_page(page: Any) -> Cursor:
        """Open the start screen for this macro."""
        return await open_project_tab(page, start_url)

    async def perform(page: Any, cursor: Cursor) -> None:
        """Run the recorded steps for this macro."""
        await change_role(page, cursor, preview=args.preview, move_ms=args.move_ms)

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

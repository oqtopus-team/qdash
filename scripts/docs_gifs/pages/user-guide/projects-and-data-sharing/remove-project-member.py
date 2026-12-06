#!/usr/bin/env python3
"""Record removing john-smith from a project in Settings with a smoothly moving cursor.

Run from the repository root:

    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=remove-project-member
    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=remove-project-member PREVIEW=1
    task docs-record SCRIPT=projects-and-data-sharing GIF=remove-project-member ARGS=--move-ms=1600

Install Chromium with ``task docs-record-install``.
Authentication uses QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD from the root
.env or environment; the API setup always needs them, even with --storage-state.
The admin must own "admin's project", which every recording starts in.
Before recording, the API setup makes john-smith an active Viewer of admin's project
(inviting or re-inviting the user, or resetting the role, as needed), so the macro can
be rerun.
The setup also removes the demo user jane-doe (from GIF=manage-project-members)
from the members table by deleting her account when she is still an active member of
admin's project. GIF=manage-project-members recreates her on its next run.
The user john-smith must already exist; record GIF=create-user first.
The video starts on Settings > Project with admin and john-smith listed, clicks Remove
on john-smith's row, and ends once the row disappears (the member list only shows
active members). --preview only hovers Remove.
Recordings are saved under .tmp/docs-gifs/user-guide/projects-and-data-sharing/. GIF
conversion needs ffmpeg.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from common import (
    ApiClient,
    build_parser,
    glide,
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
ROLE = "viewer"
HIDDEN_USERNAME = "jane-doe"
MEMBERS_PATH = f"/projects/{PROJECT_ID}/members"


def prepare_membership(api: ApiClient) -> None:
    """Make john-smith an active Viewer of admin's project, inviting or updating as needed."""
    # Check that john-smith exists before touching the membership.
    users = api.request("GET", "/admin/users?limit=1000")["users"]
    if not any(user["username"] == USERNAME for user in users):
        raise SystemExit(
            f"User {USERNAME!r} does not exist. "
            "Run `task docs-record SCRIPT=authentication-and-users GIF=create-user` first."
        )
    # Look up john-smith's active membership, then invite or reset the role to Viewer.
    members = api.request("GET", MEMBERS_PATH)["members"]
    current = next(
        (m for m in members if m["username"] == USERNAME and m["status"] == "active"), None
    )
    if current is None:
        api.request("POST", MEMBERS_PATH, {"username": USERNAME, "role": ROLE})
    elif current["role"] == "owner":
        raise SystemExit(f"{USERNAME!r} owns {PROJECT_NAME!r}; refusing to remove the owner")
    elif current["role"] != ROLE:
        api.request("PATCH", f"{MEMBERS_PATH}/{USERNAME}", {"role": ROLE})


def hide_demo_member(api: ApiClient) -> None:
    """Delete jane-doe when she is an active member of admin's project.

    The Settings table lists active members only, so a revoked membership never shows;
    deleting the account keeps an active one out of the recording. Deleting a user also
    deletes the projects they own, so that case is refused.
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


def members_path_matches(response: Any, method: str, suffix: str) -> bool:
    """Report whether a response belongs to the given member API call."""
    return response.request.method == method and response.url.split("?")[0].endswith(suffix)


async def open_project_tab(page: Any, start_url: str) -> Cursor:
    """Load Settings > Project in admin's project with john-smith listed as active."""
    # Open Settings > Project and confirm the login succeeded.
    await page.goto(start_url, wait_until="networkidle")
    if "/login" in page.url:
        raise SystemExit("Login failed; check QDASH_ADMIN_PASSWORD in .env")
    # Wait for the Project tab and the member list to render.
    project_tab = page.locator(".tabs a.tab.tab-active").filter(has_text="Project")
    await project_tab.wait_for(state="visible")
    await page.get_by_text("Owner controls", exact=True).wait_for(state="visible")
    await member_row(page, "admin").wait_for(state="visible")
    # Wait until the current project settles on admin's project.
    for _ in range(120):
        stored = await page.evaluate(f"localStorage.getItem({PROJECT_STORAGE_KEY!r})")
        if stored == PROJECT_ID and f"project={PROJECT_ID}" in page.url:
            break
        await page.wait_for_timeout(250)
    else:
        raise SystemExit(f"Settings did not settle on {PROJECT_NAME!r} within 30 s")
    # Check that john-smith is listed as an active Viewer.
    select = member_row(page, USERNAME).locator("select")
    await select.wait_for(state="visible")
    if await select.input_value() != ROLE:
        raise SystemExit(f"{USERNAME!r} is not a Viewer on screen; the setup did not apply")
    await use_in_page_pickers(page)
    # Park the cursor at its start position.
    await page.wait_for_timeout(800)
    # Start halfway between the default park position and the bottom edge.
    return await park_cursor(page, bottom_offset=100)


async def remove_member(page: Any, cursor: Cursor, *, preview: bool, move_ms: int) -> None:
    """Click Remove on john-smith's row and wait for the row to disappear."""
    row = member_row(page, USERNAME)
    remove = row.get_by_role("button", name="Remove", exact=True)
    # Move to Remove on john-smith's row; --preview stops here.
    await page.wait_for_timeout(1200)
    await glide(page, remove, cursor, move_ms)
    await remove.hover()
    if preview:
        await page.wait_for_timeout(1800)
        return
    # Click Remove and wait for the removal to save.
    async with page.expect_response(
        lambda r: members_path_matches(r, "DELETE", f"{MEMBERS_PATH}/{USERNAME}")
    ) as removed:
        await remove.click()
    response = await removed.value
    if not response.ok:
        raise SystemExit(
            f"Removing the member failed with {response.status}: {await response.text()}"
        )
    # The member list only shows active members, so wait for the row to disappear.
    await row.wait_for(state="detached")
    await page.wait_for_timeout(2200)


def main() -> None:
    """Parse recording options, prepare the members table, and record the macro."""
    parser = build_parser(__doc__, "Hover Remove without removing the member")
    args: argparse.Namespace = parse_args(parser)
    env = load_env()
    api = ApiClient.admin(env)
    hide_demo_member(api)
    prepare_membership(api)
    start_url = f"{ui_base(env)}/settings?tab=project&project={PROJECT_ID}"
    stem = "remove-project-member-preview" if args.preview else "remove-project-member"

    async def open_page(page: Any) -> Cursor:
        """Open the start screen for this macro."""
        return await open_project_tab(page, start_url)

    async def perform(page: Any, cursor: Cursor) -> None:
        """Run the recorded steps for this macro."""
        await remove_member(page, cursor, preview=args.preview, move_ms=args.move_ms)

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

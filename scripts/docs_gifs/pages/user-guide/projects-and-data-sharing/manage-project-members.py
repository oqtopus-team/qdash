#!/usr/bin/env python3
"""Record adding a project member and changing their role in Settings.

Run from the repository root:

    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=manage-project-members
    task docs-record SCRIPT=projects-and-data-sharing GIF=manage-project-members PREVIEW=1
    task docs-record SCRIPT=projects-and-data-sharing GIF=manage-project-members ARGS=--move-ms=1600

Install Chromium with ``task docs-record-install``.
Authentication uses QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD from the root
.env or environment; the API setup always needs them, even with --storage-state.
The admin must own "admin's project", which every recording starts in.
Before recording, the API setup creates the demo user jane-doe when missing (with a
server-generated password that is never printed and no default project). When jane-doe
is still an active member of admin's project, the setup deletes and recreates her
account; the macro can then be rerun.
The video starts on Settings > Project, adds jane-doe as a Viewer (the invite role
defaults to Viewer, so the cursor skips it), changes the new member to Editor, then
removes jane-doe and ends once her row disappears (the member list only shows active
members). --preview types the username and stops on Add Member without submitting.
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
USERNAME = "jane-doe"
DISPLAY_NAME = "Jane Doe"
MEMBERS_PATH = f"/projects/{PROJECT_ID}/members"


def prepare_demo_user(api: ApiClient) -> None:
    """Ensure jane-doe exists and is not an active member of admin's project.

    The members API and the Settings table list active members only, so an earlier
    removal (which marks the membership revoked) never shows. An active membership is
    cleared by deleting and recreating jane-doe. Deleting a user also deletes the
    projects they own, so that case is refused.
    """
    # Check whether jane-doe exists and has a membership record.
    users = api.request("GET", "/admin/users?limit=1000")["users"]
    exists = any(user["username"] == USERNAME for user in users)
    members = api.request("GET", MEMBERS_PATH)["members"]
    # Delete the account if she has a leftover membership, unless she owns a project.
    if exists and any(m["username"] == USERNAME for m in members):
        projects = api.request("GET", "/admin/projects?limit=1000")["projects"]
        owned = [p["name"] for p in projects if p.get("owner_username") == USERNAME]
        if owned:
            raise SystemExit(f"{USERNAME!r} owns {owned}; refusing to delete the user")
        api.request("DELETE", f"/admin/users/{USERNAME}")
        exists = False
    # Register jane-doe when she does not exist.
    if not exists:
        api.request(
            "POST",
            "/auth/register",
            {"username": USERNAME, "display_name": DISPLAY_NAME, "create_default_project": False},
        )


def member_row(page: Any, username: str) -> Any:
    """Return the members-table row for the given username."""
    return page.get_by_role("row").filter(has=page.get_by_role("cell", name=username, exact=True))


def members_path_matches(response: Any, method: str, suffix: str) -> bool:
    """Report whether a response belongs to the given member API call."""
    return response.request.method == method and response.url.split("?")[0].endswith(suffix)


async def check_response(response_info: Any, action: str) -> None:
    """Raise SystemExit when the awaited member API call failed."""
    response = await response_info.value
    if not response.ok:
        raise SystemExit(f"{action} failed with {response.status}: {await response.text()}")


async def open_project_tab(page: Any, start_url: str) -> Cursor:
    """Load Settings > Project in admin's project with the member list rendered."""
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
    # Check that jane-doe is not listed yet.
    if await member_row(page, USERNAME).count():
        raise SystemExit(f"{USERNAME!r} is already listed; the setup did not apply")
    await use_in_page_pickers(page)
    # Park the cursor at its start position.
    await page.wait_for_timeout(800)
    return await park_cursor(page)


async def manage_members(
    page: Any,
    cursor: Cursor,
    *,
    preview: bool,
    move_ms: int,
    type_delay: int,
) -> None:
    """Add jane-doe as a Viewer, change her to Editor, and remove her."""
    username = page.get_by_placeholder("Username", exact=True)
    invite_role = page.locator("select").filter(has=page.locator("option[value='viewer']")).first
    add = page.get_by_role("button", name="Add Member", exact=True)
    # Move to the Username field and type jane-doe.
    await page.wait_for_timeout(1200)
    cursor = await glide(page, username, cursor, move_ms)
    await username.click()
    await page.keyboard.type(USERNAME, delay=type_delay)
    await page.wait_for_timeout(500)
    # The invite role defaults to Viewer, so the cursor goes straight to Add Member.
    if await invite_role.input_value() != "viewer":
        raise SystemExit("The invite role is not Viewer on screen")
    # Move to Add Member; --preview stops here.
    cursor = await glide(page, add, cursor, move_ms)
    if preview:
        await page.wait_for_timeout(1800)
        return
    # Click Add Member and wait for the invitation to save.
    async with page.expect_response(
        lambda r: members_path_matches(r, "POST", MEMBERS_PATH)
    ) as invited:
        await add.click()
    await check_response(invited, "Adding the member")

    # Wait for jane-doe's row to show Viewer.
    row = member_row(page, USERNAME)
    select = row.locator("select")
    await select.wait_for(state="visible")
    await page.wait_for_function(
        "el => el.value === 'viewer' && !el.disabled", arg=await select.element_handle()
    )
    await page.wait_for_timeout(1200)
    # Move to her role select, open it, and move to Editor.
    cursor = await glide(page, select, cursor, move_ms)
    option, cursor = await hover_option(page, select, "editor", cursor, move_ms)
    # Click Editor and wait for the role change to save.
    async with page.expect_response(
        lambda r: members_path_matches(r, "PATCH", f"{MEMBERS_PATH}/{USERNAME}")
    ) as updated:
        await option.click()
    await check_response(updated, "Changing the role")
    await page.wait_for_function(
        "el => el.value === 'editor' && !el.disabled", arg=await select.element_handle()
    )
    await page.wait_for_timeout(1200)

    # Remove jane-doe; the member list only shows active members, so her row leaves it.
    remove = row.get_by_role("button", name="Remove", exact=True)
    await glide(page, remove, cursor, move_ms)
    async with page.expect_response(
        lambda r: members_path_matches(r, "DELETE", f"{MEMBERS_PATH}/{USERNAME}")
    ) as removed:
        await remove.click()
    await check_response(removed, "Removing the member")
    await row.wait_for(state="detached")
    await page.wait_for_timeout(1800)


def main() -> None:
    """Parse recording options, prepare jane-doe, and record the macro."""
    parser = build_parser(__doc__, "Type the username and stop before adding the member")
    args: argparse.Namespace = parse_args(parser)
    env = load_env()
    prepare_demo_user(ApiClient.admin(env))
    start_url = f"{ui_base(env)}/settings?tab=project&project={PROJECT_ID}"
    stem = "manage-project-members-preview" if args.preview else "manage-project-members"

    async def open_page(page: Any) -> Cursor:
        """Open the start screen for this macro."""
        return await open_project_tab(page, start_url)

    async def perform(page: Any, cursor: Cursor) -> None:
        """Run the recorded steps for this macro."""
        await manage_members(
            page,
            cursor,
            preview=args.preview,
            move_ms=args.move_ms,
            type_delay=args.type_delay,
        )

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

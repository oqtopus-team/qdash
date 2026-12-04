#!/usr/bin/env python3
"""Record adding john-smith to a project from Settings with a smoothly moving cursor.

Run from the repository root:

    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=add-project-member
    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=add-project-member PREVIEW=1
    task docs-record SCRIPT=projects-and-data-sharing GIF=add-project-member ARGS=--move-ms=1600

Install Chromium with ``task docs-record-install``.
Authentication uses QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD from the root
.env or environment; the API setup always needs them, even with --storage-state.
The admin must own "admin's project", which every recording starts in.
Before recording, the API setup leaves admin as the only row in the members table.
Removal only marks a membership revoked and revoked rows stay in the list, so any user
with a membership record in admin's project (john-smith from change_project_role,
jane-doe from GIF=manage-project-members) is deleted. Deleting a user also deletes the
projects they own, including john-smith's default project. john-smith is then
recreated like GIF=create-user does (display name John, organization Example, a default
project, and a server-generated password that is never printed), so the macro can be
rerun. Users other than these two are never deleted; the setup stops instead.
The video starts on Settings > Project with only admin listed, types john-smith,
adds them as a Viewer (the invite role defaults to Viewer, so the cursor skips it),
and ends on the new row. --preview types the username and stops on Add Member
without submitting.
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
DISPLAY_NAME = "John"
ORGANIZATION = "Example"
# Demo users the setup may delete to clear their membership records.
DEMO_USERNAMES = (USERNAME, "jane-doe")
MEMBERS_PATH = f"/projects/{PROJECT_ID}/members"


def prepare_members(api: ApiClient, admin_username: str) -> None:
    """Leave admin as the only member record and make sure john-smith exists.

    Revoked rows stay in the Settings list, so deleting the account is the only way to
    clear a membership record. Deleting a user also deletes the projects they own, so
    a demo user who owns a project other than their default one is refused.
    """
    # Find the users with a membership record in admin's project.
    members = api.request("GET", MEMBERS_PATH)["members"]
    listed = {m["username"] for m in members} - {admin_username}
    unexpected = sorted(listed - set(DEMO_USERNAMES))
    if unexpected:
        raise SystemExit(f"{PROJECT_NAME!r} also lists {unexpected}; remove them by hand first")
    # Delete each listed demo user unless they own a project besides their default one.
    users = {u["username"]: u for u in api.request("GET", "/admin/users?limit=1000")["users"]}
    projects = api.request("GET", "/admin/projects?limit=1000")["projects"]
    for username in sorted(listed):
        default_project = users.get(username, {}).get("default_project_id")
        owned = [
            p["name"]
            for p in projects
            if p.get("owner_username") == username and p["project_id"] != default_project
        ]
        if owned:
            raise SystemExit(f"{username!r} owns {owned}; refusing to delete the user")
        api.request("DELETE", f"/admin/users/{username}")
        users.pop(username, None)
    # Recreate john-smith the way GIF=create-user does when the account is missing.
    if USERNAME not in users:
        api.request(
            "POST",
            "/auth/register",
            {
                "username": USERNAME,
                "display_name": DISPLAY_NAME,
                "organization": ORGANIZATION,
                "create_default_project": True,
            },
        )


def member_row(page: Any, username: str) -> Any:
    """Return the members-table row for the given username."""
    return page.get_by_role("row").filter(has=page.get_by_role("cell", name=username, exact=True))


def members_path_matches(response: Any, method: str, suffix: str) -> bool:
    """Report whether a response belongs to the given member API call."""
    return response.request.method == method and response.url.split("?")[0].endswith(suffix)


async def open_project_tab(page: Any, start_url: str) -> Cursor:
    """Load Settings > Project in admin's project with only admin listed."""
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
    # Check that admin is the only member listed.
    if await page.locator("table tbody tr").count() != 1:
        raise SystemExit("The members table lists more than admin; the setup did not apply")
    await use_in_page_pickers(page)
    # Park the cursor at its start position.
    await page.wait_for_timeout(800)
    return await park_cursor(page)


async def add_member(
    page: Any,
    cursor: Cursor,
    *,
    preview: bool,
    move_ms: int,
    type_delay: int,
) -> None:
    """Type john-smith and add them as a Viewer."""
    username = page.get_by_placeholder("Username", exact=True)
    invite_role = page.locator("select").filter(has=page.locator("option[value='viewer']")).first
    add = page.get_by_role("button", name="Add Member", exact=True)
    # Move to the Username field and type john-smith.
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
    response = await invited.value
    if not response.ok:
        raise SystemExit(
            f"Adding the member failed with {response.status}: {await response.text()}"
        )
    # Wait for john-smith's row to show Viewer, then hold on the result.
    select = member_row(page, USERNAME).locator("select")
    await select.wait_for(state="visible")
    await page.wait_for_function(
        "el => el.value === 'viewer' && !el.disabled", arg=await select.element_handle()
    )
    await page.wait_for_timeout(2200)


def main() -> None:
    """Parse recording options, reset the members table, and record the macro."""
    parser = build_parser(__doc__, "Type the username and stop before adding the member")
    args: argparse.Namespace = parse_args(parser)
    env = load_env()
    prepare_members(ApiClient.admin(env), env.get("QDASH_ADMIN_USERNAME") or "admin")
    start_url = f"{ui_base(env)}/settings?tab=project&project={PROJECT_ID}"
    stem = "add-project-member-preview" if args.preview else "add-project-member"

    async def open_page(page: Any) -> Cursor:
        """Open the start screen for this macro."""
        return await open_project_tab(page, start_url)

    async def perform(page: Any, cursor: Cursor) -> None:
        """Run the recorded steps for this macro."""
        await add_member(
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

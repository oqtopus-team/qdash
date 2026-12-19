#!/usr/bin/env python3
"""Record switching the active project from the navbar project selector.

Run from the repository root:

    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=switch-project
    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=switch-project PREVIEW=1
    task docs-record SCRIPT=projects-and-data-sharing GIF=switch-project ARGS=--move-ms=1600

Install Chromium with ``task docs-record-install``.
Authentication uses QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD from the root
.env or environment, or an existing session supplied with --storage-state.

Before recording, the script makes sure the admin can access a second project named
"Fridge B Characterization": it reuses that project when the admin already sees it and
otherwise creates it through the API with the admin as Owner. This is the only state the
macro mutates; repeated runs reuse the project. Setup needs .env credentials even with
--storage-state.

The video starts on Task Results with "admin's project" active (forced with ?project=),
where that project's results are listed. It opens the navbar project selector, switches to
"Fridge B Characterization" so the list becomes empty, then switches back. Switching only
changes the browser's active project. --preview opens the selector and stops on the second
project without switching. Recordings are saved under
.tmp/docs-gifs/user-guide/projects-and-data-sharing/.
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
)

if TYPE_CHECKING:
    import argparse

    from common import Cursor

START_PROJECT_ID = project_id()
START_PROJECT_NAME = "admin's project"
SECOND_PROJECT_NAME = "Fridge B Characterization"
SECOND_PROJECT_DESCRIPTION = "Second-fridge chip characterization"


def ensure_second_project(env: dict[str, str]) -> str:
    """Return the ID of the admin's "Fridge B Characterization" project, creating it if absent."""
    # Check that the admin can access the starting project.
    client = ApiClient.admin(env)
    projects = client.request("GET", "/projects")["projects"]
    if not any(p["project_id"] == START_PROJECT_ID for p in projects):
        raise SystemExit(f"The admin cannot access {START_PROJECT_NAME} ({START_PROJECT_ID})")
    # Reuse the second project if it exists, otherwise create it.
    for project in projects:
        if project["name"] == SECOND_PROJECT_NAME:
            return project["project_id"]
    created = client.request(
        "POST",
        "/projects",
        {"name": SECOND_PROJECT_NAME, "description": SECOND_PROJECT_DESCRIPTION},
    )
    print(f"Created project {SECOND_PROJECT_NAME!r} ({created['project_id']})")
    return created["project_id"]


def selector(page: Any) -> Any:
    """Return the project selector button in the navbar."""
    return page.locator("nav button[aria-haspopup='menu']").first


def project_item(page: Any, name: str) -> Any:
    """Return the project selector menu item with the given project name."""
    return page.get_by_role("menuitem").filter(has_text=name)


async def wait_for_results(page: Any, *, empty: bool) -> None:
    """Wait until Task Results shows either the empty state or at least one result row."""
    if empty:
        await page.get_by_text("No task results found", exact=True).wait_for(state="visible")
    else:
        await page.locator("tbody tr a[href^='/task-results/']").first.wait_for(state="visible")


async def open_task_results(page: Any, start_url: str) -> Cursor:
    """Load Task Results in the starting project before recording starts."""
    # Open Task Results and confirm the login succeeded.
    await page.goto(start_url, wait_until="networkidle")
    if "/login" in page.url:
        raise SystemExit("Login failed (redirected to /login); check the admin credentials")
    # Wait for the starting project and its results to show.
    await selector(page).filter(has_text=START_PROJECT_NAME).wait_for(state="visible")
    await wait_for_results(page, empty=False)
    # Park the cursor at its start position.
    await page.wait_for_timeout(800)
    return await park_cursor(page)


async def switch_to(page: Any, cursor: Cursor, name: str, move_ms: int) -> Cursor:
    """Open the project selector and choose the named project."""
    # Open the project selector.
    trigger = selector(page)
    cursor = await glide(page, trigger, cursor, move_ms)
    await trigger.click()
    item = project_item(page, name)
    await item.wait_for(state="visible")
    await page.wait_for_timeout(700)
    # Move to the named project and click it.
    cursor = await glide(page, item, cursor, move_ms)
    await page.wait_for_timeout(400)
    await item.click()
    await selector(page).filter(has_text=name).wait_for(state="visible")
    return cursor


async def switch_project(page: Any, cursor: Cursor, *, preview: bool, move_ms: int) -> None:
    """Switch to the second project, show its empty result list, and switch back."""
    # Pause on the starting results.
    await page.wait_for_timeout(1500)
    if preview:
        # Open the selector and hover the second project; --preview stops here.
        trigger = selector(page)
        cursor = await glide(page, trigger, cursor, move_ms)
        await trigger.click()
        item = project_item(page, SECOND_PROJECT_NAME)
        await item.wait_for(state="visible")
        await page.wait_for_timeout(700)
        await glide(page, item, cursor, move_ms)
        await page.wait_for_timeout(1800)
        return
    # Switch to the second project and show its empty result list.
    cursor = await switch_to(page, cursor, SECOND_PROJECT_NAME, move_ms)
    await wait_for_results(page, empty=True)
    await page.wait_for_timeout(2500)
    # Switch back and show the results again.
    cursor = await switch_to(page, cursor, START_PROJECT_NAME, move_ms)
    await wait_for_results(page, empty=False)
    await page.wait_for_timeout(2500)


async def main_async(args: argparse.Namespace) -> None:
    """Prepare the second project and record the macro."""
    env = load_env()
    ensure_second_project(env)
    start_url = f"{ui_base(env)}/task-results?project={START_PROJECT_ID}"
    stem = "switch-project-preview" if args.preview else "switch-project"

    async def open_page(page: Any) -> Cursor:
        """Open the start screen for ``record``."""
        return await open_task_results(page, start_url)

    async def perform(page: Any, cursor: Cursor) -> None:
        """Run the recorded steps for ``record``."""
        await switch_project(page, cursor, preview=args.preview, move_ms=args.move_ms)

    await record(
        args, stem=stem, start_url=start_url, open_page=open_page, perform=perform, env=env
    )


def main() -> None:
    """Parse recording options and run the switch-project macro."""
    parser = build_parser(__doc__, "Open the selector but stop before switching projects")
    run(main_async(parse_args(parser)))


if __name__ == "__main__":
    main()

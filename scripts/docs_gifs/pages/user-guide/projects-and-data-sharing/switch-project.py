#!/usr/bin/env python3
"""Record switching the active project from the navbar project selector.

Run from the repository root:

    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=switch-project
    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=switch-project PREVIEW=1
    task docs-record SCRIPT=projects-and-data-sharing GIF=switch-project ARGS=--move-ms=1600

Install Chromium with ``task docs-record-install``.
Authentication uses QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD from the root
.env or environment; the API setup always needs them, even with --storage-state.

Before recording, the script creates a second project named "Fridge B Characterization",
and, when admin's project has no task result yet, the demo chip of ``lib/demo_chip.py``.
Whatever it created is deleted afterwards; existing records are used as they are.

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
    build_parser,
    glide,
    load_env,
    park_cursor,
    parse_args,
    project_id,
    record,
    run,
    scratch_project,
    ui_base,
)
from demo_chip import demo_task_results

if TYPE_CHECKING:
    import argparse

    from common import Cursor

START_PROJECT_ID = project_id()
START_PROJECT_NAME = "admin's project"
SECOND_PROJECT_NAME = "Fridge B Characterization"
SECOND_PROJECT_DESCRIPTION = "Second-fridge chip characterization"


def selector(page: Any) -> Any:
    """Return the project selector button in the navbar."""
    return page.locator("nav button[aria-haspopup='menu']").first


def project_item(page: Any, name: str) -> Any:
    """Return the project selector menu item with the given project name."""
    return page.get_by_role("menuitem").filter(has_text=name)


async def wait_for_results(page: Any, *, empty: bool) -> None:
    """Wait until Task Results shows either the empty state or at least one result row."""
    if empty:
        await page.get_by_text("No task results yet", exact=True).wait_for(state="visible")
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


async def main_async(args: argparse.Namespace, env: dict[str, str]) -> None:
    """Record the switch-project macro."""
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
    args = parse_args(parser)
    env = load_env()
    with (
        demo_task_results(env, START_PROJECT_ID),
        scratch_project(env, SECOND_PROJECT_NAME, SECOND_PROJECT_DESCRIPTION),
    ):
        run(main_async(args, env))


if __name__ == "__main__":
    main()

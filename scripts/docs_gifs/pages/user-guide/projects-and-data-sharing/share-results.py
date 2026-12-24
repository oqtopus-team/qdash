#!/usr/bin/env python3
"""Record confirming project membership and copying a task result link to share.

Run from the repository root:

    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=share-results
    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=share-results PREVIEW=1
    task docs-record SCRIPT=projects-and-data-sharing GIF=share-results ARGS=--move-ms=1600

Install Chromium with ``task docs-record-install``.
Authentication uses QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD from the root
.env or environment; the API setup always needs them, even with --storage-state.

The sequence follows the "Share Results" section of
the user-guide page projects-and-data-sharing: the video starts on Settings > Project in
"admin's project" (forced with ?project=), where the member list confirms who can open the
link. It then opens Task Results, opens the newest task result, whose header shows the
execution ID and the user that produced it, and copies the page link with the Commands
palette action "Copy current page link". That action is the UI's own share-link feature;
the copied URL carries ?project= so the recipient opens the same project.

When "admin's project" has no task result yet, the script creates the demo chip of
``lib/demo_chip.py`` before recording and deletes it afterwards; it changes nothing else.
The member list shows whatever members the project has at recording time.
--preview stops on the copy action without selecting it. Recordings are saved under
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
    ui_base,
)
from demo_chip import demo_task_results

if TYPE_CHECKING:
    import argparse

    from common import Cursor

PROJECT_ID = project_id()
PROJECT_NAME = "admin's project"
COPY_ACTION = "Copy current page link"


def members_card(page: Any) -> Any:
    """Return the Project Members card on Settings > Project."""
    return page.locator(".card").filter(
        has=page.get_by_role("heading", name="Project Members", exact=True)
    )


def first_result_link(page: Any) -> Any:
    """Return the task link in the first Task Results row."""
    return page.locator("tbody tr a[href^='/task-results/']").first


async def scroll_to_top(page: Any) -> None:
    """Smoothly scroll the window and every scrolled container back to the top."""
    await page.evaluate(
        """() => {
            for (const el of [document.scrollingElement, ...document.querySelectorAll("*")]) {
                if (el && el.scrollTop > 0) el.scrollTo({ top: 0, behavior: "smooth" });
            }
        }"""
    )
    await page.wait_for_timeout(600)


async def open_project_settings(page: Any, start_url: str, origin: str) -> Cursor:
    """Load Settings > Project with its member list before recording starts."""
    # Allow clipboard access so the copied link can be verified.
    await page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin)
    # Open Settings > Project and confirm the login succeeded.
    await page.goto(start_url, wait_until="networkidle")
    if "/login" in page.url:
        raise SystemExit("Login failed (redirected to /login); check the admin credentials")
    # Wait for the member list to render.
    card = members_card(page)
    await card.locator("p").filter(has_text=PROJECT_NAME).first.wait_for(state="visible")
    await card.locator("tbody .font-mono").first.wait_for(state="visible")
    # Park the cursor at its start position.
    await page.wait_for_timeout(800)
    return await park_cursor(page)


async def share_results(
    page: Any, cursor: Cursor, *, preview: bool, move_ms: int, type_delay: int
) -> None:
    """Show the member list, open a task result, and copy its page link."""
    # Glide over the first few members to show who has access.
    await page.wait_for_timeout(1200)
    rows = members_card(page).locator("tbody tr")
    count = await rows.count()
    for index in range(min(count, 3)):
        cursor = await glide(page, rows.nth(index).locator("td").first, cursor, move_ms)
        await page.wait_for_timeout(300)
    await page.wait_for_timeout(800)
    # Scroll back to the top of Settings.
    await scroll_to_top(page)

    # Move to Task Results and open it.
    nav = page.get_by_role("link", name="Task Results", exact=True)
    cursor = await glide(page, nav, cursor, move_ms)
    await nav.click()
    # Wait for the list, then open the newest task result.
    link = first_result_link(page)
    await link.wait_for(state="visible")
    await page.wait_for_timeout(1000)
    cursor = await glide(page, link, cursor, move_ms)
    await link.click()

    # Show the execution ID and the user who produced the result.
    execution = page.get_by_text("Execution ID", exact=True)
    await execution.wait_for(state="visible")
    await scroll_to_top(page)
    await page.wait_for_timeout(500)
    cursor = await glide(page, execution, cursor, move_ms)
    await page.wait_for_timeout(500)
    cursor = await glide(page, page.get_by_text("User", exact=True).first, cursor, move_ms)
    await page.wait_for_timeout(1000)

    # Open the Commands palette and search for the copy-link action.
    commands = page.get_by_role("button", name="Open navigation search")
    cursor = await glide(page, commands, cursor, move_ms)
    await commands.click()
    dialog = page.get_by_role("dialog")
    search = dialog.get_by_role("combobox")
    await search.wait_for(state="visible")
    await page.wait_for_timeout(400)
    await page.keyboard.type("copy link", delay=type_delay)
    action = dialog.get_by_role("option", name=COPY_ACTION)
    await action.wait_for(state="visible")
    await page.wait_for_timeout(500)
    # Move to the copy-link action; --preview stops here.
    await glide(page, action, cursor, move_ms)
    if preview:
        await page.wait_for_timeout(1800)
        return
    # Select the action and check the copied link.
    await action.click()
    await page.get_by_text("Page link copied", exact=True).wait_for(state="visible")
    copied = await page.evaluate("navigator.clipboard.readText()")
    if "/task-results/" not in copied or f"project={PROJECT_ID}" not in copied:
        raise SystemExit(f"Unexpected copied link: {copied}")
    await page.wait_for_timeout(2200)


async def main_async(args: argparse.Namespace, env: dict[str, str]) -> None:
    """Record the share-results macro."""
    origin = ui_base(env)
    start_url = f"{origin}/settings?tab=project&project={PROJECT_ID}"
    stem = "share-results-preview" if args.preview else "share-results"

    async def open_page(page: Any) -> Cursor:
        """Open the start screen for ``record``."""
        return await open_project_settings(page, start_url, origin)

    async def perform(page: Any, cursor: Cursor) -> None:
        """Run the recorded steps for ``record``."""
        await share_results(
            page, cursor, preview=args.preview, move_ms=args.move_ms, type_delay=args.type_delay
        )

    await record(
        args, stem=stem, start_url=start_url, open_page=open_page, perform=perform, env=env
    )


def main() -> None:
    """Parse recording options and run the share-results macro."""
    parser = build_parser(__doc__, "Stop on the copy-link action without copying")
    args = parse_args(parser)
    env = load_env()
    with demo_task_results(env, PROJECT_ID):
        run(main_async(args, env))


if __name__ == "__main__":
    main()

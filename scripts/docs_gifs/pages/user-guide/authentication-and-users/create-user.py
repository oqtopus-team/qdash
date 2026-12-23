#!/usr/bin/env python3
"""Record the Admin create-user procedure with a visible, smoothly moving cursor.

Run from the repository root:

    task docs-record SCRIPT=user-guide/authentication-and-users GIF=create-user
    task docs-record SCRIPT=user-guide/authentication-and-users GIF=create-user PREVIEW=1
    task docs-record SCRIPT=authentication-and-users GIF=create-user ARGS=--move-ms=1600

Install Chromium with ``task docs-record-install``.
Authentication uses QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD from the root
.env or environment, or an existing session supplied with --storage-state.
Login and the initial page load happen before recording. The normal run creates
john-smith on screen; --preview stops before submitting. The macro refuses to run when
john-smith already exists, and deletes the account it created once recording ends, even
when it fails, so every run leaves the users as it found them.
Recordings are saved under .tmp/docs-gifs/user-guide/authentication-and-users/.
GIF conversion needs ffmpeg.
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
    scratch_user,
    ui_base,
)

if TYPE_CHECKING:
    import argparse

    from common import Cursor

USERNAME = "john-smith"


async def open_admin_page(page: Any, start_url: str) -> Cursor:
    """Load the Admin page until the permission check settles, before recording starts."""
    await page.goto(start_url, wait_until="networkidle")
    await page.get_by_role("button", name="Create User", exact=True).wait_for(state="visible")
    await page.get_by_text("Access denied", exact=False).wait_for(state="hidden")
    return await park_cursor(page)


async def create_user(
    page: Any, cursor: Cursor, *, preview: bool, move_ms: int, type_delay: int
) -> None:
    """Open the Create User dialog, fill it with Tab navigation, and submit it."""
    create = page.get_by_role("button", name="Create User", exact=True)
    await page.wait_for_timeout(1200)
    cursor = await glide(page, create, cursor, move_ms)
    await create.click()

    dialog = page.get_by_role("dialog", name="Create New User")
    username = dialog.get_by_placeholder("Enter username", exact=True)
    await username.wait_for(state="visible")
    await page.wait_for_timeout(500)
    await username.focus()
    await page.keyboard.type(USERNAME, delay=type_delay)
    await page.wait_for_timeout(350)
    await page.keyboard.press("Tab")
    await page.get_by_placeholder("Enter display name (optional)").evaluate(
        "el => { if (el !== document.activeElement) throw new Error('Tab missed Display Name'); }"
    )
    await page.keyboard.type("John", delay=type_delay)
    await page.wait_for_timeout(350)
    await page.keyboard.press("Tab")
    await page.get_by_placeholder("Enter organization or affiliation (optional)").evaluate(
        "el => { if (el !== document.activeElement) throw new Error('Tab missed Organization'); }"
    )
    await page.keyboard.type("Example", delay=type_delay)
    await page.wait_for_timeout(600)

    submit = dialog.get_by_role("button", name="Create User", exact=True)
    await glide(page, submit, cursor, move_ms)
    if preview:
        await page.wait_for_timeout(1800)
        return
    await submit.click()
    await dialog.get_by_text("was created.", exact=False).wait_for(state="visible")
    await page.wait_for_timeout(2200)


def main() -> None:
    """Parse recording options and record the macro."""
    parser = build_parser(__doc__, "Stop before creating the user")
    args: argparse.Namespace = parse_args(parser)
    env = load_env()
    start_url = f"{ui_base(env)}/admin?project={project_id()}"
    stem = "create-user-preview" if args.preview else "create-user"

    async def open_page(page: Any) -> Cursor:
        """Open the start screen for this macro."""
        return await open_admin_page(page, start_url)

    async def perform(page: Any, cursor: Cursor) -> None:
        """Run the recorded steps for this macro."""
        await create_user(
            page, cursor, preview=args.preview, move_ms=args.move_ms, type_delay=args.type_delay
        )

    with scratch_user(env, USERNAME):
        run(
            record(
                args, stem=stem, start_url=start_url, open_page=open_page, perform=perform, env=env
            )
        )


if __name__ == "__main__":
    main()

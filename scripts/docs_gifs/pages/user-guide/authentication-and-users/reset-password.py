#!/usr/bin/env python3
"""Record the Admin reset-password procedure with a visible, smoothly moving cursor.

Run from the repository root:

    task docs-record SCRIPT=user-guide/authentication-and-users GIF=reset-password
    task docs-record SCRIPT=user-guide/authentication-and-users GIF=reset-password PREVIEW=1
    task docs-record SCRIPT=authentication-and-users GIF=reset-password ARGS=--move-ms=1600

Install Chromium with ``task docs-record-install``.
Authentication uses QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD from the root
.env or environment, or an existing session supplied with --storage-state.
Login and the initial page load happen before recording. The macro refuses to run when
john-smith already exists; it creates john-smith through the API before recording (like
GIF=create-user does on screen) and deletes the account once recording ends, even when
it fails, so every run leaves the users as it found them. The cursor goes straight to the Edit
button on john-smith's row in the unfiltered users list (no search). The normal run
resets john-smith's password and shows the temporary password; --preview stops
before resetting it.
Recordings are saved under .tmp/docs-gifs/user-guide/authentication-and-users/.
GIF conversion needs ffmpeg.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from common import (
    build_parser,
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
# The account GIF=create-user makes on screen; its password is generated and never printed.
DEMO_PROFILE = {
    "display_name": "John",
    "organization": "Example",
    "create_default_project": True,
}


async def in_viewport(page: Any, locator: Any, margin: float = 24) -> bool:
    """Report whether the element's box lies fully inside the viewport with a margin."""
    box = await locator.bounding_box()
    viewport = page.viewport_size
    if box is None or viewport is None:
        return False
    return (
        box["y"] >= margin
        and box["x"] >= margin
        and box["y"] + box["height"] <= viewport["height"] - margin
        and box["x"] + box["width"] <= viewport["width"] - margin
    )


async def wait_scroll_settled(page: Any, locator: Any, timeout_ms: int = 3000) -> None:
    """Wait until a smooth scroll ends, detected as the element box staying still."""
    previous = None
    stable = 0
    for _ in range(max(1, timeout_ms // 50)):
        await page.wait_for_timeout(50)
        box = await locator.bounding_box()
        current = None if box is None else (round(box["x"]), round(box["y"]))
        stable = stable + 1 if current == previous else 0
        if stable >= 3:
            return
        previous = current


async def glide(page: Any, locator: Any, start: Cursor, duration_ms: int) -> Cursor:
    """Move to an element center with timed smoothstep interpolation.

    A target outside the viewport is first scrolled to the center with smooth
    scrolling, so the video shows the page glide instead of jumping.
    """
    await locator.wait_for(state="visible")
    if not await in_viewport(page, locator):
        await locator.evaluate("el => el.scrollIntoView({behavior: 'smooth', block: 'center'})")
        await wait_scroll_settled(page, locator)
    box = await locator.bounding_box()
    if box is None:
        raise RuntimeError("Cursor target has no visible bounding box")
    end = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    frames = max(1, round(duration_ms / (1000 / 60)))
    for frame in range(1, frames + 1):
        progress = frame / frames
        eased = progress * progress * (3 - 2 * progress)
        await page.mouse.move(
            start[0] + (end[0] - start[0]) * eased,
            start[1] + (end[1] - start[1]) * eased,
        )
        await page.wait_for_timeout(duration_ms / frames)
    await page.wait_for_timeout(250)
    return end


async def visible_edit_button(page: Any, username: str, timeout_ms: int = 5000) -> Any:
    """Return the single visible Edit button scoped to the user's table row or mobile card."""
    # Match the username text, not the cell's accessible name: the avatar's alt text repeats
    # the username, so the cell is named "john-smith john-smith".
    row = page.get_by_role("row").filter(has=page.get_by_text(username, exact=True))
    card = (
        page.locator("div.card-body")
        .filter(has=page.get_by_role("heading", name=username, exact=True))
        .filter(has_not=page.locator("div.card-body"))
    )
    candidates = row.or_(card).get_by_role("button", name="Edit", exact=True)
    visible: list[Any] = []
    for _ in range(max(1, timeout_ms // 100)):
        visible = [
            candidates.nth(index)
            for index in range(await candidates.count())
            if await candidates.nth(index).is_visible()
        ]
        if visible:
            break
        await page.wait_for_timeout(100)
    if not visible:
        raise SystemExit(f"No visible Edit button for {username!r} on the Admin page")
    if len(visible) != 1:
        raise RuntimeError(
            f"Expected one visible Edit button for {username!r}, found {len(visible)}"
        )
    return visible[0]


async def open_admin_page(page: Any, start_url: str) -> Cursor:
    """Load the Admin page until the users list and permission check settle, before recording."""
    # Open the Admin page and wait for the login check and Create User button.
    await page.goto(start_url, wait_until="networkidle")
    create = page.get_by_role("button", name="Create User", exact=True)
    login = re.compile(r"/login(?:[/?#]|$)")
    for _ in range(300):
        if login.search(page.url):
            raise SystemExit(
                "Login failed; if the admin password was changed (GIF=change-password), "
                "update QDASH_ADMIN_PASSWORD in .env"
            )
        if await create.is_visible():
            break
        await page.wait_for_timeout(100)
    await create.wait_for(state="visible")
    await page.get_by_text("Access denied", exact=False).wait_for(state="hidden")
    # Fail before the screencast starts so a missing user never overwrites a good video.
    await visible_edit_button(page, USERNAME)
    # Park the cursor at its start position.
    return await park_cursor(page)


async def reset_password(page: Any, cursor: Cursor, *, preview: bool, move_ms: int) -> None:
    """Open john-smith's edit dialog from the unfiltered list and reset the password.

    With ``preview`` set, the cursor stops on Generate and Reset without clicking it,
    so no temporary password is generated.
    """
    # Move to john-smith's Edit button and open it.
    await page.wait_for_timeout(1200)
    edit = await visible_edit_button(page, USERNAME)
    cursor = await glide(page, edit, cursor, move_ms)
    await edit.click()

    # Wait for the Edit User dialog to open.
    dialog = page.get_by_role("dialog", name=f"Edit User: {USERNAME}", exact=True)
    await dialog.wait_for(state="visible")
    # Radix focuses and selects the Organization input on open; clear that so the
    # video does not look like the field is being edited.
    await page.evaluate(
        "() => { document.activeElement?.blur(); window.getSelection()?.removeAllRanges(); }"
    )
    await page.wait_for_timeout(500)
    # Move to Reset Password and click it.
    reset = dialog.get_by_role("button", name="Reset Password", exact=True)
    cursor = await glide(page, reset, cursor, move_ms)
    await reset.click()

    # Move to Generate and Reset; --preview stops here.
    generate = dialog.get_by_role("button", name="Generate and Reset", exact=True)
    await generate.wait_for(state="visible")
    await page.wait_for_timeout(500)
    await glide(page, generate, cursor, move_ms)
    if preview:
        await page.wait_for_timeout(1800)
        return
    # Generate the password and wait for the temporary password to show.
    await generate.click()
    await dialog.get_by_text(
        "Password reset. Share this temporary password securely.", exact=True
    ).wait_for(state="visible")
    await dialog.get_by_role("textbox", name="Temporary password", exact=True).wait_for(
        state="visible"
    )
    await page.wait_for_timeout(2200)


def main() -> None:
    """Parse recording options and record the macro."""
    parser = build_parser(__doc__, "Stop before resetting the password")
    args: argparse.Namespace = parse_args(parser)
    env = load_env()
    start_url = f"{ui_base(env)}/admin?project={project_id()}"
    stem = "reset-password-preview" if args.preview else "reset-password"

    async def open_page(page: Any) -> Cursor:
        """Open the start screen for this macro."""
        return await open_admin_page(page, start_url)

    async def perform(page: Any, cursor: Cursor) -> None:
        """Run the recorded steps for this macro."""
        await reset_password(page, cursor, preview=args.preview, move_ms=args.move_ms)

    with scratch_user(env, USERNAME, register=DEMO_PROFILE):
        run(
            record(
                args, stem=stem, start_url=start_url, open_page=open_page, perform=perform, env=env
            )
        )


if __name__ == "__main__":
    main()

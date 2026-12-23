#!/usr/bin/env python3
"""Record the Settings change-password procedure with a visible, smoothly moving cursor.

Run from the repository root:

    task docs-record SCRIPT=user-guide/authentication-and-users GIF=change-password
    task docs-record SCRIPT=user-guide/authentication-and-users GIF=change-password PREVIEW=1
    task docs-record SCRIPT=authentication-and-users GIF=change-password ARGS=--move-ms=1600

Install Chromium with ``task docs-record-install``.
Authentication uses QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD from the root
.env or environment, or an existing session supplied with --storage-state.
Login and the initial page load happen before recording. The signed-in admin must
currently use the password passw0rd. With .env authentication the script refuses to run
unless QDASH_ADMIN_PASSWORD is passw0rd; with --storage-state this cannot be checked.
The normal run changes the password to p@ssw0rd on screen; --preview stops before
submitting. Once recording ends, even when it fails, the macro changes the password back
to passw0rd through the API (as QDASH_ADMIN_USERNAME), so .env stays valid and the macro
can be rerun. When that fails it prints how to restore the password by hand.
The admin must not be flagged must_change_password.
Recordings are saved under .tmp/docs-gifs/user-guide/authentication-and-users/.
GIF conversion needs ffmpeg.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from common import (
    ApiClient,
    build_parser,
    cleanup_on_stop,
    glide,
    load_env,
    park_cursor,
    parse_args,
    project_id,
    record,
    run,
    ui_base,
    with_retries,
)

if TYPE_CHECKING:
    import argparse

    from common import Cursor

# Demo values typed on screen; login itself uses the credentials from .env.
CURRENT_PASSWORD = "passw0rd"  # noqa: S105
NEW_PASSWORD = "p@ssw0rd"  # noqa: S105


def account_tab(page: Any) -> Any:
    """Return the Account tab in the Settings tab bar."""
    return page.locator(".tabs a.tab").filter(has_text="Account")


async def assert_focused(locator: Any, name: str) -> None:
    """Fail fast when keyboard focus is not on the expected element."""
    await locator.evaluate(
        f"el => {{ if (el !== document.activeElement) throw new Error('Tab missed {name}'); }}"
    )


def active_tab(page: Any, name: str) -> Any:
    """Return the Settings tab with the given label when it is the active tab."""
    return page.locator(".tabs a.tab.tab-active").filter(has_text=name)


async def check_session(page: Any) -> bool:
    """Exit on a failed login or forced password change; return True once Settings is ready."""
    if "/login" in page.url:
        raise SystemExit(
            "Login failed (redirected to /login). If the admin password was changed, "
            "update QDASH_ADMIN_PASSWORD in .env."
        )
    forced = page.get_by_text("You are using a temporary password", exact=False)
    if await forced.count() or await active_tab(page, "Account").count():
        raise SystemExit(
            "The admin is flagged must_change_password, so Settings opens on the Account tab. "
            "Clear the temporary-password state before recording."
        )
    heading = page.get_by_role("heading", name="Settings", exact=True)
    return bool(await heading.count() and await active_tab(page, "Appearance").count())


async def open_settings_page(page: Any, start_url: str) -> Cursor:
    """Load the Settings page on its default Appearance tab before recording starts."""
    # Open Settings and wait for the Appearance tab to render.
    await page.goto(start_url, wait_until="networkidle")
    for _ in range(120):
        if await check_session(page):
            break
        await page.wait_for_timeout(250)
    else:
        raise SystemExit("Settings page did not render the Appearance tab within 30 s")
    # Give the session-dependent effects time to run, then re-check for a forced redirect.
    await page.wait_for_timeout(800)
    if not await check_session(page):
        raise SystemExit("Settings page left the Appearance tab before recording started")
    # Park the cursor at its start position once the Account tab is visible.
    await account_tab(page).wait_for(state="visible")
    return await park_cursor(page)


async def change_password(
    page: Any,
    cursor: Cursor,
    status: dict[str, bool],
    *,
    preview: bool,
    move_ms: int,
    type_delay: int,
) -> None:
    """Open the Account tab, fill the Change Password form, and submit it.

    With ``preview`` the macro stops on the submit button without clicking it. Otherwise
    ``status["submitted"]`` is set just before the submit button is clicked.
    """
    # Move to the Account tab and open it, retrying the click once if needed.
    tab = account_tab(page)
    await page.wait_for_timeout(1200)
    cursor = await glide(page, tab, cursor, move_ms)
    await tab.click()
    try:
        await active_tab(page, "Account").wait_for(state="visible", timeout=2000)
    except Exception:
        await tab.click()
        await active_tab(page, "Account").wait_for(state="visible", timeout=5000)

    # Wait for the Change Password form to appear.
    current = page.get_by_placeholder("Enter current password", exact=True)
    new = page.get_by_placeholder("Enter new password", exact=True)
    confirm = page.get_by_placeholder("Confirm new password", exact=True)
    await current.wait_for(state="visible")
    await page.wait_for_timeout(400)
    # Bring the whole card on screen first, so Tab focus never makes the page jump.
    card = page.locator(".card").filter(
        has=page.get_by_role("heading", name="Change Password", exact=True)
    )
    await card.evaluate("el => el.scrollIntoView({ behavior: 'smooth', block: 'center' })")
    await page.wait_for_timeout(600)
    # Move to the current password field and type it.
    cursor = await glide(page, current, cursor, move_ms)
    await current.click()
    await page.keyboard.type(CURRENT_PASSWORD, delay=type_delay)
    await page.wait_for_timeout(350)
    # Each password input is followed by its show/hide toggle, so two Tabs reach the next input.
    # Tab to the new password field and type the new password.
    await page.keyboard.press("Tab")
    await page.keyboard.press("Tab")
    await assert_focused(new, "New Password")
    await page.keyboard.type(NEW_PASSWORD, delay=type_delay)
    await page.wait_for_timeout(350)
    # Tab to the confirm field and type the new password again.
    await page.keyboard.press("Tab")
    await page.keyboard.press("Tab")
    await assert_focused(confirm, "Confirm New Password")
    await page.keyboard.type(NEW_PASSWORD, delay=type_delay)
    await page.wait_for_timeout(600)

    # Move to the Change Password button; --preview stops here.
    submit = page.get_by_role("button", name="Change Password", exact=True)
    await glide(page, submit, cursor, move_ms)
    if preview:
        await page.wait_for_timeout(1800)
        return
    # Submit and wait for the success message or an error toast.
    status["submitted"] = True
    await submit.click()
    success = page.get_by_text("Password changed successfully!", exact=True)
    error = page.locator('[data-sonner-toast][data-type="error"]')
    await success.or_(error).first.wait_for(state="visible")
    if await error.count():
        message = (await error.first.inner_text()).strip()
        raise SystemExit(f"Password change failed: {message}")
    await page.wait_for_timeout(2200)


def main() -> None:
    """Parse recording options and record the macro."""
    parser = build_parser(__doc__, "Stop before changing the password")
    args: argparse.Namespace = parse_args(parser)
    env = load_env()
    if args.storage_state is None and env.get("QDASH_ADMIN_PASSWORD") != CURRENT_PASSWORD:
        raise SystemExit(
            f"QDASH_ADMIN_PASSWORD must be {CURRENT_PASSWORD!r}, the password this "
            "macro types as the current one. Reset the admin password or .env first."
        )
    start_url = f"{ui_base(env)}/settings?project={project_id()}"
    stem = "change-password-preview" if args.preview else "change-password"
    status = {"submitted": False}

    async def open_page(page: Any) -> Cursor:
        """Open the start screen for this macro."""
        return await open_settings_page(page, start_url)

    async def perform(page: Any, cursor: Cursor) -> None:
        """Run the recorded steps for this macro."""
        await change_password(
            page,
            cursor,
            status,
            preview=args.preview,
            move_ms=args.move_ms,
            type_delay=args.type_delay,
        )

    with cleanup_on_stop():
        try:
            run(
                record(
                    args,
                    stem=stem,
                    start_url=start_url,
                    open_page=open_page,
                    perform=perform,
                    env=env,
                )
            )
        finally:
            if status["submitted"]:
                restore_password(env)


def restore_password(env: dict[str, str]) -> None:
    """Change the admin password back to CURRENT_PASSWORD unless it still works."""

    def restore() -> bool:
        """Report whether the password had to be changed back."""
        try:
            ApiClient.admin(env)
        except SystemExit as exc:
            if " failed with 401" not in str(exc):
                raise
        else:
            return False
        api = ApiClient.login(env, env["QDASH_ADMIN_USERNAME"], NEW_PASSWORD)
        api.request(
            "POST",
            "/auth/change-password",
            {"current_password": NEW_PASSWORD, "new_password": CURRENT_PASSWORD},
        )
        return True

    try:
        restored = with_retries(restore)
    except (SystemExit, OSError) as exc:
        # A RuntimeError fails the GIF and keeps the recording's own error in the traceback.
        raise RuntimeError(
            f"Could not restore the admin password. If it is now {NEW_PASSWORD!r}, change it"
            f" back to {CURRENT_PASSWORD!r} in Settings > Account."
        ) from exc
    if not restored:
        return
    print("Restored the admin password to the one in .env")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Record where a user finds the API credentials for scripts and agents.

Run from the repository root:

    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=programmatic-access
    task docs-record SCRIPT=user-guide/projects-and-data-sharing GIF=programmatic-access PREVIEW=1
    task docs-record SCRIPT=projects-and-data-sharing GIF=programmatic-access ARGS=--move-ms=1600

Install Chromium with ``task docs-record-install``.
Authentication uses QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD from the root
.env or environment, or an existing session supplied with --storage-state.
Login and the initial page load happen before recording, with "admin's project" active
through the ?project= URL and the stored project selection.

The video opens Settings > API Token, points at the masked access token, its Show and
Copy buttons, and the Project ID used for the X-Project-Id header, then clicks Run on
the curl example, which calls GET /auth/me with the token. These are the values a
QDash Client profile needs (api_token and project_id). The panel only displays the
signed-in user's existing token; it cannot issue or regenerate one, so the macro changes
no data. It never clicks Show or Copy, so the token stays masked as dots in the input
and as <your-token> in the curl example. --preview stops before clicking Run.
Recordings are saved under .tmp/docs-gifs/user-guide/projects-and-data-sharing/. GIF
conversion needs ffmpeg.
"""

from __future__ import annotations

from typing import Any

from common import (
    Cursor,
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

ACTIVE_PROJECT_ID = project_id()
STORAGE_KEY = "qdash_current_project_id"


def settings_tab(page: Any, name: str) -> Any:
    """Return the Settings tab with the given label."""
    return page.locator(".tabs a.tab").filter(has_text=name)


def active_tab(page: Any, name: str) -> Any:
    """Return the Settings tab with the given label when it is the active tab."""
    return page.locator(".tabs a.tab.tab-active").filter(has_text=name)


async def open_settings_page(page: Any, url: str) -> Cursor:
    """Load Settings on its default Appearance tab before recording starts."""
    # Open Settings and confirm the login succeeded.
    await page.goto(url, wait_until="networkidle")
    if "/login" in page.url:
        raise SystemExit("Login failed (redirected to /login); check the .env credentials.")
    # Wait for Settings to render on the Appearance tab.
    await page.get_by_role("heading", name="Settings", exact=True).wait_for(state="visible")
    await active_tab(page, "Appearance").wait_for(state="visible")
    await page.wait_for_timeout(800)
    if not await active_tab(page, "Appearance").count():
        raise SystemExit("Settings left the Appearance tab; clear must_change_password first.")
    # Park the cursor at its start position.
    return await park_cursor(page)


async def show_api_access(page: Any, cursor: Cursor, *, preview: bool, move_ms: int) -> None:
    """Open the API Token tab, point at the credentials, and run the curl example."""
    # Move to the API Token tab and open it.
    tab = settings_tab(page, "API Token")
    await page.wait_for_timeout(1200)
    cursor = await glide(page, tab, cursor, move_ms)
    await tab.click()
    # Wait for the API Token panel to render.
    await page.get_by_role("heading", name="API Access Token", exact=True).wait_for(state="visible")
    await page.wait_for_timeout(600)

    token = page.locator('input[type="password"][readonly]')
    project = page.get_by_label("Project ID", exact=True)
    # Check that the panel shows admin's project as the Project ID.
    if await project.input_value() != ACTIVE_PROJECT_ID:
        raise SystemExit("The API Token panel does not show admin's project as the Project ID.")
    # Point at the token, Show, Copy, and Project ID in turn.
    for target in (
        token,
        page.get_by_role("button", name="Show", exact=True),
        page.get_by_role("button", name="Copy", exact=True).first,
        project,
    ):
        cursor = await glide(page, target, cursor, move_ms)
        await page.wait_for_timeout(500)

    # Move to Run; --preview stops here.
    run_button = page.get_by_role("button", name="Run", exact=True)
    cursor = await glide(page, run_button, cursor, move_ms)
    if preview:
        await page.wait_for_timeout(1800)
        return
    # Click Run and wait for the curl result.
    await run_button.click()
    result = page.locator(".alert-success, .alert-error").filter(has_text="(")
    await result.first.wait_for(state="visible")
    # Check that the call succeeded with 200.
    if not await page.locator(".alert-success").filter(has_text="200").count():
        raise SystemExit(f"curl example failed: {(await result.first.inner_text()).strip()}")
    # Point at the result and hold on it.
    await page.wait_for_timeout(400)
    await glide(page, result.first, cursor, move_ms)
    await page.wait_for_timeout(2200)


def main() -> None:
    """Parse recording options and run the programmatic-access macro."""
    parser = build_parser(__doc__, "Stop before running the curl example")
    args = parse_args(parser)
    env = load_env()
    url = f"{ui_base(env)}/settings?project={ACTIVE_PROJECT_ID}"

    async def open_page(page: Any) -> Cursor:
        """Open the Settings page before recording starts."""
        return await open_settings_page(page, url)

    async def perform(page: Any, cursor: Cursor) -> None:
        """Run the on-screen steps."""
        await show_api_access(page, cursor, preview=args.preview, move_ms=args.move_ms)

    stem = "programmatic-access-preview" if args.preview else "programmatic-access"
    run(
        record(
            args,
            stem=stem,
            start_url=url,
            open_page=open_page,
            perform=perform,
            env=env,
            init_script=f"localStorage.setItem({STORAGE_KEY!r}, {ACTIVE_PROJECT_ID!r});",
        )
    )


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Record selecting the Dashboard data scope with a smoothly moving cursor.

Run from the repository root:

    task docs-record SCRIPT=user-guide/dashboards GIF=dashboard-scope-and-metrics
    task docs-record SCRIPT=user-guide/dashboards GIF=dashboard-scope-and-metrics PREVIEW=1
    task docs-record SCRIPT=dashboards GIF=dashboard-scope-and-metrics ARGS=--move-ms=1600

Install Chromium with ``task docs-record-install``.
Authentication uses QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD from the root
.env or environment; the API setup always needs them, even with --storage-state.
The admin must own "admin's project", which every recording starts in, and the project
must hold calibration results for chip 64Q in October 2026.
Before recording, the API setup creates the demo cryostat dr-demo and two cool-downs of
64Q in it: an ended CD-2026-10A (2026-10-01 to 2026-10-20) and an active CD-2026-10B
(from 2026-10-21), which becomes the chip's current cool-down. Existing records are left
as they are, so the macro can be rerun.
The video starts on Dashboard for 64Q in the current cool-down with Latest values,
selects CD-2026-10A, switches Value selection to Average, and scrolls to the populated
Qubit Frequency topology. --preview only opens the cool-down list.
Recordings are saved under .tmp/docs-gifs/user-guide/dashboards/. GIF conversion needs ffmpeg.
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

PROJECT_ID = project_id()
PROJECT_STORAGE_KEY = "qdash_current_project_id"
PROJECT_HEADERS = {"X-Project-Id": PROJECT_ID}
CHIP_ID = "64Q"
CRYO_ID = "dr-demo"
PAST_COOLDOWN = {
    "cooldown_id": "CD-2026-10A",
    "started_at": "2026-10-01T00:00:00",
    "ended_at": "2026-10-20T00:00:00",
}
ACTIVE_COOLDOWN = {
    "cooldown_id": "CD-2026-10B",
    "started_at": "2026-10-21T00:00:00",
    "ended_at": None,
}
METRIC_KEY = "qubit_frequency"
VALUE_MODE = "Average"
METRICS_PATH = f"/metrics/chips/{CHIP_ID}/metrics"


def prepare_cooldowns(api: ApiClient) -> None:
    """Create the demo cryostat and both 64Q cool-downs when they are missing."""
    # Create the demo cryostat.
    cryostats = api.request("GET", "/cryostats", headers=PROJECT_HEADERS)["cryostats"]
    if not any(c["cryo_id"] == CRYO_ID for c in cryostats):
        api.request(
            "POST",
            "/cryostats",
            {"cryo_id": CRYO_ID, "name": "Demo dilution refrigerator"},
            headers=PROJECT_HEADERS,
        )
    # Create the ended cool-down first so the active one ends up as the chip's current one.
    existing = {
        c["cooldown_id"]: c
        for c in api.request("GET", "/cooldowns", headers=PROJECT_HEADERS)["cooldowns"]
    }
    for cooldown in (PAST_COOLDOWN, ACTIVE_COOLDOWN):
        if cooldown["cooldown_id"] in existing:
            if CHIP_ID not in existing[cooldown["cooldown_id"]]["chip_ids"]:
                api.request(
                    "POST",
                    f"/cooldowns/{cooldown['cooldown_id']}/chips/{CHIP_ID}",
                    headers=PROJECT_HEADERS,
                )
            continue
        api.request(
            "POST",
            "/cooldowns",
            {**cooldown, "cryo_id": CRYO_ID, "chip_ids": [CHIP_ID]},
            headers=PROJECT_HEADERS,
        )
    # Confirm the active cool-down is the chip's current one, which sets the default scope.
    chip = api.request("GET", f"/chips/{CHIP_ID}", headers=PROJECT_HEADERS)
    if chip.get("current_cooldown_id") != ACTIVE_COOLDOWN["cooldown_id"]:
        raise SystemExit(
            f"{CHIP_ID} current cool-down is {chip.get('current_cooldown_id')!r}, "
            f"expected {ACTIVE_COOLDOWN['cooldown_id']!r}"
        )


def cooldown_control(page: Any) -> Any:
    """Return the cool-down react-select control."""
    return page.locator(".cooldown-selector-control")


def value_button(page: Any, mode: str) -> Any:
    """Return the Value selection button for a mode label such as Average."""
    return page.locator("button[aria-pressed]").filter(has_text=mode)


async def open_dashboard(page: Any, start_url: str) -> Cursor:
    """Load Dashboard for 64Q in its current cool-down before recording starts."""
    # Open Dashboard and confirm the login succeeded.
    await page.goto(start_url, wait_until="networkidle")
    if "/login" in page.url:
        raise SystemExit("Login failed; check QDASH_ADMIN_PASSWORD in .env")
    # Wait for the current cool-down and the metric topology to render.
    await (
        cooldown_control(page)
        .get_by_text(f"{ACTIVE_COOLDOWN['cooldown_id']} (active)", exact=True)
        .wait_for(state="visible")
    )
    await value_button(page, "Latest").and_(page.locator("[aria-pressed='true']")).wait_for()
    await page.locator(f"#dashboard-qubit-metric-{METRIC_KEY}").wait_for(state="visible")
    await page.wait_for_load_state("networkidle")
    await page.evaluate("window.scrollTo(0, 0)")
    # Park the cursor at its start position.
    await page.wait_for_timeout(800)
    return await park_cursor(page)


# The app scrolls an inner container rather than the window, so mark the nearest
# scrollable ancestor and return its current and target scroll offsets.
SCROLL_TARGET_JS = """
el => {
  let box = el.parentElement;
  while (box && !(box.scrollHeight > box.clientHeight
      && /(auto|scroll)/.test(getComputedStyle(box).overflowY))) {
    box = box.parentElement;
  }
  box = box || document.scrollingElement;
  box.setAttribute('data-pw-scroll', '');
  const top = el.getBoundingClientRect().top - box.getBoundingClientRect().top;
  return [box.scrollTop, Math.max(0, box.scrollTop + top - 24)];
}
"""


async def smooth_scroll_to(page: Any, locator: Any, duration_ms: int) -> None:
    """Scroll the page so the element top sits near the viewport top, in eased steps."""
    start, target = await locator.evaluate(SCROLL_TARGET_JS)
    frames = max(1, round(duration_ms / (1000 / 60)))
    for frame in range(1, frames + 1):
        progress = frame / frames
        eased = progress * progress * (3 - 2 * progress)
        await page.evaluate(
            "y => { document.querySelector('[data-pw-scroll]').scrollTop = y; }",
            start + (target - start) * eased,
        )
        await page.wait_for_timeout(duration_ms / frames)


async def select_scope(page: Any, cursor: Cursor, *, preview: bool, move_ms: int) -> None:
    """Pick the past cool-down, switch to average values, and show a metric topology."""
    # Open the cool-down list; --preview stops here.
    control = cooldown_control(page)
    await page.wait_for_timeout(1200)
    cursor = await glide(page, control, cursor, move_ms)
    await page.wait_for_timeout(300)
    await control.click()
    option = page.get_by_role("option", name=PAST_COOLDOWN["cooldown_id"], exact=True)
    await option.wait_for(state="visible")
    if preview:
        await page.wait_for_timeout(1800)
        return
    # Select the ended cool-down and wait for its metrics.
    await page.wait_for_timeout(400)
    cursor = await glide(page, option, cursor, max(200, move_ms // 2))
    async with page.expect_response(lambda r: METRICS_PATH in r.url and r.ok):
        await option.click()
    await control.get_by_text(PAST_COOLDOWN["cooldown_id"], exact=True).wait_for()
    await page.wait_for_timeout(1400)
    # Switch Value selection and wait for the recomputed metrics.
    button = value_button(page, VALUE_MODE)
    cursor = await glide(page, button, cursor, move_ms)
    async with page.expect_response(
        lambda r: METRICS_PATH in r.url and f"selection_mode={VALUE_MODE.lower()}" in r.url
    ):
        await button.click()
    await page.locator("button[aria-pressed='true']").filter(has_text=VALUE_MODE).wait_for()
    await page.wait_for_load_state("networkidle")
    await page.wait_for_timeout(1400)
    # Move the cursor aside and scroll to the populated metric topology.
    viewport = page.viewport_size
    await page.mouse.move(viewport["width"] - 120, viewport["height"] // 2)
    metric = page.locator(f"#dashboard-qubit-metric-{METRIC_KEY}")
    await smooth_scroll_to(page, metric, max(1200, move_ms * 2))
    # Hold on the result.
    await page.wait_for_timeout(2600)


def main() -> None:
    """Parse recording options, prepare the cool-downs, and record the macro."""
    parser = build_parser(__doc__, "Open the cool-down list without selecting one")
    args: argparse.Namespace = parse_args(parser)
    env = load_env()
    prepare_cooldowns(ApiClient.admin(env))
    start_url = f"{ui_base(env)}/dashboard?project={PROJECT_ID}&chip={CHIP_ID}"
    stem = "dashboard-scope-and-metrics-preview" if args.preview else "dashboard-scope-and-metrics"

    async def open_page(page: Any) -> Cursor:
        """Open the start screen for this macro."""
        return await open_dashboard(page, start_url)

    async def perform(page: Any, cursor: Cursor) -> None:
        """Run the recorded steps for this macro."""
        await select_scope(page, cursor, preview=args.preview, move_ms=args.move_ms)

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

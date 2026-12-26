"""Shared helpers for the docs GIF recording macros under scripts/docs_gifs/pages/.

Each macro script defines how to prepare data, open the start page, and perform the
on-screen steps; this module handles authentication, cursor motion, the screencast,
GIF conversion, and direct API calls used to set up demo data outside the video.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import functools
import importlib.util
import json
import os
import signal
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any

from gif import DEFAULT_GIF_FPS, GIF_FPS_CHOICES, convert_video_to_gif

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator
    from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[3]
OUTPUT_DIR = REPO_ROOT / ".tmp" / "docs-gifs"
DEFAULT_VIEWPORT = "1376x860"

Cursor = tuple[float, float]


def recorder_helpers() -> ModuleType:
    """Load the existing docs recorder without modifying its command-line interface."""
    spec = importlib.util.spec_from_file_location(
        "qdash_docs_recorder", REPO_ROOT / "docs/demos/record.py"
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Cannot load docs/demos/record.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_env() -> dict[str, str]:
    """Return the root .env values overlaid with the process environment."""
    return recorder_helpers().load_env(REPO_ROOT / ".env") | dict(os.environ)


def ui_base(env: dict[str, str]) -> str:
    """Return the local UI origin, for example http://localhost:5714."""
    return f"http://localhost:{env.get('UI_PORT', '5714')}"


def api_base(env: dict[str, str]) -> str:
    """Return the API origin behind the Caddy proxy, for example http://localhost:5714/api."""
    return f"{ui_base(env)}/api"


class ApiClient:
    """Minimal QDash API client for preparing demo data before recording."""

    def __init__(self, base: str, token: str | None = None) -> None:
        """Store the API origin and an optional bearer token."""
        self.base = base.rstrip("/")
        self.token = token
        self.default_project_id: str | None = None

    @classmethod
    def login(cls, env: dict[str, str], username: str, password: str) -> ApiClient:
        """Authenticate with form credentials and return a client holding the token."""
        client = cls(api_base(env))
        body = urllib.parse.urlencode({"username": username, "password": password}).encode()
        data = client._send("POST", "/auth/login", body, "application/x-www-form-urlencoded")
        client.token = data["access_token"]
        client.default_project_id = data.get("default_project_id")
        return client

    @classmethod
    def admin(cls, env: dict[str, str]) -> ApiClient:
        """Log in as the admin from QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD."""
        if not all(env.get(key) for key in ("QDASH_ADMIN_USERNAME", "QDASH_ADMIN_PASSWORD")):
            raise SystemExit("Set QDASH_ADMIN_USERNAME and QDASH_ADMIN_PASSWORD in .env")
        return cls.login(env, env["QDASH_ADMIN_USERNAME"], env["QDASH_ADMIN_PASSWORD"])

    def request(
        self,
        method: str,
        path: str,
        payload: Any = None,
        *,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Send a JSON request and return the decoded response (None for an empty body)."""
        body = None if payload is None else json.dumps(payload).encode()
        return self._send(method, path, body, "application/json", headers)

    def _send(
        self,
        method: str,
        path: str,
        body: bytes | None,
        content_type: str,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Perform the HTTP call and raise SystemExit with the API detail on failure."""
        request = urllib.request.Request(  # noqa: S310 - the URL is the local QDash API.
            self.base + path, data=body, method=method
        )
        request.add_header("Content-Type", content_type)
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            raise SystemExit(f"{method} {path} failed with {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise SystemExit(f"Cannot reach the QDash API at {self.base}: {exc.reason}") from exc
        return json.loads(raw) if raw else None


def retryable(exc: BaseException) -> bool:
    """Return True for API failures that a busy or restarting stack can recover from."""
    if isinstance(exc, OSError):  # Timeouts and refused connections.
        return True
    message = str(exc)
    return "Cannot reach the QDash API" in message or " failed with 5" in message


def with_retries(call: Callable[[], Any], *, attempts: int = 4, pause_s: float = 5) -> Any:
    """Return ``call()``, trying again while a busy stack times out or answers 5xx."""
    for _ in range(attempts - 1):
        try:
            return call()
        except (SystemExit, OSError) as exc:
            if not retryable(exc):
                raise
            print(f"Retrying: {exc}")
            time.sleep(pause_s)
    return call()


def delete_record(env: dict[str, str], path: str, headers: dict[str, str] | None = None) -> None:
    """Delete one record the macro created; a record that is already gone is fine.

    It logs in again because a long recording may outlive the first token.
    """
    try:
        with_retries(lambda: ApiClient.admin(env).request("DELETE", path, headers=headers))
    except SystemExit as exc:
        if " failed with 404" not in str(exc):
            raise
        return
    print(f"Deleted {path}")


def _exit_on_signal(signum: int, frame: object) -> None:
    """Turn the runner's stop signal (timeout or Ctrl-C) into SystemExit so cleanup runs."""
    raise SystemExit(128 + signum)


@contextlib.contextmanager
def cleanup_on_stop() -> Iterator[None]:
    """Let ``finally`` blocks run when the runner stops the macro.

    The runner sends SIGTERM, or CTRL_BREAK (SIGBREAK) on Windows.
    """
    stop_signal = getattr(signal, "SIGBREAK", signal.SIGTERM)
    previous = signal.signal(stop_signal, _exit_on_signal)
    try:
        yield
    finally:
        signal.signal(stop_signal, previous)


def user_exists(api: ApiClient, username: str) -> bool:
    """Report whether an account with ``username`` exists."""
    users = api.request("GET", "/admin/users?limit=1000")["users"]
    return any(user["username"] == username for user in users)


@contextlib.contextmanager
def scratch_user(
    env: dict[str, str], username: str, *, register: dict[str, Any] | None = None
) -> Iterator[None]:
    """Own ``username`` for one recording and delete it afterwards.

    The account must not exist yet, so the macro never deletes a user it did not create.
    With ``register`` the account is created through the API before recording (the
    payload of ``POST /auth/register`` without the username); otherwise the macro creates
    it on screen. On exit, including a failure, a timeout, or Ctrl-C, the account is
    deleted when it exists, which also deletes its default project.
    """
    api = ApiClient.admin(env)
    if user_exists(api, username):
        raise SystemExit(
            f"{username!r} already exists. This macro only deletes the account it creates;"
            " delete the user in Admin > Users first."
        )
    with cleanup_on_stop():
        try:
            if register is not None:
                api.request("POST", "/auth/register", {"username": username, **register})
            yield
        finally:
            if with_retries(lambda: user_exists(ApiClient.admin(env), username)):
                delete_record(env, f"/admin/users/{username}")


@contextlib.contextmanager
def scratch_project(env: dict[str, str], name: str, description: str) -> Iterator[None]:
    """Provide an admin-owned project called ``name`` for one recording.

    An existing one is used as it is; otherwise it is created and deleted on exit.
    """

    def find() -> list[dict[str, Any]]:
        """Return every project called ``name``."""
        projects = ApiClient.admin(env).request("GET", "/admin/projects?limit=1000")["projects"]
        return [project for project in projects if project["name"] == name]

    owners = [project["owner_username"] for project in find()]
    if owners == [env["QDASH_ADMIN_USERNAME"]]:
        yield
        return
    if owners:
        raise SystemExit(
            f"Expected at most one project named {name!r}, owned by the admin;"
            f" found projects owned by {owners}"
        )
    with cleanup_on_stop():
        try:
            ApiClient.admin(env).request(
                "POST", "/projects", {"name": name, "description": description}
            )
            yield
        finally:
            for project in with_retries(find):
                if project["owner_username"] == env["QDASH_ADMIN_USERNAME"]:
                    delete_record(env, f"/projects/{project['project_id']}")


PROJECT_STORAGE_KEY = "qdash_current_project_id"


@functools.cache
def project_id() -> str:
    """Return the project every macro records in.

    DOCS_GIF_PROJECT_ID overrides it; otherwise it is the admin's default project, which is
    "admin's project" on a fresh deployment.
    """
    env = load_env()
    if env.get("DOCS_GIF_PROJECT_ID"):
        return env["DOCS_GIF_PROJECT_ID"]
    default = with_retries(lambda: ApiClient.admin(env)).default_project_id
    if not default:
        raise SystemExit("The admin has no default project; set DOCS_GIF_PROJECT_ID in .env")
    return default


def project_init_script() -> str:
    """Return an init script that selects the recording project in localStorage."""
    return f"localStorage.setItem({PROJECT_STORAGE_KEY!r}, {project_id()!r});"


def member_row(page: Any, username: str) -> Any:
    """Return the row for ``username`` in the members table of Settings > Project.

    The avatar's alt text repeats the username, so match the visible text and not the
    accessible name of the cell.
    """
    return page.locator("tbody tr").filter(has=page.get_by_text(username, exact=True))


async def glide(page: Any, locator: Any, start: Cursor, duration_ms: int) -> Cursor:
    """Move to an element center with timed smoothstep interpolation."""
    await locator.wait_for(state="visible")
    await locator.scroll_into_view_if_needed()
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


async def park_cursor(page: Any, *, bottom_offset: float = 200) -> Cursor:
    """Place the cursor near the lower-right corner and return its position.

    The cursor sits 200 px from the right edge and ``bottom_offset`` px above the bottom.
    """
    viewport = page.viewport_size
    cursor = (viewport["width"] - 200, viewport["height"] - bottom_offset)
    await page.mouse.move(*cursor)
    await page.wait_for_timeout(500)
    return cursor


# Render selects with an in-page picker so the screencast captures the options and they
# can be clicked; a native select popup is drawn by the OS and never reaches the video.
# The picker focuses the selected option on open, so keep only the hovered option
# highlighted and drop the fade; otherwise the highlight moves in two steps.
IN_PAGE_PICKER_CSS = """
select, select::picker(select) { appearance: base-select; }
select option { transition: none; }
select option:focus-visible:not(:hover) { background-color: transparent; }
"""
# The picker opens in the top layer, above any z-index, so re-show the cursor dot as a
# manual popover to stack it above the picker.
RAISE_CURSOR_JS = """
() => {
  const dot = document.getElementById('pw-cursor');
  if (!dot) return;
  if (!dot.hasAttribute('popover')) {
    dot.setAttribute('popover', 'manual');
    Object.assign(dot.style, { right: 'auto', bottom: 'auto', padding: '0', overflow: 'visible' });
  }
  if (dot.matches(':popover-open')) dot.hidePopover();
  dot.showPopover();
}
"""


async def use_in_page_pickers(page: Any) -> None:
    """Style every select on the page to open an in-page picker."""
    await page.add_style_tag(content=IN_PAGE_PICKER_CSS)


async def hover_option(
    page: Any, select: Any, value: str, cursor: Cursor, move_ms: int
) -> tuple[Any, Cursor]:
    """Open an in-page select picker and glide to an option; the caller clicks it.

    The cursor should already rest on the select. Returns the option and cursor position.
    """
    await page.wait_for_timeout(400)
    await select.click()
    option = select.locator(f"option[value='{value}']")
    await option.wait_for(state="visible")
    await page.evaluate(RAISE_CURSOR_JS)
    # The option sits right next to the select, so use a quicker glide for the short hop.
    await page.wait_for_timeout(250)
    cursor = await glide(page, option, cursor, max(200, move_ms // 2))
    return option, cursor


def build_parser(description: str | None, preview_help: str) -> argparse.ArgumentParser:
    """Return the argument parser shared by every macro."""
    parser = argparse.ArgumentParser(
        description=description, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--headed", action="store_true", help="Show the Chromium window")
    parser.add_argument("--preview", action="store_true", help=preview_help)
    parser.add_argument("--gif", action="store_true", help="Also convert the video to GIF")
    parser.add_argument("--storage-state", type=Path, help="Existing Playwright session JSON")
    parser.add_argument("--output", type=Path, default=OUTPUT_DIR)
    parser.add_argument("--viewport", default=DEFAULT_VIEWPORT)
    parser.add_argument(
        "--fps",
        type=int,
        default=DEFAULT_GIF_FPS,
        choices=GIF_FPS_CHOICES,
        help="Video and GIF frame rate (GIF delays are 10 ms units, so it must divide 100)",
    )
    parser.add_argument("--move-ms", type=int, default=600, help="Duration of each cursor glide")
    parser.add_argument(
        "--type-delay", type=int, default=100, help="Delay per typed character (ms)"
    )
    return parser


def parse_args(parser: argparse.ArgumentParser) -> argparse.Namespace:
    """Parse and validate the shared options."""
    args = parser.parse_args()
    if args.move_ms <= 0 or args.type_delay < 0:
        parser.error("--move-ms must be positive and --type-delay must be nonnegative")
    return args


async def check_no_error(page: Any) -> None:
    """Stop when the page shows an error banner, so a GIF of a broken page is never ok."""
    banner = page.locator(".alert-error").filter(visible=True)
    if await banner.count():
        raise SystemExit(f"The page shows an error: {(await banner.first.inner_text()).strip()}")


async def record(
    args: argparse.Namespace,
    *,
    stem: str,
    start_url: str,
    open_page: Callable[[Any], Awaitable[Cursor]],
    perform: Callable[[Any, Cursor], Awaitable[None]],
    env: dict[str, str] | None = None,
    login: tuple[str, str] | None = None,
    init_script: str | None = None,
) -> None:
    """Authenticate outside the video, then record ``perform`` in a fresh context.

    ``open_page`` loads the start screen and returns the parked cursor position before the
    screencast starts. ``login`` overrides the admin credentials from .env, and
    ``init_script`` runs in every page before the app (for example to seed localStorage).
    """
    from playwright.async_api import async_playwright

    helpers = recorder_helpers()
    env = env if env is not None else load_env()
    viewport = helpers.parse_viewport(args.viewport)
    if min(viewport.values()) <= 200:
        raise SystemExit("Viewport width and height must exceed 200 pixels")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=not args.headed,
            args=["--disable-features=TranslateTrigger", "--disable-translate-trigger"],
        )
        try:
            state: Any = str(args.storage_state.resolve()) if args.storage_state else None
            if state is None:
                auth_env = dict(env)
                if login is not None:
                    auth_env["DOCS_RECORD_USERNAME"], auth_env["DOCS_RECORD_PASSWORD"] = login
                    auth = {
                        "usernameEnv": "DOCS_RECORD_USERNAME",
                        "passwordEnv": "DOCS_RECORD_PASSWORD",
                    }
                else:
                    if not all(
                        env.get(key) for key in ("QDASH_ADMIN_USERNAME", "QDASH_ADMIN_PASSWORD")
                    ):
                        raise SystemExit("Set admin credentials in .env or use --storage-state")
                    auth = {
                        "usernameEnv": "QDASH_ADMIN_USERNAME",
                        "passwordEnv": "QDASH_ADMIN_PASSWORD",
                    }
                state = await helpers.preauth_storage_state(
                    browser, {"target": {"url": start_url}, "auth": auth}, auth_env, viewport
                )
            video_path = output / f"{stem}.webm"
            context = await browser.new_context(viewport=viewport, storage_state=state)
            try:
                await context.add_init_script(f"({helpers.CURSOR_JS})();")
                if init_script:
                    await context.add_init_script(init_script)
                page = await context.new_page()
                page.set_default_timeout(30000)
                cursor = await open_page(page)
                await check_no_error(page)
                # Start recording only after the start screen has rendered, so loading
                # states stay out of the video.
                await page.screencast.start(path=str(video_path), fps=args.fps, size=viewport)
                try:
                    await perform(page, cursor)
                    await check_no_error(page)
                finally:
                    await page.screencast.stop()
            finally:
                await context.close()
            print(f"Video: {video_path}")
            if args.gif:
                gif_path = output / f"{stem}.gif"
                convert_video_to_gif(video_path, gif_path, fps=args.fps)
                print(f"GIF: {gif_path}")
        finally:
            await browser.close()


def run(coroutine: Awaitable[None]) -> None:
    """Run a macro coroutine to completion."""
    asyncio.run(coroutine)  # type: ignore[arg-type]

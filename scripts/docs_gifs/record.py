#!/usr/bin/env python3
"""Record the user-guide GIFs of one docs page, one isolated macro process per GIF.

Run it through Task from the repository root:

    task docs-record                                        # list pages and macros
    task docs-record SCRIPT=user-guide/first-calibration    # every GIF on the page
    task docs-record SCRIPT=first-calibration GIF=first-calibration-start
    task docs-record SCRIPT=authentication-and-users PREVIEW=1 ARGS="--fps 10"

The page is given as its docs path. ``user-guide/first-calibration``, ``first-calibration``,
``docs/src/content/docs/user-guide/first-calibration.mdx`` and the published URL all name
the same page.
Its macros live in ``scripts/docs_gifs/pages/<page>/``; each ``<stem>.py`` there records
``<stem>.gif`` and files starting with ``_`` are shared modules. When the folder has a
``_cleanup.py``, it runs once after the last GIF, also after a failure or Ctrl-C.

Each macro runs in its own process, so a failure or timeout in one GIF does not stop the
others. Output, including a log per GIF, goes to ``.tmp/docs-gifs/<page>/``. The command
exits with 1 when any GIF failed and prints a summary of every result.
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO_ROOT = ROOT.parents[1]
PAGES_DIR = ROOT / "pages"
LIB_DIR = ROOT / "lib"
OUTPUT_DIR = REPO_ROOT / ".tmp" / "docs-gifs"
PUBLISH_DIR = REPO_ROOT / "docs" / "public" / "images" / "guides"
DEFAULT_VIEWPORT = "1376x860"
IS_WINDOWS = os.name == "nt"
# A first-calibration scene may run the whole guide, including a calibration, off camera.
DEFAULT_TIMEOUT_S = 20 * 60
CLEANUP_TIMEOUT_S = 5 * 60
# How long a stopped macro may take to close its browser and delete its demo data.
STOP_GRACE_S = 60


class SelectionError(LookupError):
    """Raised when a page or GIF argument matches no macro, or a page name is ambiguous."""


@dataclass(frozen=True)
class Result:
    """Outcome of one macro run."""

    stem: str
    status: str
    seconds: float
    gif: Path
    log: Path

    @property
    def ok(self) -> bool:
        """Report whether the macro produced its GIF."""
        return self.status == "ok"


def normalize_page(value: str) -> str:
    """Reduce a docs path, file name or published URL to a page key such as user-guide/x."""
    text = value.strip()
    if "://" in text:
        text = urllib.parse.urlparse(text).path
    text = text.split("#", 1)[0].split("?", 1)[0].strip("/")
    parts = [part for part in text.split("/") if part]
    # The published site lives under /qdash/ and the sources under docs/src/content/docs/.
    while parts and parts[0] in {"qdash", "docs", "src", "content"}:
        parts.pop(0)
    if parts:
        last = parts[-1]
        for suffix in (".mdx", ".md", ".html"):
            if last.endswith(suffix):
                parts[-1] = last[: -len(suffix)]
    return "/".join(parts)


def macro_files(page_dir: Path) -> list[Path]:
    """Return the macros of a page folder in file-name order."""
    return sorted(
        path for path in page_dir.glob("*.py") if path.is_file() and not path.name.startswith("_")
    )


def list_pages(pages_dir: Path | None = None) -> list[str]:
    """Return every page key that has at least one macro."""
    pages_dir = pages_dir or PAGES_DIR
    return sorted(
        path.relative_to(pages_dir).as_posix()
        for path in pages_dir.rglob("*")
        if path.is_dir() and macro_files(path)
    )


def resolve_page(value: str, pages_dir: Path | None = None) -> str:
    """Return the page key for ``value``, matching a bare page name when it is unique."""
    pages_dir = pages_dir or PAGES_DIR
    key = normalize_page(value)
    pages = list_pages(pages_dir)
    if key in pages:
        return key
    matches = [page for page in pages if page.rsplit("/", 1)[-1] == key]
    if len(matches) == 1:
        return matches[0]
    detail = f"matches several pages: {', '.join(matches)}" if matches else "has no macros"
    raise SelectionError(f"Page {value!r} {detail}")


def select_macros(page_dir: Path, stems: list[str]) -> list[Path]:
    """Return the page's macros, limited to ``stems`` when any are given."""
    macros = macro_files(page_dir)
    if not stems:
        return macros
    known = {path.stem: path for path in macros}
    unknown = [stem for stem in stems if stem not in known]
    if unknown:
        raise SelectionError(
            f"No macro for GIF {', '.join(unknown)} in {page_dir.name}; "
            f"available: {', '.join(known)}"
        )
    return [known[stem] for stem in stems]


def _stop(process: subprocess.Popen[bytes]) -> None:
    """Ask the macro to clean up and exit, and kill it when it does not."""
    if process.poll() is not None:
        return
    if IS_WINDOWS:
        # CTRL_BREAK reaches the macro's own process group and runs its cleanup. It needs a
        # shared console; without one, end the process tree at once.
        try:
            process.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
            process.wait(timeout=STOP_GRACE_S)
        except (OSError, subprocess.TimeoutExpired):
            subprocess.run(  # noqa: S603 - fixed arguments, taskkill ships with Windows.
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],  # noqa: S607
                capture_output=True,
                check=False,
            )
            process.wait()
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=STOP_GRACE_S)
    except ProcessLookupError:
        return
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def run_macro(command: list[str], env: dict[str, str], log: Path, timeout_s: float) -> str:
    """Run one macro, mirroring its output to the terminal and ``log``; return its status."""
    # Its own session (POSIX) or process group (Windows) lets _stop signal the macro and its
    # Chromium children without signalling the runner.
    process = subprocess.Popen(  # noqa: S603 - the command is built from local macro paths.
        command,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    timed_out = threading.Event()

    def on_timeout() -> None:
        timed_out.set()
        _stop(process)

    timer = threading.Timer(timeout_s, on_timeout)
    timer.start()
    try:
        with log.open("wb") as handle:
            assert process.stdout is not None
            for line in process.stdout:
                sys.stdout.buffer.write(line)
                sys.stdout.flush()
                handle.write(line)
        process.wait()
    except BaseException:
        _stop(process)
        raise
    finally:
        timer.cancel()
    if timed_out.is_set():
        return "timeout"
    return "ok" if process.returncode == 0 else f"failed ({process.returncode})"


def macro_env(page_dir: Path) -> dict[str, str]:
    """Return the environment that lets a macro import lib/ and its page's shared modules."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(LIB_DIR), str(page_dir), env.get("PYTHONPATH")])
    )
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def record_page(
    page: str,
    macros: list[Path],
    *,
    output: Path,
    macro_args: list[str],
    preview: bool,
    timeout_s: float,
    publish: bool,
) -> list[Result]:
    """Record every macro in its own process and return one result per GIF."""
    output.mkdir(parents=True, exist_ok=True)
    results: list[Result] = []
    for index, macro in enumerate(macros, start=1):
        stem = macro.stem + ("-preview" if preview else "")
        gif = output / f"{stem}.gif"
        log = output / f"{stem}.log"
        print(f"\n==> [{index}/{len(macros)}] {page}: {macro.stem}", flush=True)
        command = [sys.executable, str(macro), "--gif", "--output", str(output)]
        command += ["--preview"] if preview else []
        command += macro_args
        # Remove the previous GIF so a run that exits 0 without one is not reported as ok.
        gif.unlink(missing_ok=True)
        env = macro_env(macro.parent)
        started = time.monotonic()
        status = run_macro(command, env, log, timeout_s)
        if status == "ok" and not gif.exists():
            status = "failed (no GIF)"
        results.append(Result(macro.stem, status, time.monotonic() - started, gif, log))
        if status == "ok" and publish and not preview:
            PUBLISH_DIR.mkdir(parents=True, exist_ok=True)
            shutil.copy2(gif, PUBLISH_DIR / gif.name)
    return results


def clean_page(page: str, page_dir: Path, output: Path) -> bool:
    """Run the page's ``_cleanup.py`` when it has one and report whether it succeeded."""
    script = page_dir / "_cleanup.py"
    if not script.is_file():
        return True
    print(f"\n==> {page}: cleanup", flush=True)
    output.mkdir(parents=True, exist_ok=True)
    log = output / "cleanup.log"
    status = run_macro([sys.executable, str(script)], macro_env(page_dir), log, CLEANUP_TIMEOUT_S)
    if status != "ok":
        print(f"error: cleanup {status}; demo data may remain, see {log}", file=sys.stderr)
    return status == "ok"


def print_summary(page: str, results: list[Result]) -> None:
    """Print one line per GIF with its status and where to look next."""
    print(f"\nSummary for {page}:")
    width = max((len(result.stem) for result in results), default=0)
    for result in results:
        where = result.gif if result.ok else result.log
        where_text = where.relative_to(REPO_ROOT) if where.is_relative_to(REPO_ROOT) else where
        print(f"  {result.stem:<{width}}  {result.status:<16} {result.seconds:6.0f}s  {where_text}")
    failed = sum(not result.ok for result in results)
    print(f"{len(results) - failed} ok, {failed} failed")


def print_pages() -> None:
    """Print every page and the GIFs its macros record."""
    for page in list_pages():
        print(page)
        for macro in macro_files(PAGES_DIR / page):
            print(f"  {macro.stem}")


def build_parser() -> argparse.ArgumentParser:
    """Return the runner's argument parser."""
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        usage="%(prog)s [page] [options] [-- macro options]",
    )
    parser.add_argument("page", nargs="?", help="Docs page path; omit to list pages")
    parser.add_argument(
        "--gif",
        action="append",
        default=[],
        help="Record only this GIF stem; repeat or separate with commas",
    )
    parser.add_argument("--preview", action="store_true", help="Pass --preview to every macro")
    parser.add_argument("--headless", action="store_true", help="Hide the Chromium window")
    parser.add_argument("--viewport", default=DEFAULT_VIEWPORT, help="Recording size WxH")
    parser.add_argument(
        "--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="Seconds allowed per GIF"
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help=f"Copy successful GIFs to {PUBLISH_DIR.relative_to(REPO_ROOT)}",
    )
    parser.add_argument("--output", type=Path, help="Output folder (default .tmp/docs-gifs/<page>)")
    parser.add_argument("--list", action="store_true", help="List pages and their GIFs")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the command line and return its exit status."""
    argv = list(sys.argv[1:] if argv is None else argv)
    macro_args: list[str] = []
    if "--" in argv:
        split = argv.index("--")
        argv, macro_args = argv[:split], argv[split + 1 :]
    parser = build_parser()
    args = parser.parse_args(argv)
    page_arg = (args.page or "").strip()
    if args.list or not page_arg:
        print_pages()
        return 0
    stems = [stem.strip() for value in args.gif for stem in value.split(",") if stem.strip()]
    try:
        page = resolve_page(page_arg)
    except SelectionError as exc:
        print(f"error: {exc}\n\nAvailable pages:", file=sys.stderr)
        for known in list_pages():
            print(f"  {known}", file=sys.stderr)
        return 2
    try:
        macros = select_macros(PAGES_DIR / page, stems)
    except SelectionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    macro_args = ["--viewport", args.viewport, *([] if args.headless else ["--headed"])] + [
        arg for arg in macro_args if arg
    ]
    output = (args.output or OUTPUT_DIR / page).resolve()
    results: list[Result] = []
    cleaned = True
    try:
        results = record_page(
            page,
            macros,
            output=output,
            macro_args=macro_args,
            preview=args.preview,
            timeout_s=args.timeout,
            publish=args.publish,
        )
    except KeyboardInterrupt:
        print("\nInterrupted; skipping the remaining GIFs.", file=sys.stderr)
        return 130
    finally:
        cleaned = clean_page(page, PAGES_DIR / page, output)
    print_summary(page, results)
    return 0 if cleaned and all(result.ok for result in results) else 1


if __name__ == "__main__":
    # Stop the macro and clean up on SIGTERM as on Ctrl-C.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    sys.exit(main())

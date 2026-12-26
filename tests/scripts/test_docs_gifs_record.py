"""Page selection and per-GIF isolation in the docs GIF runner."""

import importlib.util
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "docs_gifs_record", ROOT / "scripts/docs_gifs/record.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve the module through sys.modules while building the class.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


rec = _load()

# Writes the GIF the runner expects, or fails, depending on the macro's file name.
FAKE_MACRO = """
import argparse, sys
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--output", type=Path)
parser.add_argument("--preview", action="store_true")
args, _ = parser.parse_known_args()
stem = Path(__file__).stem
if stem == "broken":
    print("selector not found")
    sys.exit(1)
if stem == "hangs":
    import time
    time.sleep(60)
name = stem + ("-preview" if args.preview else "")
(args.output / f"{name}.gif").write_bytes(b"GIF89a")
"""


@pytest.mark.parametrize(
    "value",
    [
        "user-guide/first-calibration",
        "first-calibration",
        "docs/src/content/docs/user-guide/first-calibration.mdx",
        "docs/user-guide/first-calibration.md",
        "/user-guide/first-calibration.html#prepare-a-chip",
        "https://oqtopus-team.github.io/qdash/user-guide/first-calibration.html",
    ],
)
def test_page_forms_resolve_to_the_same_page(value: str) -> None:
    assert rec.resolve_page(value) == "user-guide/first-calibration"


def test_unknown_page_is_rejected() -> None:
    with pytest.raises(rec.SelectionError, match="has no macros"):
        rec.resolve_page("user-guide/does-not-exist")


def test_ambiguous_bare_page_name_is_rejected(tmp_path: Path) -> None:
    for section in ("user-guide", "developer-guide"):
        (tmp_path / section / "setup").mkdir(parents=True)
        (tmp_path / section / "setup" / "setup-step.py").write_text("")
    with pytest.raises(rec.SelectionError, match="several pages"):
        rec.resolve_page("setup", tmp_path)
    assert rec.resolve_page("developer-guide/setup", tmp_path) == "developer-guide/setup"


def test_shared_modules_are_not_macros() -> None:
    stems = [path.stem for path in rec.macro_files(rec.PAGES_DIR / "user-guide/first-calibration")]
    assert "first-calibration-start" in stems
    assert "_journey" not in stems


def test_gif_filter_selects_named_macros_in_given_order() -> None:
    page_dir = rec.PAGES_DIR / "user-guide/authentication-and-users"
    selected = rec.select_macros(page_dir, ["reset-password", "create-user"])
    assert [path.stem for path in selected] == ["reset-password", "create-user"]
    with pytest.raises(rec.SelectionError, match="No macro for GIF typo"):
        rec.select_macros(page_dir, ["typo"])


def _fake_page(tmp_path: Path, *stems: str) -> Path:
    page_dir = tmp_path / "pages" / "guide"
    page_dir.mkdir(parents=True)
    for stem in stems:
        (page_dir / f"{stem}.py").write_text(FAKE_MACRO)
    return page_dir


def test_one_failing_gif_does_not_stop_the_others(tmp_path: Path) -> None:
    macros = rec.macro_files(_fake_page(tmp_path, "alpha", "broken", "gamma"))
    output = tmp_path / "out"

    results = rec.record_page(
        "guide",
        macros,
        output=output,
        macro_args=[],
        preview=False,
        timeout_s=30,
        publish=False,
    )

    assert {r.stem: r.status for r in results} == {
        "alpha": "ok",
        "broken": "failed (1)",
        "gamma": "ok",
    }
    assert (output / "gamma.gif").exists()
    assert "selector not found" in (output / "broken.log").read_text()


def test_timed_out_gif_is_stopped_and_reported(tmp_path: Path) -> None:
    macros = rec.macro_files(_fake_page(tmp_path, "hangs", "zeta"))

    results = rec.record_page(
        "guide",
        macros,
        output=tmp_path / "out",
        macro_args=[],
        preview=True,
        timeout_s=1,
        publish=False,
    )

    assert [(r.stem, r.status) for r in results] == [("hangs", "timeout"), ("zeta", "ok")]
    assert results[1].gif.name == "zeta-preview.gif"


def test_exit_status_reports_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pages = tmp_path / "pages"
    _fake_page(tmp_path, "alpha", "broken")
    monkeypatch.setattr(rec, "PAGES_DIR", pages)

    assert rec.main(["guide", "--output", str(tmp_path / "out"), "--headless"]) == 1
    assert rec.main(["guide", "--gif", "alpha", "--output", str(tmp_path / "out")]) == 0
    assert rec.main(["nowhere"]) == 2


@pytest.mark.parametrize("exits", [True, False])
def test_windows_stop_kills_the_process_tree_only_after_the_grace_period(
    monkeypatch: pytest.MonkeyPatch, exits: bool
) -> None:
    calls: list[list[str]] = []

    class FakeProcess:
        pid = 4321
        signals = 0

        def poll(self) -> None:
            return None

        def send_signal(self, _: int) -> None:
            self.signals += 1

        def wait(self, timeout: float | None = None) -> int:
            if timeout is not None and not exits:
                raise subprocess.TimeoutExpired("macro", timeout)
            return 1

    def fake_run(args: list[str], **_: object) -> None:
        calls.append(args)

    monkeypatch.setattr(rec, "IS_WINDOWS", True)
    monkeypatch.setattr(rec.subprocess, "run", fake_run)
    process = FakeProcess()

    rec._stop(process)

    assert process.signals == 1
    assert calls == ([] if exits else [["taskkill", "/PID", "4321", "/T", "/F"]])


def test_timed_out_macro_runs_its_cleanup(tmp_path: Path) -> None:
    macro = tmp_path / "hangs.py"
    macro.write_text(
        "import asyncio\nfrom common import cleanup_on_stop\n"
        "with cleanup_on_stop():\n"
        "    try:\n        asyncio.run(asyncio.sleep(60))\n"
        "    finally:\n        print('cleaned')\n",
        encoding="utf-8",
    )
    log = tmp_path / "hangs.log"

    started = time.monotonic()
    status = rec.run_macro([sys.executable, str(macro)], rec.macro_env(tmp_path), log, 3)

    assert time.monotonic() - started < 30

    assert status == "timeout"
    assert log.read_text(encoding="utf-8").strip() == "cleaned"


def test_stop_leaves_a_finished_process_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    class FinishedProcess:
        pid = 1

        def poll(self) -> int:
            return 0

    def unexpected(*_: object, **__: object) -> None:
        raise AssertionError("a finished macro must not be signalled")

    monkeypatch.setattr(rec.os, "killpg", unexpected, raising=False)
    monkeypatch.setattr(rec.subprocess, "run", unexpected)

    rec._stop(FinishedProcess())


@pytest.mark.parametrize(("exit_code", "status"), [(0, 0), (3, 1)])
def test_page_cleanup_runs_once_after_the_last_gif(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_code: int, status: int
) -> None:
    page = tmp_path / "pages/guide/page"
    page.mkdir(parents=True)
    for stem in ("first", "second"):
        (page / f"{stem}.py").write_text(FAKE_MACRO, encoding="utf-8")
    output = tmp_path / "out"
    (page / "_cleanup.py").write_text(
        "import sys\nfrom pathlib import Path\n"
        f"out = Path({str(output)!r})\n"
        "print(sorted(p.name for p in out.glob('*.gif')))\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(rec, "PAGES_DIR", tmp_path / "pages")

    assert rec.main(["guide/page", "--output", str(output)]) == status

    log = (output / "cleanup.log").read_text(encoding="utf-8")
    assert log.strip() == "['first.gif', 'second.gif']"

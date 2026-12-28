"""Ownership of the demo records used by the first-calibration docs GIF macros."""

import importlib
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2] / "scripts/docs_gifs"
PAGE = ROOT / "pages/user-guide/first-calibration"
MODULES = ("_journey", "_history", "demo_chip", "common")


@pytest.fixture
def journey(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[ModuleType]:
    """Import the page module as the macros do, recording into project ``mine``."""
    monkeypatch.setenv("DOCS_GIF_PROJECT_ID", "mine")
    monkeypatch.syspath_prepend(str(ROOT / "lib"))
    monkeypatch.syspath_prepend(str(PAGE))
    module = importlib.import_module("_journey")
    monkeypatch.setattr(module, "OWNED_MARKER", tmp_path / "owner.json")
    monkeypatch.setattr(module, "existing_history", lambda *_: "before")
    monkeypatch.setattr(module, "demo_flows", lambda api: [])
    monkeypatch.setattr(module, "demo_chip_exists", lambda api: False)
    monkeypatch.setattr(module, "config_dir", lambda env: tmp_path / "missing")
    yield module
    for name in MODULES:
        sys.modules.pop(name, None)


@pytest.fixture
def deleted(journey: ModuleType, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Run ``cleanup`` without a stack and return what it deletes."""
    calls: list[Any] = []
    monkeypatch.setattr(journey, "load_env", dict)
    monkeypatch.setattr(journey, "connect_admin", lambda env: None)
    monkeypatch.setattr(journey, "demo_run_open", lambda api: False)
    monkeypatch.setattr(journey, "remove_demo_records", lambda api, env: calls.append("records"))
    monkeypatch.setattr(journey, "delete_history", lambda env, *args: calls.append(args))
    return calls


def test_cleanup_keeps_the_history_found_at_the_claim(
    journey: ModuleType, deleted: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    journey.claim_demo_records(None, {})
    # A later macro of the same run must not add its own history to what is kept.
    monkeypatch.setattr(journey, "existing_history", lambda *_: "later")
    journey.claim_demo_records(None, {})

    journey.cleanup()

    assert deleted == ["records", ("mine", "demo-64q", "before")]
    assert not journey.OWNED_MARKER.exists()


def test_a_failed_history_delete_keeps_the_marker(
    journey: ModuleType, deleted: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: Any) -> None:
        raise SystemExit("docker exec failed")

    journey.claim_demo_records(None, {})
    monkeypatch.setattr(journey, "delete_history", fail)

    with pytest.raises(SystemExit, match="docker exec failed"):
        journey.cleanup()

    assert journey.owns_demo_records()


@pytest.mark.parametrize("marker", [None, {"project_id": "other", "keep": {}}])
def test_cleanup_touches_nothing_it_does_not_own(
    journey: ModuleType, deleted: list[Any], marker: dict[str, str] | None
) -> None:
    if marker is not None:
        journey.OWNED_MARKER.write_text(json.dumps(marker), encoding="utf-8")

    journey.cleanup()

    assert deleted == []


def test_an_existing_demo_chip_is_not_claimed(
    journey: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(journey, "demo_chip_exists", lambda api: True)

    with pytest.raises(SystemExit, match="Already present"):
        journey.claim_demo_records(None, {})

    assert not journey.OWNED_MARKER.exists()


def test_a_pending_cleanup_of_another_project_is_not_overwritten(journey: ModuleType) -> None:
    journey.OWNED_MARKER.write_text('{"project_id": "other", "keep": {}}', encoding="utf-8")

    with pytest.raises(SystemExit, match="DOCS_GIF_PROJECT_ID=other"):
        journey.claim_demo_records(None, {})

    assert "other" in journey.OWNED_MARKER.read_text(encoding="utf-8")

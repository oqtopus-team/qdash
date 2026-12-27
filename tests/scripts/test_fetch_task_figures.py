"""Copying documentation figures from the calibration data directory."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "fetch_task_figures.py"
FIGURE = "alice/20261226/001/fig/CheckRabi_0_0"


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    # Importing the script reads .env into the environment.
    monkeypatch.setattr("dotenv.load_dotenv", lambda *_args, **_kwargs: False)
    spec = importlib.util.spec_from_file_location("fetch_task_figures", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "MD_DIR", tmp_path / "docs")
    return module


@pytest.mark.parametrize("prefix", ["", "/app/calib_data/", "calib_data/", "{calib_dir}/"])
def test_copies_figures_from_the_given_directory(script: Any, tmp_path: Path, prefix: str) -> None:
    """Every stored form of a path names the file under --calib-dir."""
    calib_dir = tmp_path / "native"
    png, plotly_json = calib_dir / f"{FIGURE}.png", calib_dir / f"{FIGURE}.json"
    png.parent.mkdir(parents=True)
    png.write_bytes(b"png")
    plotly_json.write_text("{}")
    stored = prefix.format(calib_dir=calib_dir) + FIGURE

    copied = script._copy_from_calib_dir(
        {"CheckRabi": {"figure_path": [f"{stored}.png"], "json_figure_path": [f"{stored}.json"]}},
        calib_dir,
    )

    assert copied == {"CheckRabi": ["CheckRabi_0.png"]}
    target = tmp_path / "docs" / "CheckRabi"
    assert (target / "CheckRabi_0.png").read_bytes() == b"png"
    assert (target / "CheckRabi_0.json").read_text() == "{}"

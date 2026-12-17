"""Imports of task contract types moved to ``qdash.plugin_sdk`` name the new location."""

from __future__ import annotations

import importlib
import re
import runpy
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize("name", ["BaseTask", "PreProcessResult", "PostProcessResult", "RunResult"])
def test_from_import_of_moved_symbol_points_to_plugin_sdk(tmp_path: Path, name: str) -> None:
    # Run a real from-import: that statement is what would turn an AttributeError into a bare
    # "cannot import name" message.
    script = tmp_path / "custom_task.py"
    script.write_text(f"from qdash.workflow.calibtasks import {name}\n", encoding="utf-8")
    with pytest.raises(ImportError) as excinfo:
        runpy.run_path(str(script))

    message = str(excinfo.value)
    assert "cannot import name" not in message
    assert "QDash 1.12.0" in message
    assert f"from qdash.plugin_sdk import {name}" in message


def test_unknown_attribute_stays_attribute_error() -> None:
    calibtasks = importlib.import_module("qdash.workflow.calibtasks")

    missing = "NoSuchSymbol"

    assert not hasattr(calibtasks, missing)
    with pytest.raises(
        AttributeError,
        match=re.escape("module 'qdash.workflow.calibtasks' has no attribute 'NoSuchSymbol'"),
    ):
        getattr(calibtasks, missing)

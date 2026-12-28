"""Imports of spec v2 step classes fail with migration guidance instead of a bare ImportError."""

from __future__ import annotations

import importlib
import re
import runpy
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

MIGRATION_URL = (
    "https://oqtopus-team.github.io/qdash/developer-guide/workflow/calibration-pipeline/"
    "#migrating-from-version-2"
)

MODULES = ["qdash.calibration", "qdash.calibration.steps", "qdash.sdk.calibration"]


def _run_from_import(tmp_path: Path, module: str, name: str) -> None:
    # A real ``from ... import`` statement: it is what turns an AttributeError into a bare
    # "cannot import name" message, so a getattr call alone would not cover it.
    script = tmp_path / "saved_flow.py"
    script.write_text(f"from {module} import {name}\n", encoding="utf-8")
    runpy.run_path(str(script))


REMOVED = {
    "OneQubitCheck": 'OneQubit(step_id="one_qubit_check", tasks=[...])',
    "OneQubitFineTune": 'OneQubit(step_id="one_qubit_fine_tune", tasks=[...])',
    "CustomOneQubit": "OneQubit(tasks=[...])",
    "TwoQubitCalibration": 'TwoQubit(step_id="two_qubit_calibration", tasks=[...])',
    "CustomTwoQubit": "TwoQubit(tasks=[...])",
}


@pytest.mark.parametrize("module", MODULES)
@pytest.mark.parametrize(("name", "replacement"), REMOVED.items())
def test_from_import_of_removed_step_explains_migration(
    tmp_path: Path, module: str, name: str, replacement: str
) -> None:
    with pytest.raises(ImportError) as excinfo:
        _run_from_import(tmp_path, module, name)

    message = str(excinfo.value)
    assert "cannot import name" not in message
    assert f"{name} was removed in calibration spec v3 (QDash 1.12.0)" in message
    assert f"Use {replacement} from qdash.calibration" in message
    assert "saved flows are stored in MongoDB" in message
    assert "save it again in QDash" in message
    assert MIGRATION_URL in message


@pytest.mark.parametrize("module", MODULES)
def test_unknown_attribute_stays_attribute_error(tmp_path: Path, module: str) -> None:
    mod = importlib.import_module(module)

    missing = "NoSuchStep"

    assert not hasattr(mod, missing)
    with pytest.raises(
        AttributeError, match=re.escape(f"module '{module}' has no attribute 'NoSuchStep'")
    ):
        getattr(mod, missing)
    with pytest.raises(ImportError, match="cannot import name 'NoSuchStep'"):
        _run_from_import(tmp_path, module, "NoSuchStep")


@pytest.mark.parametrize("module", MODULES)
def test_current_steps_still_import(module: str) -> None:
    mod = importlib.import_module(module)

    assert mod.OneQubit.__name__ == "OneQubit"
    assert mod.TwoQubit.__name__ == "TwoQubit"

"""Load a saved flow the way the worker does: through its MongoDB pull step."""

from __future__ import annotations

import importlib.util
import tempfile
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from qdash.workflow.user_flow_storage import pull_user_flow

if TYPE_CHECKING:
    from types import ModuleType


def load_saved_flow_module(project_id: str, name: str) -> ModuleType:
    """Materialize a saved flow's stored source in a fresh directory and import it.

    The directory stands in for the flow run's working directory on the worker; it is
    removed once the module is imported.
    """
    with tempfile.TemporaryDirectory() as workdir, pytest.MonkeyPatch.context() as worker:
        worker.chdir(workdir)
        directory = Path(pull_user_flow(project_id, name)["directory"])
        spec = importlib.util.spec_from_file_location(
            f"user_flow_{uuid.uuid4().hex}", directory / f"{name}.py"
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module

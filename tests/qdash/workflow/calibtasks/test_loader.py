"""A custom backend runs its tasks without importing qubex."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import threading
import types
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from qdash.workflow.calibtasks import ensure_backend_tasks_loaded, extensions, loader
from qdash.workflow.calibtasks.base import BaseTask
from qdash.workflow.calibtasks.extensions import EXTENSION_PACKAGE_PREFIX

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

REPO_ROOT = Path(__file__).resolve().parents[4]

_CUSTOM_TASK = textwrap.dedent(
    """
    from qdash.workflow.calibtasks.base import BaseTask
    from qdash.workflow.calibtasks.results import PostProcessResult, PreProcessResult, RunResult


    class LabProbe(BaseTask):
        \"\"\"A task for a lab-owned backend.\"\"\"

        name = "LabProbe"
        backend = "custom_backend"
        task_type = "qubit"

        def preprocess(self, backend, qid):
            return PreProcessResult(input_parameters={})

        def postprocess(self, backend, execution_id, run_result, qid):
            return PostProcessResult(output_parameters={})

        def run(self, backend, qid):
            return RunResult(raw_result=None)

        def batch_run(self, backend, qids):
            return RunResult(raw_result=None)
    """
)

# A None entry in sys.modules makes every later `import qubex` raise ImportError.
_SCRIPT = textwrap.dedent(
    """
    import json
    import sys

    sys.modules["qubex"] = None
    sys.modules["qxcore"] = None

    import qdash.workflow.calibtasks.raw_data
    from qdash.workflow.calibtasks import ensure_backend_tasks_loaded, generate_task_instances
    from qdash.workflow.calibtasks.active_protocols import is_mux_task

    ensure_backend_tasks_loaded("custom_backend")
    instances = generate_task_instances(["LabProbe"], {"LabProbe": {}}, "custom_backend")
    print(json.dumps({
        "task": type(instances["LabProbe"]).__name__,
        "mux": is_mux_task("LabProbe", "custom_backend"),
        "loaded": sorted(
            name for name in sys.modules
            if name.startswith(("qdash.workflow.calibtasks.qubex", "qdash.workflow.calibtasks.fake"))
        ),
    }))
    """
)


def test_custom_backend_tasks_load_without_qubex(tmp_path: Path) -> None:
    task_file = tmp_path / "custom_backend" / "lab_probe.py"
    task_file.parent.mkdir(parents=True)
    task_file.write_text(_CUSTOM_TASK)
    # A qubex directory in the same root must not load for another backend.
    qubex_file = tmp_path / "qubex" / "needs_qubex.py"
    qubex_file.parent.mkdir(parents=True)
    qubex_file.write_text("import qubex\n")
    env = {**os.environ, "CALIB_TASKS_EXTRA_PATHS": str(tmp_path)}

    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _SCRIPT],
        capture_output=True,
        check=False,
        cwd=REPO_ROOT,
        env=env,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert "needs_qubex" not in result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {
        "task": "LabProbe",
        "mux": False,
        "loaded": [],
    }


_GATE_MODULE = "_qdash_test_loader_gate"
# Long enough that a thread the lock does not hold back finishes well within it.
_BLOCKED_JOIN_SECONDS = 0.5


def _gated_task(task_name: str, backend: str, *, fail: bool = False) -> str:
    """Return a task module that pauses its import until the test opens the gate."""
    tail = "raise RuntimeError('broken custom task')\n" if fail else ""
    return (
        textwrap.dedent(
            f"""
            from {_GATE_MODULE} import entered, release
            from qdash.workflow.calibtasks.base import BaseTask


            class {task_name}(BaseTask):
                name = "{task_name}"
                backend = "{backend}"
                task_type = "qubit"


            entered.set()
            assert release.wait(10), "the test never opened the gate"
            """
        )
        + tail
    )


@pytest.fixture
def gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[types.SimpleNamespace]:
    """Share import-pausing events with custom task modules and restore loader state."""
    namespace = types.SimpleNamespace(entered=threading.Event(), release=threading.Event())
    module = types.ModuleType(_GATE_MODULE)
    vars(module).update(entered=namespace.entered, release=namespace.release)
    snapshot = {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}
    monkeypatch.setitem(sys.modules, _GATE_MODULE, module)
    monkeypatch.setattr(loader, "_loaded_backends", set())
    monkeypatch.setattr(extensions, "_failed_modules", set())
    monkeypatch.setenv("CALIB_TASKS_EXTRA_PATHS", str(tmp_path))
    yield namespace
    namespace.release.set()
    BaseTask.registry.clear()
    BaseTask.registry.update(snapshot)
    for name in [name for name in sys.modules if name.startswith(EXTENSION_PACKAGE_PREFIX)]:
        del sys.modules[name]


def _start(target: Callable[..., object], *args: object) -> threading.Thread:
    thread = threading.Thread(target=target, args=args, daemon=True)
    thread.start()
    return thread


def test_concurrent_first_load_waits_for_the_registration(
    tmp_path: Path, gate: types.SimpleNamespace
) -> None:
    task_file = tmp_path / "custom_backend" / "slow.py"
    task_file.parent.mkdir(parents=True)
    task_file.write_text(_gated_task("SlowProbe", "custom_backend"))
    seen: list[bool] = []

    def second_caller() -> None:
        ensure_backend_tasks_loaded("custom_backend")
        seen.append("SlowProbe" in BaseTask.registry.get("custom_backend", {}))

    first = _start(ensure_backend_tasks_loaded, "custom_backend")
    assert gate.entered.wait(10)
    second = _start(second_caller)
    second.join(_BLOCKED_JOIN_SECONDS)

    assert second.is_alive(), "the second caller returned while the first was still importing"
    gate.release.set()
    first.join(10)
    second.join(10)
    assert seen == [True]


def test_failed_load_of_one_backend_keeps_another_backends_tasks(
    tmp_path: Path, gate: types.SimpleNamespace
) -> None:
    broken = tmp_path / "backend_b" / "broken.py"
    broken.parent.mkdir(parents=True)
    broken.write_text(_gated_task("BrokenProbe", "backend_b", fail=True))
    healthy = tmp_path / "backend_a" / "healthy.py"
    healthy.parent.mkdir(parents=True)
    healthy.write_text(
        textwrap.dedent(
            """
            from qdash.workflow.calibtasks.base import BaseTask


            class HealthyProbe(BaseTask):
                name = "HealthyProbe"
                backend = "backend_a"
                task_type = "qubit"
            """
        )
    )

    failing = _start(ensure_backend_tasks_loaded, "backend_b")
    assert gate.entered.wait(10)
    succeeding = _start(ensure_backend_tasks_loaded, "backend_a")
    succeeding.join(_BLOCKED_JOIN_SECONDS)

    assert succeeding.is_alive(), "backend_a loaded while backend_b's import could still roll back"
    gate.release.set()
    failing.join(10)
    succeeding.join(10)
    assert "HealthyProbe" in BaseTask.registry.get("backend_a", {})
    assert "BrokenProbe" not in BaseTask.registry.get("backend_b", {})

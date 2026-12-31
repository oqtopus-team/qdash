"""A custom backend runs through the workflow core on `BaseBackend` and its capabilities.

The backends here have no ``wiring.yaml``, no ``qubex-config`` checkout and a MUX
layout Qubex would reject, so any Qubex-specific path in the engine, the runtime
or the run settings would fail them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import MagicMock

import pytest
from typing_extensions import override

from qdash.common.mux_mapping import MuxMapping, MuxMappingError
from qdash.datamodel.calibration_spec import CalibrationSpec
from qdash.plugin_sdk import (
    BackendCapability,
    BaseBackend,
    BaseTask,
    BatchRunner,
    ConfigSyncCapability,
    MuxMappingProtocol,
    ParameterExportCapability,
    RunResult,
    SessionModeCapability,
    WiringCapability,
)
from qdash.workflow.backends import registry
from qdash.workflow.backends.adapters import (
    backend_config_sync,
    resolve_backend_class_capability,
)
from qdash.workflow.backends.registry import backend_class, register_backend
from qdash.workflow.service._internal.execution.v2_service_runner import run_spec_steps
from qdash.workflow.service._internal.spec_builder import build_steps
from qdash_qubex.backend import QubexBackend
from qdash_qubex.config.paths import get_qubex_paths, qubex_wiring_path

if TYPE_CHECKING:
    from pathlib import Path

LIFECYCLE = "qdash.workflow.service._internal.runtime.execution_lifecycle"
TOPOLOGY = "qdash.workflow.service._internal.runtime.topology"
V2_RUNNER = "qdash.workflow.service._internal.execution.v2_service_runner"
RABI_SPEC = CalibrationSpec.model_validate(
    {
        "spec_version": 3,
        "targets": {"qids": ["0"]},
        "steps": [{"type": "OneQubit", "tasks": [{"name": "CheckRabi"}]}],
    }
)

# Qubex drives MUX N as qubits 4N..4N+3; these pairs are fine for the lab backend.
PAIRED_LAYOUT = {0: [0, 2], 1: [1, 3]}


class _Session(BaseBackend):
    """Backend instance methods the tests never call."""

    def __init__(self, config: Any) -> None:
        self.config = config

    @override
    def connect(self) -> None:
        raise AssertionError("the tests never connect")

    @override
    def disconnect(self) -> None:
        pass

    @property
    def is_connected(self) -> bool:
        return False

    @override
    def version(self) -> str:
        return "0"

    def get_instance(self) -> object:
        return None


class LabBackend(_Session):
    """A backend with every hook left at its default."""

    name = "lab"


@dataclass(frozen=True)
class PairedWiring(WiringCapability):
    """Drives only MUXes of exactly two qubits."""

    requires_mux_mapping: bool = True

    @override
    def validate_mux_mapping(self, mapping: MuxMappingProtocol) -> None:
        odd = [mux for mux in mapping.mux_ids if len(mapping.qids_of(mux)) != 2]
        if odd:
            raise MuxMappingError(f"paired_lab drives two qubits per MUX, not MUXes {odd}")


class PairedLabBackend(_Session):
    """A backend that only drives MUXes of exactly two qubits."""

    name = "paired_lab"
    capabilities: ClassVar[tuple[BackendCapability, ...]] = (PairedWiring(),)


@dataclass(frozen=True)
class UnsyncedConfig(ConfigSyncCapability):
    """A config checkout the backend keeps but does not sync."""

    supports_sync: bool = False

    @property
    @override
    def config_root(self) -> Path:
        return get_qubex_paths().config_base


class UnsyncedLabBackend(_Session):
    """A backend that keeps a config checkout but opts out of GitHub sync."""

    name = "unsynced_lab"
    capabilities: ClassVar[tuple[BackendCapability, ...]] = (UnsyncedConfig(),)


def make_lab(config: Any) -> BaseBackend:
    return LabBackend(config)


@pytest.fixture(autouse=True)
def lab_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "_registered", {})
    register_backend("lab", LabBackend)
    register_backend("paired_lab", PairedLabBackend)
    register_backend("lab_factory", make_lab)
    register_backend("unsynced_lab", UnsyncedLabBackend)


def test_a_backend_without_capabilities_has_no_qubex_files() -> None:
    for capability_type in (
        WiringCapability,
        ConfigSyncCapability,
        ParameterExportCapability,
        SessionModeCapability,
    ):
        assert resolve_backend_class_capability(LabBackend, capability_type) is None
    assert backend_config_sync(LabBackend) is None


def test_capability_defaults_describe_a_backend_without_qubex_files() -> None:
    mapping = MuxMapping.from_groups(PAIRED_LAYOUT)
    wiring = WiringCapability()
    config_sync = ConfigSyncCapability()
    session_mode = SessionModeCapability()

    assert wiring.requires_mux_mapping is False
    assert wiring.validate_mux_mapping(mapping) is None
    assert wiring.wiring_config_path("chip-1") is None
    assert wiring.resource_wiring_path("chip-1") is None
    assert config_sync.config_root is None
    assert config_sync.synced_config_root() is None
    assert session_mode.default_mode is None
    assert session_mode.task_mode("CheckEFChevron") is None


def test_qubex_backend_declares_its_files_layout_and_modes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QUBEX_CONFIGURATION_MODE", "ge-ef-cr")
    wiring = resolve_backend_class_capability(QubexBackend, WiringCapability)
    config_sync = resolve_backend_class_capability(QubexBackend, ConfigSyncCapability)
    session_mode = resolve_backend_class_capability(QubexBackend, SessionModeCapability)
    assert wiring is not None
    assert config_sync is not None
    assert session_mode is not None

    assert wiring.requires_mux_mapping is True
    with pytest.raises(MuxMappingError, match="not supported by the Qubex backend"):
        wiring.validate_mux_mapping(MuxMapping.from_groups(PAIRED_LAYOUT))
    assert wiring.wiring_config_path("chip-1") == get_qubex_paths().wiring_yaml("chip-1")
    assert wiring.resource_wiring_path("chip-1") == qubex_wiring_path("chip-1")
    assert config_sync.config_root == get_qubex_paths().config_base
    assert backend_config_sync(QubexBackend) is config_sync
    # Only an instance writes params files, so the class offers no parameter export.
    assert resolve_backend_class_capability(QubexBackend, ParameterExportCapability) is None
    assert session_mode.default_mode == "ge-ef-cr"
    assert session_mode.task_mode("CheckFHChevron") == "ge-ef-fh"
    assert session_mode.task_mode("CheckRabi") is None


def test_backend_class_resolves_classes_factories_and_unknown_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert backend_class("lab") is LabBackend
    assert backend_class("qubex") is QubexBackend
    # A factory or an unknown name keeps the default hooks; building still validates.
    assert backend_class("lab_factory") is BaseBackend
    assert backend_class("not_configured") is BaseBackend
    monkeypatch.setenv("DEFAULT_BACKEND", "paired_lab")
    assert backend_class() is PairedLabBackend


def test_execution_config_leaves_the_layout_to_the_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash.workflow.engine.config import ExecutionConfig

    monkeypatch.setenv("QUBEX_CONFIGURATION_MODE", "ge-ef-cr")
    config = ExecutionConfig(
        username="alice",
        chip_id="chip-1",
        qids=["0"],
        execution_id="20240101-001",
        project_id="project-1",
        backend_name="lab",
    )

    assert config.configuration_mode is None
    assert config.backend_options == {}


def _runtime(
    monkeypatch: pytest.MonkeyPatch, backend_name: str, mapping: MuxMapping
) -> tuple[Any, MagicMock]:
    """An owner runtime whose chip topology resolves to ``mapping``, and its runner mock."""
    from qdash.workflow.service._internal.runtime import CalibrationRuntime, RuntimeRepositories
    from qdash.workflow.service._internal.settings import GitHubPolicy, RuntimeSettings

    lock_repo = MagicMock()
    lock_repo.try_lock.return_value = True
    runner = MagicMock()
    monkeypatch.setattr(f"{LIFECYCLE}.ExecutionRunner", runner)
    monkeypatch.setattr(f"{LIFECYCLE}.GitHubIntegration", MagicMock())
    monkeypatch.setattr(f"{TOPOLOGY}.resolve_chip_mux_mapping", lambda project_id, chip_id: mapping)
    runtime = CalibrationRuntime(
        RuntimeSettings(
            username="alice",
            chip_id="chip-1",
            project_id="project-1",
            backend_name=backend_name,
            github=GitHubPolicy.disabled(),
        ),
        repositories=RuntimeRepositories(lock_repo=lock_repo),
    )
    runtime.execution_id = "20240101-001"
    return runtime, runner


def test_runtime_runs_a_custom_backend_on_a_layout_qubex_rejects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QUBEX_CONFIGURATION_MODE", "ge-ef-cr")
    mapping = MuxMapping.from_groups(PAIRED_LAYOUT)
    runtime, runner = _runtime(monkeypatch, "paired_lab", mapping)

    runtime.initialize(["0"])

    config = runner.call_args.kwargs["config"]
    assert config.mux_mapping is mapping
    # The Qubex environment default does not leak into another backend's session.
    assert config.configuration_mode is None
    assert runtime.worker_spec().settings.configuration_mode is None


def test_runtime_applies_the_custom_mux_check_before_locking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime, runner = _runtime(monkeypatch, "paired_lab", MuxMapping.from_groups({0: [0, 1, 2]}))

    with pytest.raises(MuxMappingError, match="two qubits per MUX"):
        runtime.initialize(["0"])

    runtime._reservation.lock_repo.try_lock.assert_not_called()
    runner.assert_not_called()


def test_pipeline_applies_the_custom_mux_check_before_reserving(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qdash.workflow.service.targets import QubitTargets

    runtime, runner = _runtime(monkeypatch, "paired_lab", MuxMapping.from_groups({0: [0, 1, 2]}))
    monkeypatch.setattr(f"{LIFECYCLE}.get_run_logger", MagicMock())
    monkeypatch.setattr(f"{V2_RUNNER}.get_run_logger", MagicMock())

    with pytest.raises(MuxMappingError, match="two qubits per MUX"):
        run_spec_steps(runtime, RABI_SPEC, QubitTargets(["0"]), build_steps(RABI_SPEC))

    runtime._reservation.lock_repo.try_lock.assert_not_called()
    runner.assert_not_called()


def test_github_sync_follows_the_backend_capability(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash.common.config.loader import ConfigLoader
    from qdash.workflow.service._internal.settings import GitHubPolicy

    monkeypatch.setattr(ConfigLoader, "load_workflow", lambda: {"github": {"enabled": True}})

    assert GitHubPolicy.from_deployment("lab") == GitHubPolicy.disabled()
    assert GitHubPolicy.from_deployment("qubex") == GitHubPolicy.pull_and_push()


def test_github_integration_skips_a_backend_without_a_config_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qdash.workflow.service.github import ConfigFileType, GitHubIntegration, GitHubPushConfig

    monkeypatch.setattr("qdash.workflow.service.github.get_run_logger", MagicMock())
    monkeypatch.setattr("qdash.workflow.service.github.ConfigLoader.load_workflow", dict)
    integration = GitHubIntegration("alice", "chip-1", "20240101-001", backend_name="lab")
    push = GitHubPushConfig(enabled=True, file_types=[ConfigFileType.CALIB_NOTE])

    assert integration.pull_config() is None
    assert integration.push_files(push) == {}


def test_single_task_layout_comes_from_the_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash.workflow.service._internal import runs

    seen: list[str | None] = []

    class Runtime:
        def __init__(self, settings: Any, **_: Any) -> None:
            seen.append(settings.configuration_mode)

        def owned_execution(self, qids: list[str]) -> Any:
            return MagicMock()

        def execute_task(self, name: str, qid: str, **_: Any) -> dict[str, Any]:
            return {}

    from qdash.workflow.service._internal.settings import RuntimeSettings

    monkeypatch.setattr(runs, "CalibrationRuntime", Runtime)
    for backend_name in ("lab", "qubex"):
        runs.run_single_task(
            RuntimeSettings(
                username="alice", chip_id="chip-1", project_id="p", backend_name=backend_name
            ),
            qid="0",
            task_name="CheckEFChevron",
            reconfigure=False,
            update_calibration_parameters=False,
        )

    assert seen == [None, "ge-ef-cr"]


class _StubBatchTask(BaseTask):
    """A task base without a ``batch_runner``, so it supports only single runs."""

    backend = "lab"
    name = ""  # unregistered intermediate base


class _NoopBatchRunner(BatchRunner):
    @override
    def run(self, backend: Any, qids: list[str]) -> RunResult:
        return RunResult(raw_result=None)


class _BatchTask(_StubBatchTask):
    @property
    @override
    def batch_runner(self) -> BatchRunner | None:
        return _NoopBatchRunner()


def test_batch_capability_is_read_from_the_task(monkeypatch: pytest.MonkeyPatch) -> None:
    from qdash.workflow.calibtasks import loader
    from qdash.workflow.service._internal.execution.one_qubit_stage_runner import (
        batch_capable_tasks,
    )

    monkeypatch.setitem(loader._published, "lab", {"Single": _StubBatchTask, "Batch": _BatchTask})

    assert BaseTask.supports_batch_run() is False
    assert batch_capable_tasks("lab") == {"Single": False, "Batch": True}


def test_pipeline_resolves_targets_through_the_runtime_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qdash.workflow.service.targets import QubitTargets

    seen: list[str | None] = []

    class RecordingTargets(QubitTargets):
        @override
        def to_qids(
            self,
            chip_id: str,
            *,
            mux_mapping: MuxMapping | None = None,
            backend_name: str | None = None,
        ) -> list[str]:
            seen.append(backend_name)
            raise RuntimeError("stop after target resolution")

    runtime, _ = _runtime(monkeypatch, "lab", MuxMapping.from_groups(PAIRED_LAYOUT))
    monkeypatch.setattr(f"{LIFECYCLE}.get_run_logger", MagicMock())
    monkeypatch.setattr(f"{V2_RUNNER}.get_run_logger", MagicMock())

    with pytest.raises(RuntimeError, match="stop after target resolution"):
        run_spec_steps(runtime, RABI_SPEC, RecordingTargets(["0"]), build_steps(RABI_SPEC))

    assert seen == ["lab"]


def test_a_checkout_without_config_sync_skips_every_sync_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qdash.common.config.loader import ConfigLoader
    from qdash.workflow.service._internal import github_tasks
    from qdash.workflow.service._internal.settings import GitHubPolicy
    from qdash.workflow.service.github import ConfigFileType, GitHubIntegration, GitHubPushConfig

    monkeypatch.setattr(ConfigLoader, "load_workflow", lambda: {"github": {"enabled": True}})
    monkeypatch.setattr("qdash.workflow.service.github.get_run_logger", MagicMock())
    pull_task = github_tasks.pull_github
    pull = MagicMock()
    monkeypatch.setattr(github_tasks, "pull_github", pull)
    push = MagicMock()
    monkeypatch.setattr(github_tasks, "push_github", push)
    monkeypatch.setattr(github_tasks, "push_github_batch", push)
    integration = GitHubIntegration("alice", "chip-1", "20240101-001", backend_name="unsynced_lab")
    push_config = GitHubPushConfig(
        enabled=True, file_types=[ConfigFileType.CALIB_NOTE, ConfigFileType.ALL_PARAMS]
    )

    assert backend_config_sync(UnsyncedLabBackend) is None
    assert GitHubPolicy.from_deployment("unsynced_lab") == GitHubPolicy.disabled()
    assert integration.pull_config() is None
    assert integration.push_files(push_config) == {}
    pull.assert_not_called()
    push.assert_not_called()

    # The GitHub tasks' default checkout follows the same rule for the default backend.
    monkeypatch.setenv("DEFAULT_BACKEND", "unsynced_lab")
    assert github_tasks.synced_config_root() is None
    with pytest.raises(RuntimeError, match="does not sync configuration"):
        pull_task()
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
    assert github_tasks.synced_config_root() == get_qubex_paths().config_base

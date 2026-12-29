"""The manifest ``sdk_api_version`` field and the structural types of backend hooks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    PLUGIN_SDK_API_VERSION,
    BackendCapability,
    BackendManifest,
    BaseBackend,
    ConfigSyncCapability,
    ExecutionConfigProtocol,
    MuxLayoutSpec,
    MuxMappingProtocol,
    ParameterExportCapability,
    ParamsApplyRecord,
    ParamsFieldUndo,
    ParamsFileUndo,
    ParamsRollbackResult,
    ParamsUpdater,
    PluginCompatibilityError,
    TaskDescriptorProtocol,
    VerifiedParamsUpdater,
    WiringCapability,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


@dataclass(frozen=True)
class _Mapping:
    groups: Mapping[int, tuple[str, ...]]
    source: str = "explicit"
    unbounded: bool = False
    standalone_qids: tuple[str, ...] = ()

    @property
    def mux_ids(self) -> list[int]:
        return sorted(self.groups)

    def qids_of(self, mux_id: int) -> tuple[str, ...]:
        return self.groups.get(mux_id, ())

    def mux_of(self, qid: str | int) -> int:
        return next(mux_id for mux_id, qids in self.groups.items() if str(qid) in qids)

    def find_mux(self, qid: str | int) -> int | None:
        return None

    def slot_of(self, qid: str | int) -> int:
        return 0

    def check_mux_ids(self, mux_ids: Iterable[Any]) -> list[int]:
        return [int(mux_id) for mux_id in mux_ids]

    def label(self) -> str:
        return "the test mapping"


@dataclass
class _Config:
    username: str = "alice"
    chip_id: str = "chip-1"
    calib_data_path: str = "/data/chip-1/exec-1"
    execution_id: str = "exec-1"
    project_id: str | None = "project-1"
    shared_data_dir: str = "/data/chip-1/shared"


@dataclass(frozen=True)
class _Task:
    backend: str


@dataclass
class _MemoryParamsUpdater:
    """A ``VerifiedParamsUpdater`` that keeps one params file per parameter name in memory."""

    files: dict[str, dict[str, Any]] = field(default_factory=dict)

    def target_files(self, output_parameters: dict[str, Any]) -> set[str]:
        return {f"{name}.yaml" for name in output_parameters}

    def update(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        return self.apply(qid, output_parameters, ParamsApplyRecord())

    def apply(
        self, qid: str, output_parameters: dict[str, Any], record: ParamsApplyRecord
    ) -> set[str]:
        for name, value in output_parameters.items():
            file_name = f"{name}.yaml"
            data = self.files.get(file_name)
            undo = record.files.setdefault(
                file_name,
                ParamsFileUndo(existed=data is not None, previous_data=dict(data or {})),
            )
            data = self.files.setdefault(file_name, {})
            undo.fields[qid] = ParamsFieldUndo(
                had_value=qid in data, previous=data.get(qid), written=value
            )
            data[qid] = value
        return set(record.files)

    def rollback(self, record: ParamsApplyRecord) -> ParamsRollbackResult:
        restored: list[str] = []
        removed: list[str] = []
        for file_name, undo in record.files.items():
            if not undo.existed:
                self.files.pop(file_name, None)
                removed.append(file_name)
                continue
            self.files[file_name] = dict(undo.previous_data)
            restored.append(file_name)
        return ParamsRollbackResult(restored=tuple(restored), removed_files=tuple(removed))

    def verify(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        return {
            f"{name}.yaml"
            for name, value in output_parameters.items()
            if self.files.get(f"{name}.yaml", {}).get(qid) == value
        }


class _MinimalParamsUpdater:
    """Exports parameters without being able to verify or undo a write."""

    def update(self, qid: str, output_parameters: dict[str, Any]) -> set[str]:
        return {f"{name}.yaml" for name in output_parameters}


@dataclass(frozen=True)
class _PairedWiring(WiringCapability):
    """Drives MUXes of exactly two qubits."""

    @override
    def validate_mux_mapping(self, mapping: MuxMappingProtocol) -> None:
        odd = [mux for mux in mapping.mux_ids if len(mapping.qids_of(mux)) != 2]
        if odd:
            raise ValueError(f"{mapping.label()} has MUXes {odd} without two qubits")


@dataclass(frozen=True)
class _MemoryParams(ParameterExportCapability):
    """Params kept in memory and never synced."""

    updater: ParamsUpdater

    @override
    def create_params_updater(self, chip_id: str | None = None) -> ParamsUpdater | None:
        return self.updater


class _PairedBackend(BaseBackend):
    """Drives MUXes of exactly two qubits and keeps its params in memory."""

    name = "paired"
    supported_task_backends: ClassVar[tuple[str, ...]] = ("paired", "shared")
    sdk_api_version: ClassVar[str | None] = PLUGIN_SDK_API_VERSION
    capabilities: ClassVar[tuple[BackendCapability, ...]] = (_PairedWiring(),)

    def __init__(self) -> None:
        self.prepared: list[tuple[str, str, str | None]] = []
        self.updater = _MemoryParamsUpdater()

    @override
    def connect(self) -> None:
        pass

    @override
    def disconnect(self) -> None:
        pass

    @property
    def is_connected(self) -> bool:
        return False

    @override
    def version(self) -> str:
        return "paired-1"

    def get_instance(self) -> object:
        return object()

    @override
    def prepare_for_execution(self, config: ExecutionConfigProtocol, task_manager_id: str) -> None:
        self.prepared.append((config.chip_id, config.execution_id, config.project_id))

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        return (*self.capabilities, _MemoryParams(self.updater))


def test_manifest_accepts_a_semver_sdk_api_version() -> None:
    assert BackendManifest(name="my_lab").sdk_api_version is None
    assert (
        BackendManifest(name="my_lab", sdk_api_version=PLUGIN_SDK_API_VERSION).sdk_api_version
        == PLUGIN_SDK_API_VERSION
    )


def test_manifest_constructs_with_a_version_the_host_may_reject() -> None:
    # Compatibility is the loader's decision, so a well-formed future version constructs.
    assert BackendManifest(name="my_lab", sdk_api_version="99.0.0").sdk_api_version == "99.0.0"


@pytest.mark.parametrize("version", ["1.0", "v1.0.0", "1.0.0-rc.1", " 1.0.0", ""])
def test_manifest_rejects_a_malformed_sdk_api_version(version: str) -> None:
    with pytest.raises(PluginCompatibilityError, match=r"expected 'MAJOR\.MINOR\.PATCH'"):
        BackendManifest(name="my_lab", sdk_api_version=version)


def test_backend_declares_no_sdk_api_version_by_default() -> None:
    assert BaseBackend.sdk_api_version is None
    assert _PairedBackend.sdk_api_version == PLUGIN_SDK_API_VERSION


def test_manifest_validator_receives_a_mux_mapping_protocol() -> None:
    seen: list[MuxMappingProtocol] = []

    def validator(mapping: MuxMappingProtocol) -> list[str]:
        seen.append(mapping)
        return [f"MUX {mux} is empty" for mux in mapping.mux_ids if not mapping.qids_of(mux)]

    mapping = _Mapping(groups={0: ("0", "1"), 1: ()})
    manifest = BackendManifest(name="my_lab", capabilities=(MuxLayoutSpec(validator=validator),))

    assert manifest.validate_mux_mapping(mapping) == ["MUX 1 is empty"]
    assert seen == [mapping]


def test_backend_validates_a_mux_mapping_protocol() -> None:
    wiring = _PairedBackend().get_capability(WiringCapability)
    assert wiring is not None

    wiring.validate_mux_mapping(_Mapping(groups={0: ("0", "1")}))
    with pytest.raises(ValueError, match=r"the test mapping has MUXes \[1\]"):
        wiring.validate_mux_mapping(_Mapping(groups={0: ("0", "1"), 1: ("2",)}))
    WiringCapability().validate_mux_mapping(_Mapping(groups={1: ("2",)}))


def test_backend_prepares_from_an_execution_config_protocol() -> None:
    backend = _PairedBackend()

    backend.prepare_for_execution(_Config(), "tm-1")

    assert backend.prepared == [("chip-1", "exec-1", "project-1")]


def test_backend_accepts_tasks_by_their_backend() -> None:
    backend = _PairedBackend()
    tasks: list[TaskDescriptorProtocol] = [_Task("paired"), _Task("shared"), _Task("other")]

    assert [backend.accepts_task(task) for task in tasks] == [True, True, False]


def test_backend_returns_a_params_updater_that_rolls_back() -> None:
    backend = _PairedBackend()
    params = backend.get_capability(ParameterExportCapability)
    assert params is not None
    assert backend.get_capability(ConfigSyncCapability) is None
    updater = params.create_params_updater("chip-1")
    assert isinstance(updater, VerifiedParamsUpdater)
    record = ParamsApplyRecord()

    written = updater.apply("0", {"qubit_frequency": 7.5}, record)

    assert written == {"qubit_frequency.yaml"}
    assert updater.verify("0", {"qubit_frequency": 7.5}) == written
    assert record.files["qubit_frequency.yaml"].fields["0"].written == 7.5
    result = updater.rollback(record)
    assert result.removed_files == ("qubit_frequency.yaml",)
    assert updater.verify("0", {"qubit_frequency": 7.5}) == set()


def test_a_params_updater_needs_only_update() -> None:
    updater: ParamsUpdater = _MinimalParamsUpdater()

    assert isinstance(updater, ParamsUpdater)
    assert not isinstance(updater, VerifiedParamsUpdater)
    assert _MemoryParams(updater).create_params_updater("chip-1") is updater
    assert updater.update("0", {"t1": 42.0}) == {"t1.yaml"}


@pytest.mark.parametrize("missing", ["target_files", "apply", "rollback", "verify"])
def test_verified_changes_need_every_operation(missing: str) -> None:
    operations = {"update", "target_files", "apply", "rollback", "verify"} - {missing}
    partial = type("Partial", (), dict.fromkeys(operations, lambda self: None))()

    assert isinstance(partial, ParamsUpdater)
    assert not isinstance(partial, VerifiedParamsUpdater)
    assert isinstance(_MemoryParamsUpdater(), VerifiedParamsUpdater)

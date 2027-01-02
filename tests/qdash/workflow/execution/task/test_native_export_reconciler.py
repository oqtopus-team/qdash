"""Retrying a native export from the calibration database, without measuring again."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from ruamel.yaml import YAML

from qdash.datamodel.task import (
    NativeExportParameterOutcome,
    NativeExportRecord,
    NativeExportStatus,
    QubitTaskModel,
)
from qdash.plugin_sdk import ParameterExportCapability
from qdash.repository.calibration_state import CalibrationWriteOptions
from qdash.workflow.execution.task.results.native_export_reconciler import (
    NativeExportReconciler,
    ReconcileExportOutcome,
)
from qdash_qubex.config.params_updater import YamlParamsUpdater
from tests.qdash.workflow.execution.task.export_fakes import (
    TARGET,
    MinimalUpdater,
    TaskResults,
    VerifiedUpdater,
    calibration_store,
    publish,
    published_result,
)

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.plugin_sdk import ParamsUpdater
    from qdash.repository.calibration_state import InMemoryCalibrationStateStore

S = NativeExportStatus


def _reconcile(
    store: InMemoryCalibrationStateStore,
    result: QubitTaskModel,
    updater: ParamsUpdater,
    **options: Any,
) -> ReconcileExportOutcome:
    return NativeExportReconciler(store).reconcile_task_result(result, updater=updater, **options)


def _statuses(record: NativeExportRecord) -> dict[str, NativeExportStatus]:
    return {item.parameter_name: item.status for item in record.parameter_outcomes}


@pytest.mark.parametrize("status", [S.PENDING, S.FAILED, S.PARTIAL, S.UNKNOWN])
def test_retry_exports_the_stored_values_and_persists_the_record(
    status: NativeExportStatus,
) -> None:
    store = calibration_store()
    result = published_result(
        store, {"a": 5.0, "b": 6.0}, status=status, attempts=1, error="earlier"
    )
    repo = TaskResults(result)
    updater = VerifiedUpdater()

    outcome = NativeExportReconciler(store, task_result_repo=repo).reconcile_task_result(
        result, updater=updater
    )

    assert outcome.previous_status == status
    assert outcome.wrote_backend is True
    assert outcome.exported_parameters == ("a", "b")
    assert outcome.record.status == S.COMPLETED
    assert outcome.record.verified is True
    assert outcome.record.attempts == 2
    assert outcome.record.error is None
    assert repo.stored() == outcome.record
    assert updater.native == {"a": 5.0, "b": 6.0}


def test_values_the_backend_already_holds_are_not_written_again() -> None:
    store = calibration_store()
    updater = VerifiedUpdater()
    updater.native = {"a": 5.0}

    outcome = _reconcile(store, published_result(store, {"a": 5.0}, attempts=1), updater)

    assert outcome.wrote_backend is False
    assert updater.writes == []
    assert outcome.record.status == S.COMPLETED
    assert outcome.record.verified is True
    assert outcome.record.verified_files == ["a.yaml"]
    assert outcome.record.attempts == 1


@pytest.mark.parametrize("newer", [7.0, 5.0], ids=["new-value", "same-value"])
def test_a_newer_publication_is_never_overwritten(newer: float) -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0})
    publish(store, "t2", {"a": newer})
    updater = VerifiedUpdater()
    # The newer task already exported its value.
    updater.native = {"a": newer}

    outcome = _reconcile(store, result, updater)

    assert updater.writes == []
    assert updater.native == {"a": newer}
    assert outcome.wrote_backend is False
    assert outcome.superseded_parameters == ("a",)
    assert outcome.record.status == S.SUPERSEDED
    assert _statuses(outcome.record) == {"a": S.SUPERSEDED}


def test_a_manual_edit_supersedes_the_published_value() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0})
    # A manual edit merges into the stored parameter and keeps its producer.
    store.apply_parameters(
        TARGET, {"a": {"value": 7.0}}, CalibrationWriteOptions(username="bob", source="manual")
    )

    outcome = _reconcile(store, result, VerifiedUpdater())

    assert outcome.record.status == S.SUPERSEDED


def test_only_current_parameters_are_exported() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0, "b": 6.0})
    publish(store, "t2", {"b": 8.0})
    updater = VerifiedUpdater()
    updater.native = {"b": 8.0}

    outcome = _reconcile(store, result, updater)

    assert updater.writes == [{"a": 5.0}]
    assert updater.native == {"a": 5.0, "b": 8.0}
    assert outcome.exported_parameters == ("a",)
    assert outcome.superseded_parameters == ("b",)
    assert outcome.record.status == S.PARTIAL
    assert _statuses(outcome.record) == {"a": S.COMPLETED, "b": S.SUPERSEDED}


def test_deleted_parameters_and_targets_are_superseded() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0, "b": 6.0})
    store.delete_parameter(TARGET, "b", CalibrationWriteOptions(username="bob", source="manual"))
    updater = VerifiedUpdater()

    assert _reconcile(store, result, updater, mode="latest").superseded_parameters == ("b",)
    assert updater.native == {"a": 5.0}

    store.remove(TARGET)
    assert _reconcile(store, result, updater).record.status == S.SUPERSEDED


def test_latest_mode_exports_the_stored_values_and_tracks_their_versions() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0, "b": 6.0})
    publish(store, "t2", {"b": 8.0})
    updater = VerifiedUpdater()

    outcome = _reconcile(store, result, updater, mode="latest")

    assert updater.writes == [{"a": 5.0, "b": 8.0}]
    assert outcome.record.status == S.COMPLETED
    assert outcome.record.parameter_versions["b"]["task_id"] == "t2"
    assert outcome.superseded_parameters == ()


def test_a_value_published_during_the_write_ends_up_in_the_backend() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0, "b": 6.0})
    updater = VerifiedUpdater()

    def publish_newer() -> None:
        updater.on_write = None
        publish(store, "t2", {"a": 7.0})

    updater.on_write = publish_newer

    outcome = _reconcile(store, result, updater)

    # The stale value this retry wrote was replaced by the newer one.
    assert updater.native == {"a": 7.0, "b": 6.0}
    assert outcome.wrote_backend is True
    assert outcome.record.status == S.PARTIAL
    assert outcome.superseded_parameters == ("a",)
    assert _statuses(outcome.record) == {"a": S.SUPERSEDED, "b": S.COMPLETED}


def test_a_failed_catch_up_stays_recoverable() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0})
    updater = VerifiedUpdater()

    def publish_newer_and_break() -> None:
        updater.on_write = None
        updater.error = OSError("read-only")
        publish(store, "t2", {"a": 7.0})

    updater.on_write = publish_newer_and_break
    failed = _reconcile(store, result, updater)
    assert failed.record.status == S.FAILED
    assert updater.native == {"a": 5.0}

    updater.error = None
    result.native_export = failed.record
    retried = _reconcile(store, result, updater)

    assert updater.native == {"a": 7.0}
    assert retried.record.status == S.SUPERSEDED
    assert retried.wrote_backend is True


def test_values_that_keep_changing_are_reported_as_failed() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 0.0})
    updater = VerifiedUpdater()

    def publish_again() -> None:
        count = len(updater.writes)
        publish(store, f"w{count}", {"a": float(count)})

    updater.on_write = publish_again

    outcome = _reconcile(store, result, updater)

    assert outcome.record.status == S.FAILED
    assert outcome.record.verified is False
    assert "kept changing" in str(outcome.record.error)
    assert _statuses(outcome.record) == {"a": S.FAILED}
    assert outcome.record.parameter_outcomes[0].verified is False
    assert outcome.record.verified_files == []
    assert outcome.exported_parameters == ()
    assert outcome.superseded_parameters == ()
    assert len(updater.writes) == 3


@pytest.mark.parametrize("status", [S.PENDING, S.UNKNOWN])
def test_unverifiable_interrupted_export_is_not_repeated_blindly(
    status: NativeExportStatus,
) -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0}, status=status)
    updater = MinimalUpdater()

    refused = _reconcile(store, result, updater)
    assert updater.writes == []
    assert refused.wrote_backend is False
    assert refused.record.status == S.UNKNOWN
    assert refused.record.attempts == 0
    assert "allow_unverified_retry" in str(refused.record.error)

    result.native_export = refused.record
    assert _reconcile(store, result, updater).record.error == refused.record.error

    allowed = _reconcile(store, result, updater, allow_unverified_retry=True)
    assert updater.native == {"a": 5.0}
    assert allowed.record.status == S.COMPLETED
    assert allowed.record.verified is False


def test_unverifiable_failure_is_retried_only_when_nothing_was_written() -> None:
    store = calibration_store()
    never_ran = published_result(
        store, {"a": 5.0}, status=S.FAILED, error="RuntimeError: no exporter"
    )
    updater = MinimalUpdater()
    assert _reconcile(store, never_ran, updater).record.status == S.COMPLETED

    may_have_run = published_result(
        store,
        {"a": 6.0},
        status=S.FAILED,
        error="OSError: device busy",
        parameter_outcomes=[NativeExportParameterOutcome(parameter_name="a", status=S.UNKNOWN)],
    )
    refused = _reconcile(store, may_have_run, updater)
    assert updater.native == {"a": 5.0}
    assert refused.record.status == S.UNKNOWN
    assert "OSError: device busy" in str(refused.record.error)


def test_an_unavailable_exporter_does_not_clear_an_unsettled_export() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0})

    def unavailable(_project_id: str, _record: NativeExportRecord) -> ParamsUpdater | None:
        raise RuntimeError("no exporter")

    failed = NativeExportReconciler(store, updater_resolver=unavailable).reconcile_task_result(
        result
    )
    assert failed.record.status == S.FAILED

    result.native_export = failed.record
    updater = MinimalUpdater()
    assert _reconcile(store, result, updater).record.status == S.UNKNOWN
    assert updater.writes == []


def test_unverifiable_completed_export_is_left_alone() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0}, status=S.COMPLETED)
    updater = MinimalUpdater()

    outcome = _reconcile(store, result, updater)

    assert outcome.record is result.native_export
    assert updater.writes == []


def test_failures_are_recorded_with_redacted_errors() -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0}, attempts=1)

    def unavailable(_project_id: str, _record: NativeExportRecord) -> ParamsUpdater | None:
        raise RuntimeError("login failed: password=hunter2pw")

    outcome = NativeExportReconciler(store, updater_resolver=unavailable).reconcile_task_result(
        result
    )

    assert outcome.record.status == S.FAILED
    assert outcome.record.attempts == 2
    assert outcome.record.error == "RuntimeError: login failed: password=***"
    assert outcome.wrote_backend is False


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"published_parameters": []}, id="staged"),
        pytest.param({"target_type": "coupling"}, id="coupling"),
    ],
)
def test_results_that_are_not_exported_are_left_alone(fields: dict[str, Any]) -> None:
    store = calibration_store()
    result = published_result(store, {"a": 5.0}, status=S.NOT_APPLICABLE)
    assert result.native_export is not None
    result.native_export = result.native_export.model_copy(update=fields)
    updater = VerifiedUpdater()

    outcome = _reconcile(store, result, updater, mode="latest")

    assert outcome.record is result.native_export
    assert updater.writes == []


def test_invalid_requests_are_refused() -> None:
    store = calibration_store()
    reconciler = NativeExportReconciler(store)
    result = published_result(store, {"a": 5.0})

    with pytest.raises(ValueError, match="no native export record"):
        reconciler.reconcile_task_result(QubitTaskModel(qid="1"))
    with pytest.raises(ValueError, match="was exported to backend 'fake', not 'other'"):
        reconciler.reconcile_task_result(result, backend=cast("Any", SimpleNamespace(name="other")))
    with pytest.raises(ValueError, match="needs a task result repository"):
        reconciler.reconcile_pending_exports(project_id="proj-1")
    result.project_id = None
    with pytest.raises(ValueError, match="has no project"):
        reconciler.reconcile_task_result(result, updater=VerifiedUpdater())


def test_pending_exports_are_reconciled_with_the_given_backend_only() -> None:
    store = calibration_store()
    older = published_result(store, {"a": 5.0, "b": 6.0}, task_id="t1")
    newer = published_result(store, {"a": 7.0}, task_id="t2", status=S.FAILED)
    done = published_result(store, {"c": 1.0}, task_id="t3", status=S.COMPLETED)
    other = published_result(store, {"d": 2.0}, task_id="t4")
    assert other.native_export is not None
    other.native_export = other.native_export.model_copy(update={"backend": "other"})
    repo = TaskResults(older, newer, done, other)
    updater = VerifiedUpdater()
    backend = SimpleNamespace(
        name="fake",
        get_capability=lambda capability: (
            SimpleNamespace(create_params_updater=lambda _chip_id: updater)
            if capability is ParameterExportCapability
            else None
        ),
    )

    outcomes = NativeExportReconciler(store, task_result_repo=repo).reconcile_pending_exports(
        project_id="proj-1", backend=cast("Any", backend)
    )

    assert [(item.task_id, item.record.status) for item in outcomes] == [
        ("t1", S.PARTIAL),
        ("t2", S.COMPLETED),
    ]
    assert updater.native == {"a": 7.0, "b": 6.0}


def test_default_exporter_belongs_to_the_recorded_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    store = calibration_store()
    created: list[dict[str, Any]] = []
    updater = VerifiedUpdater()
    module = "qdash.workflow.execution.task.results.native_export_reconciler"
    monkeypatch.setattr(f"{module}.create_backend", lambda **kwargs: created.append(kwargs))
    monkeypatch.setattr(f"{module}.backend_params_updater", lambda _backend, _chip_id: updater)

    NativeExportReconciler(store).reconcile_task_result(published_result(store, {"a": 5.0}))

    [call] = created
    assert call["backend"] == "fake"
    assert call["config"]["chip_id"] == "chip-1"
    assert call["config"]["project_id"] == "proj-1"
    assert updater.native == {"a": 5.0}


def test_qubex_params_files_recover_from_a_partial_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "qdash_qubex.config.params_updater._workflow_settings",
        lambda: {
            "params_updater": {
                "parameter_file_map": {name: f"{name}.yaml" for name in ("a", "b", "c")}
            }
        },
    )
    for name in ("a", "b", "c"):
        (tmp_path / f"{name}.yaml").write_text("# keep me\ndata:\n  Q01: 1.0\n  Q02: 2.0\n")
    store = calibration_store()
    result = published_result(store, {"a": 5.0, "b": 6.0, "c": 7.0, "diagnostic": 0.5})
    updater = YamlParamsUpdater(tmp_path, "Q01")
    write = updater._update_yaml

    def fail_on_b(path: Path, *args: Any, **kwargs: Any) -> bool:
        if path.name == "b.yaml":
            raise OSError("disk full")
        return write(path, *args, **kwargs)

    def native() -> dict[str, float]:
        files = {name: (tmp_path / f"{name}.yaml").read_text() for name in ("a", "b", "c")}
        assert all("# keep me" in text for text in files.values())
        return {name: YAML().load(text)["data"]["Q01"] for name, text in files.items()}

    monkeypatch.setattr(updater, "_update_yaml", fail_on_b)
    broken = _reconcile(store, result, updater)
    assert broken.record.status == S.FAILED
    assert _statuses(broken.record) == {
        "a": S.COMPLETED,
        "b": S.FAILED,
        "c": S.FAILED,
        "diagnostic": S.NOT_APPLICABLE,
    }
    assert native() == {"a": 5.0, "b": 1.0, "c": 1.0}

    # Another task publishes and exports a newer value of one parameter before the retry.
    monkeypatch.setattr(updater, "_update_yaml", write)
    updater.update("1", publish(store, "t2", {"c": 9.0}))
    result.native_export = broken.record

    recovered = _reconcile(store, result, updater)

    assert native() == {"a": 5.0, "b": 6.0, "c": 9.0}
    assert recovered.exported_parameters == ("a", "b")
    assert recovered.superseded_parameters == ("c",)
    assert recovered.unmapped_parameters == ("diagnostic",)
    assert recovered.record.status == S.PARTIAL
    assert recovered.record.verified is True

    result.native_export = recovered.record
    assert _reconcile(store, result, updater).wrote_backend is False

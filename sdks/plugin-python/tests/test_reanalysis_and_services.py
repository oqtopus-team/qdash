"""The reanalysis capability, the server services hook, and the wiring row helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from qdash.plugin_sdk import (
    BackendManifest,
    ReanalysisOutput,
    ReanalysisRequest,
    ReanalysisResult,
    ReanalysisSpec,
    ServicesUnavailableError,
    TaskReanalyzer,
    get_services,
)
from qdash.plugin_sdk.runtime import clear_services, install_services, resolve_runtime_base_path
from qdash.plugin_sdk.wiring import wiring_rows, wiring_rows_to_ir


def _analyze(request: ReanalysisRequest) -> ReanalysisResult:
    return ReanalysisResult(figure=request.figure, outputs=(ReanalysisOutput("f", 1.0, "GHz"),))


def test_request_setting_prefers_override_then_stored_value_then_default() -> None:
    request = ReanalysisRequest(
        qid="0",
        figure=None,
        run_parameters={"a": {"value": 2}, "b": {"value": 3}, "c": {"value_type": "float"}},
        overrides={"a": 1, "b": None},
    )

    assert request.setting("a") == 1
    assert request.setting("b") == 3
    assert request.setting("c", 4) == 4
    assert request.setting("d", 5) == 5
    assert request.stored_value("b") == 3


def test_request_built_as_before_contract_1_3_has_no_raw_data_or_inputs() -> None:
    # Positional and keyword construction from contract 1.2 keeps working unchanged.
    positional = ReanalysisRequest("0", None, {"a": {"value": 1}}, {"b": 2}, "task-1")
    keyword = ReanalysisRequest(qid="0", figure=None, source_task_id="task-1")

    for request in (positional, keyword):
        assert request.raw_data_paths == ()
        assert request.input_parameters == {}
        assert request.stored_input_value("rabi_amplitude", 7) == 7
    assert positional.source_task_id == "task-1"
    assert positional.setting("b") == 2


def test_request_stored_input_value_keeps_zero_and_treats_none_as_missing() -> None:
    request = ReanalysisRequest(
        qid="0",
        figure=None,
        raw_data_paths=("/data/t1.nc",),
        input_parameters={
            "zero": {"value": 0.0, "unit": "rad"},
            "missing": {"value": None},
            "untyped": {"unit": "a.u."},
        },
    )

    assert request.raw_data_paths == ("/data/t1.nc",)
    assert request.stored_input_value("zero", 9.0) == 0.0
    assert request.stored_input_value("missing", 9.0) == 9.0
    assert request.stored_input_value("untyped", 9.0) == 9.0
    assert request.stored_input_value("absent") is None


def test_task_reanalyzer_reads_a_figure_unless_it_says_otherwise() -> None:
    figure_analyzer = TaskReanalyzer("CheckA", _analyze)
    raw_data_analyzer = TaskReanalyzer("CheckB", _analyze, reads_raw_data=True)
    spec = ReanalysisSpec(analyzers=(figure_analyzer, raw_data_analyzer))

    assert figure_analyzer.reads_raw_data is False
    assert spec.reanalyzer_for("CheckB") is raw_data_analyzer
    assert spec.reanalyzer_for("CheckC") is None
    assert spec.analyzer_for("CheckB") is _analyze


def test_task_reanalyzer_rejects_a_reads_raw_data_that_is_not_a_bool() -> None:
    with pytest.raises(TypeError, match="reads_raw_data"):
        TaskReanalyzer("CheckA", _analyze, reads_raw_data="yes")  # ty: ignore[invalid-argument-type]


def test_reanalysis_spec_finds_the_analyzer_of_a_task() -> None:
    spec = ReanalysisSpec(analyzers=(TaskReanalyzer("CheckA", _analyze),))
    manifest = BackendManifest(name="lab", capabilities=(spec,))

    found = manifest.get_capability(ReanalysisSpec)

    assert found is spec
    assert spec.analyzer_for("CheckA") is _analyze
    assert spec.analyzer_for("CheckB") is None


def test_reanalysis_spec_rejects_a_task_listed_twice() -> None:
    with pytest.raises(ValueError, match="more than once"):
        ReanalysisSpec(
            analyzers=(TaskReanalyzer("CheckA", _analyze), TaskReanalyzer("CheckA", _analyze))
        )


def test_reanalysis_spec_rejects_a_list_that_is_not_a_tuple_of_analyzers() -> None:
    with pytest.raises(TypeError, match="tuple of TaskReanalyzer"):
        ReanalysisSpec(analyzers=[TaskReanalyzer("CheckA", _analyze)])  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    ("task_name", "analyze", "error"), [("", _analyze, ValueError), ("CheckA", "nope", TypeError)]
)
def test_task_reanalyzer_rejects_malformed_values(
    task_name: str, analyze: Any, error: type[Exception]
) -> None:
    with pytest.raises(error):
        TaskReanalyzer(task_name, analyze)


def test_reanalysis_output_requires_a_name() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        ReanalysisOutput("", 1.0)


class _Services:
    calibration_notes: Any = None

    def chip_size(self, *, project_id: str, chip_id: str) -> int | None:
        return 16

    def resolve_mux_mapping(self, **_: Any) -> Any:
        return None

    def workflow_settings(self) -> dict[str, Any]:
        return {}


def test_installed_services_are_returned_until_cleared() -> None:
    try:
        previous = get_services()
    except ServicesUnavailableError:
        previous = None
    services = _Services()
    try:
        install_services(services)
        assert get_services() is services
        clear_services()
        with pytest.raises(ServicesUnavailableError, match="install_services"):
            get_services()
    finally:
        if previous is None:
            clear_services()
        else:
            install_services(previous)


def test_runtime_base_path_prefers_an_existing_env_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container = tmp_path / "container"
    monkeypatch.setenv("QDASH_TEST_BASE", str(tmp_path))
    monkeypatch.setenv("QDASH_TEST_MISSING", str(tmp_path / "missing"))

    assert (
        resolve_runtime_base_path(
            env_name=("QDASH_TEST_MISSING", "QDASH_TEST_BASE"), container_path=container
        )
        == tmp_path.resolve()
    )
    assert resolve_runtime_base_path(env_name=None, container_path=container) == container
    assert (
        resolve_runtime_base_path(
            env_name=None, container_path=container, repo_local_path=Path("x")
        )
        == Path("x").resolve()
    )


def test_wiring_rows_reads_chip_keyed_and_group_keyed_documents() -> None:
    row = {"mux": 0, "ctrl": ["Q73A-1"], "read_out": "R21B-5"}

    assert wiring_rows({"chip": [row], "other": [{"mux": 1}]}, "chip") == [row]
    assert wiring_rows({"group": [row], "other": [{"mux": 1}]}, "chip") == [row, {"mux": 1}]


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ([], "is not a mapping"),
        ({"chip": {"mux": 0}}, "group that is not a list"),
        ({"chip": [{"mux": "0"}]}, "without an integer mux"),
    ],
)
def test_wiring_rows_rejects_malformed_documents(document: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        wiring_rows(document, "chip", source="wiring.yaml")


def test_wiring_rows_to_ir_claims_modules_and_tags_box_types() -> None:
    ir = wiring_rows_to_ir(
        [{"mux": 0, "ctrl": ["Q73A-1"], "read_out": "R21B-5"}],
        source_format="lab-yaml",
        controller_family="quel1",
    )

    assert ir.mux_resources[0] == frozenset({"module:ctrl:Q73A", "module:read_out:R21B"})
    assert ir.mux_tags[0] == frozenset({"A", "B"})
    assert dict(ir.metadata) == {"source_format": "lab-yaml", "controller_family": "quel1"}

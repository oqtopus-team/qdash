"""Original-vs-reanalyzed comparison and NetCDF-backed (raw-data) reanalysis dispatch."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import numpy as np
import plotly.graph_objs as go
import pytest
from fastapi import HTTPException

from qdash.api.schemas.reanalysis import (
    ReanalyzeOutputParameter,
    ReanalyzeQubitSpectroscopyParams,
    ReanalyzeT1Params,
)
from qdash.api.services.reanalysis import comparison, source_loader
from qdash.api.services.reanalysis.service import ReanalysisService
from qdash.plugin_sdk import (
    PreFitRawData,
    ReanalysisOutput,
    ReanalysisRequest,
    ReanalysisResult,
    TaskReanalyzer,
)

if TYPE_CHECKING:
    from pathlib import Path

DELAYS_NS = np.logspace(np.log10(100), np.log10(500 * 1000), 51)
RABI = {"rabi_amplitude": 0.012, "rabi_offset": 0.003, "rabi_angle": 0.7}
TAU_US = 30.0


def _output(name: str, value: float, unit: str) -> ReanalyzeOutputParameter:
    return ReanalyzeOutputParameter(name=name, value=value, unit=unit)


@pytest.mark.parametrize(
    ("stored", "status", "original", "delta"),
    [
        pytest.param({"value": 25.0, "unit": "μs"}, "compared", 25.0, 5.0, id="same-unit"),
        pytest.param({"value": 0, "unit": "μs"}, "compared", 0.0, 30.0, id="zero-stays-zero"),
        pytest.param({"value": 25000.0, "unit": "ns"}, "compared", 25000.0, 5.0, id="convert"),
        pytest.param({"value": 25.0, "unit": "us"}, "compared", 25.0, 5.0, id="unit-alias"),
        pytest.param({"value": 5.0, "unit": "GHz"}, "unit_mismatch", 5.0, None, id="dimension"),
        pytest.param({"value": 25.0, "unit": ""}, "unit_mismatch", 25.0, None, id="unitless"),
        pytest.param(
            {"value": 25.0, "unit": "ns ("}, "unit_mismatch", 25.0, None, id="malformed-unit"
        ),
        pytest.param({"value": 25.0, "unit": "1/"}, "unit_mismatch", 25.0, None, id="dangling-op"),
        pytest.param(
            {"value": 25.0, "unit": "ns ** 0"}, "unit_mismatch", 25.0, None, id="zero-power"
        ),
        pytest.param({"value": None, "unit": "μs"}, "original_missing", None, None, id="none"),
        pytest.param(
            {"value": float("nan"), "unit": "μs"}, "original_missing", None, None, id="nan"
        ),
        pytest.param(
            {"value": float("inf"), "unit": "μs"}, "original_missing", None, None, id="inf"
        ),
        pytest.param({"value": "25", "unit": "μs"}, "not_numeric", None, None, id="string"),
        pytest.param({"value": True, "unit": "μs"}, "not_numeric", None, None, id="bool"),
        pytest.param(None, "original_missing", None, None, id="not-recorded"),
    ],
)
def test_compare_outputs_keeps_scientific_semantics(
    stored: dict[str, Any] | None, status: str, original: float | None, delta: float | None
) -> None:
    stored_outputs = {"t1": stored} if stored is not None else {}

    [result] = comparison.compare_outputs([_output("t1", 30.0, "μs")], stored_outputs)

    assert result.status == status
    assert result.original_value == original
    assert result.reanalyzed_value == 30.0
    assert result.unit == "μs"
    if delta is None:
        assert result.delta is None
    else:
        assert result.delta == pytest.approx(delta)


def test_original_outputs_report_non_finite_and_non_numeric_values_as_missing() -> None:
    originals = comparison.original_outputs(
        {
            "t1": {"value": 0.0, "error": float("inf"), "unit": "μs"},
            "t2": {"value": float("nan"), "error": 0.5, "unit": "μs"},
            "label": {"value": "Q05"},
            "legacy": 3.0,
        }
    )

    assert [(o.name, o.value, o.error, o.unit) for o in originals] == [
        ("t1", 0.0, None, "μs"),
        ("t2", None, 0.5, "μs"),
        ("label", None, None, ""),
    ]


def _write_t1_sweep(path: Path, *, target: str = "Q05") -> str:
    population = 0.95 * np.exp(-DELAYS_NS / (TAU_US * 1000)) + 0.02
    normalized = 1 - 2 * population
    rotated = 0.25 + 1j * (normalized * RABI["rabi_amplitude"] + RABI["rabi_offset"])
    PreFitRawData(
        target=target,
        data=rotated * np.exp(1j * RABI["rabi_angle"]),
        axes={"sweep_range": DELAYS_NS},
        source_type="qubex.experiment.models.experiment_result.T1Data",
    ).save_netcdf(path)
    return str(path)


def _t1_doc(raw_data_path: list[str], *, with_rabi_inputs: bool = True) -> Any:
    rabi = RABI if with_rabi_inputs else {}
    return SimpleNamespace(
        task_id="task-t1",
        name="CheckT1",
        chip_id="chip",
        qid="5",
        run_parameters={},
        input_parameters={name: {"value": value, "unit": "a.u."} for name, value in rabi.items()},
        output_parameters={"t1": {"value": 25.0, "error": 0.4, "unit": "μs"}},
        json_figure_path=["/not/read/CheckT1_5_0.json"],
        raw_data_path=raw_data_path,
        backend="qubex",
    )


class _ReadOnlyRepository:
    """Stands in for the task-result repository; any write or other call fails the test."""

    calls: list[str]

    def __init__(self, doc: Any, calls: list[str]) -> None:
        self._doc = doc
        self.calls = calls

    def find_by_task_id(self, *, project_id: str, task_id: str) -> Any:
        self.calls.append(f"find_by_task_id:{project_id}:{task_id}")
        return self._doc

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"reanalysis must not call repository.{name}")


def _no_figure(_doc: Any) -> go.Figure:
    raise AssertionError("a raw-data analyzer must not load a figure")


def test_t1_reanalysis_fits_the_stored_netcdf_and_compares_without_writing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    nc_path = _write_t1_sweep(tmp_path / "CheckT1_5_0.nc")
    doc = _t1_doc([nc_path])
    calls: list[str] = []
    monkeypatch.setattr(
        source_loader, "MongoTaskResultHistoryRepository", lambda: _ReadOnlyRepository(doc, calls)
    )
    monkeypatch.setattr(ReanalysisService, "_load_raw_figure", staticmethod(_no_figure))
    before = {item.name: item.stat().st_mtime_ns for item in tmp_path.iterdir()}

    response = ReanalysisService().reanalyze_t1(
        project_id="p",
        chip_id="chip",
        qid="5",
        params=ReanalyzeT1Params(),
        source_task_id="task-t1",
    )

    assert calls == ["find_by_task_id:p:task-t1"]
    assert {item.name: item.stat().st_mtime_ns for item in tmp_path.iterdir()} == before
    assert response.committed is False
    assert response.source_task_name == "CheckT1"
    [t1] = response.output_parameters
    assert (t1.name, t1.unit) == ("t1", "μs")
    assert t1.value == pytest.approx(TAU_US, rel=0.01)
    [original] = response.original_output_parameters
    assert (original.name, original.value, original.error, original.unit) == (
        "t1",
        25.0,
        0.4,
        "μs",
    )
    [delta] = response.parameter_deltas
    assert delta.status == "compared"
    assert delta.original_value == 25.0
    assert delta.delta == pytest.approx(t1.value - 25.0)
    assert [trace["name"] for trace in response.figure["data"]] == ["Fit", "Data"]


def test_t1_reanalysis_without_stored_raw_data_is_a_409(monkeypatch: pytest.MonkeyPatch) -> None:
    service = ReanalysisService()
    monkeypatch.setattr(service, "_load_source_doc", lambda **_: _t1_doc([]))

    with pytest.raises(HTTPException) as excinfo:
        service.reanalyze_t1(project_id="p", chip_id="chip", qid="5", params=ReanalyzeT1Params())

    assert excinfo.value.status_code == 409


def test_t1_reanalysis_with_raw_data_missing_on_disk_is_a_410_naming_no_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    missing = str(tmp_path / "gone" / "CheckT1_5_0.nc")
    service = ReanalysisService()
    monkeypatch.setattr(service, "_load_source_doc", lambda **_: _t1_doc([missing]))

    with pytest.raises(HTTPException) as excinfo:
        service.reanalyze_t1(project_id="p", chip_id="chip", qid="5", params=ReanalyzeT1Params())

    assert excinfo.value.status_code == 410
    assert str(tmp_path) not in str(excinfo.value.detail)


def test_t1_reanalysis_with_one_recorded_file_missing_is_a_410_not_another_qubits_fit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Q05's sweep is gone; fitting Q04's remaining file would report Q04's T1 as qubit 5's.
    q04 = _write_t1_sweep(tmp_path / "CheckT1_4_0.nc", target="Q04")
    q05 = str(tmp_path / "CheckT1_5_0.nc")
    service = ReanalysisService()
    monkeypatch.setattr(service, "_load_source_doc", lambda **_: _t1_doc([q04, q05]))

    with pytest.raises(HTTPException) as excinfo:
        service.reanalyze_t1(project_id="p", chip_id="chip", qid="5", params=ReanalyzeT1Params())

    assert excinfo.value.status_code == 410
    assert "1 of the 2" in str(excinfo.value.detail)
    assert str(tmp_path) not in str(excinfo.value.detail)


def test_t1_reanalysis_input_error_is_a_422(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    nc_path = _write_t1_sweep(tmp_path / "t1.nc")
    service = ReanalysisService()
    monkeypatch.setattr(
        service, "_load_source_doc", lambda **_: _t1_doc([nc_path], with_rabi_inputs=False)
    )

    with pytest.raises(HTTPException) as excinfo:
        service.reanalyze_t1(project_id="p", chip_id="chip", qid="5", params=ReanalyzeT1Params())

    assert excinfo.value.status_code == 422
    assert "Rabi normalization" in str(excinfo.value.detail)
    assert str(tmp_path) not in str(excinfo.value.detail)


def test_t1_time_window_must_be_ordered() -> None:
    with pytest.raises(ValueError, match="time_min must be less than time_max"):
        ReanalyzeT1Params(time_min=10.0, time_max=5.0)


def _capturing_service(
    monkeypatch: pytest.MonkeyPatch, doc: Any, *, reads_raw_data: bool = False
) -> tuple[ReanalysisService, list[ReanalysisRequest]]:
    seen: list[ReanalysisRequest] = []

    def analyzer(request: ReanalysisRequest) -> ReanalysisResult:
        seen.append(request)
        figure = request.figure if request.figure is not None else go.Figure()
        return ReanalysisResult(
            figure=figure, outputs=(ReanalysisOutput("qubit_frequency", 7.2, "GHz"),)
        )

    reanalyzer = TaskReanalyzer("CheckQubitSpectroscopy", analyzer, reads_raw_data=reads_raw_data)
    service = ReanalysisService()
    monkeypatch.setattr(service, "_load_source_doc", lambda **_: doc)
    monkeypatch.setattr(
        ReanalysisService, "_find_reanalyzer", staticmethod(lambda _name, _backend: reanalyzer)
    )
    monkeypatch.setattr(
        ReanalysisService,
        "_load_raw_figure",
        staticmethod(lambda _doc: go.Figure(data=[go.Heatmap(z=[[1.0, 2.0], [3.0, 4.0]])])),
    )
    return service, seen


def _spectroscopy_doc(raw_data_path: list[str]) -> Any:
    return SimpleNamespace(
        task_id="task-qs",
        name="CheckQubitSpectroscopy",
        chip_id="chip",
        qid="1",
        run_parameters={"top_power": {"value": -10.0}},
        input_parameters={"readout_amplitude": {"value": 0.0, "unit": "a.u."}},
        output_parameters={"qubit_frequency": {"value": 7100.0, "unit": "MHz"}},
        json_figure_path=["fig.json"],
        raw_data_path=raw_data_path,
        backend=None,
    )


def test_figure_analyzer_gets_stored_inputs_existing_raw_data_and_a_comparison(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    existing = tmp_path / "CheckQubitSpectroscopy_1_0.nc"
    existing.write_bytes(b"stored")
    doc = _spectroscopy_doc([str(existing), str(tmp_path / "missing.nc"), ""])
    service, seen = _capturing_service(monkeypatch, doc)

    response = service.reanalyze_qubit_spectroscopy(
        project_id="p", chip_id="chip", qid="1", params=ReanalyzeQubitSpectroscopyParams()
    )

    [request] = seen
    assert request.figure is not None
    assert request.raw_data_paths == (str(existing),)
    assert request.input_parameters == {"readout_amplitude": {"value": 0.0, "unit": "a.u."}}
    [delta] = response.parameter_deltas
    # 7100 MHz is converted to GHz before the delta is taken.
    assert (delta.status, delta.original_value, delta.original_unit) == (
        "compared",
        7100.0,
        "MHz",
    )
    assert delta.delta == pytest.approx(0.1)


def test_figure_analyzer_without_a_figure_keeps_the_figure_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Stored raw data does not stand in for a missing figure when the analyzer reads figures.
    nc_path = tmp_path / "raw.nc"
    nc_path.write_bytes(b"stored")
    doc = _spectroscopy_doc([str(nc_path)])
    doc.json_figure_path = []
    service, seen = _capturing_service(monkeypatch, doc)
    monkeypatch.setattr(
        ReanalysisService,
        "_load_raw_figure",
        staticmethod(source_loader.load_raw_figure),
    )

    with pytest.raises(HTTPException) as excinfo:
        service.reanalyze_qubit_spectroscopy(
            project_id="p", chip_id="chip", qid="1", params=ReanalyzeQubitSpectroscopyParams()
        )

    assert excinfo.value.status_code == 409
    assert seen == []


def test_raw_data_analyzer_refuses_an_inline_figure(monkeypatch: pytest.MonkeyPatch) -> None:
    service, seen = _capturing_service(monkeypatch, None, reads_raw_data=True)

    with pytest.raises(HTTPException) as excinfo:
        service.reanalyze_qubit_spectroscopy(
            project_id="p",
            chip_id="chip",
            qid="1",
            params=ReanalyzeQubitSpectroscopyParams(),
            figure={"data": [{"type": "heatmap", "x": [1, 2], "y": [1, 2], "z": [[1, 2], [3, 4]]}]},
        )

    assert excinfo.value.status_code == 422
    assert "source_task_id" in str(excinfo.value.detail)
    assert seen == []


def test_inline_figure_has_no_original_outputs_or_deltas(monkeypatch: pytest.MonkeyPatch) -> None:
    service, _seen = _capturing_service(monkeypatch, None)

    response = service.reanalyze_qubit_spectroscopy(
        project_id="p",
        chip_id="chip",
        qid="1",
        params=ReanalyzeQubitSpectroscopyParams(),
        figure={
            "data": [
                {"type": "heatmap", "x": [6.0, 6.1], "y": [-60.0, -55.0], "z": [[1, 2], [3, 4]]}
            ]
        },
    )

    assert response.original_output_parameters == []
    assert response.parameter_deltas == []

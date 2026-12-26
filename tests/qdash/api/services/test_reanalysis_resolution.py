"""Reanalysis resolves a stored result's analyzer against the backend it was measured on."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import plotly.graph_objs as go
import pytest
from fastapi import HTTPException

from qdash.api.lib.backend_manifest import (
    BackendManifest,
    clear_backend_manifest_cache,
    register_backend_manifest,
)
from qdash.api.schemas.reanalysis import ReanalyzeResonatorSpectroscopyParams
from qdash.api.services.reanalysis.resolution import ReanalyzabilityLookup, find_analyzer
from qdash.api.services.reanalysis.service import ReanalysisService
from qdash.api.services.reanalysis.source_loader import load_raw_figure
from qdash.plugin_sdk import (
    ReanalysisRequest,
    ReanalysisResult,
    ReanalysisSpec,
    TaskReanalyzer,
)
from qdash_qubex.reanalysis import REANALYSIS as QUBEX_REANALYSIS

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

RESONATOR = "CheckResonatorSpectroscopy"
QUBIT = "CheckQubitSpectroscopy"
QUBEX_RESONATOR_ANALYZER = QUBEX_REANALYSIS.analyzer_for(RESONATOR)


class _RecordingAnalyzer:
    """An analyzer that records its requests and returns the figure it was given."""

    def __init__(self) -> None:
        self.requests: list[ReanalysisRequest] = []

    def __call__(self, request: ReanalysisRequest) -> ReanalysisResult:
        self.requests.append(request)
        return ReanalysisResult(figure=request.figure, outputs=())


def _lab_manifest(name: str, analyzer: _RecordingAnalyzer | None) -> BackendManifest:
    capabilities = (
        (ReanalysisSpec(analyzers=(TaskReanalyzer(task_name=RESONATOR, analyze=analyzer),)),)
        if analyzer is not None
        else ()
    )
    return BackendManifest(name=name, capabilities=capabilities)


@pytest.fixture(autouse=True)
def _fresh_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex")
    clear_backend_manifest_cache()
    yield
    clear_backend_manifest_cache()


@pytest.fixture
def lab_analyzer() -> _RecordingAnalyzer:
    analyzer = _RecordingAnalyzer()
    register_backend_manifest(_lab_manifest("lab_a", analyzer))
    # Backends that ship a task of the same name but register no analyzer for it.
    register_backend_manifest(_lab_manifest("tergite_emulator", None))
    register_backend_manifest(_lab_manifest("qibocal_emulator", None))
    return analyzer


def test_stored_result_uses_its_own_backends_analyzer_over_the_default(
    lab_analyzer: _RecordingAnalyzer,
) -> None:
    assert find_analyzer(RESONATOR, "lab_a") is lab_analyzer
    assert find_analyzer(RESONATOR, "qubex") is QUBEX_RESONATOR_ANALYZER


@pytest.mark.parametrize("backend", ["tergite_emulator", "qibocal_emulator"])
def test_backend_without_an_analyzer_never_borrows_another_backends(
    lab_analyzer: _RecordingAnalyzer, backend: str
) -> None:
    del lab_analyzer

    assert find_analyzer(RESONATOR, backend) is None
    assert find_analyzer(QUBIT, backend) is None


def test_backend_without_any_manifest_re_analyzes_nothing() -> None:
    assert find_analyzer(RESONATOR, "unknown_lab") is None


def test_qubex_emulator_lists_the_qubex_spec_itself() -> None:
    assert find_analyzer(RESONATOR, "qubex_emulator") is QUBEX_RESONATOR_ANALYZER


def test_analyzer_is_limited_to_the_tasks_its_backend_lists(
    lab_analyzer: _RecordingAnalyzer,
) -> None:
    del lab_analyzer

    # lab_a lists only the resonator task; qubex's qubit analyzer is not borrowed.
    assert find_analyzer(QUBIT, "lab_a") is None


@pytest.mark.parametrize("backend", [None, ""])
def test_result_without_a_backend_asks_the_default_backend_first(
    monkeypatch: pytest.MonkeyPatch, lab_analyzer: _RecordingAnalyzer, backend: str | None
) -> None:
    assert find_analyzer(RESONATOR, backend) is QUBEX_RESONATOR_ANALYZER

    monkeypatch.setenv("DEFAULT_BACKEND", "lab_a")
    assert find_analyzer(RESONATOR, backend) is lab_analyzer


def test_result_without_a_backend_falls_back_to_other_backends(
    monkeypatch: pytest.MonkeyPatch, lab_analyzer: _RecordingAnalyzer
) -> None:
    del lab_analyzer
    monkeypatch.setenv("DEFAULT_BACKEND", "tergite_emulator")

    assert find_analyzer(QUBIT, None) is QUBEX_REANALYSIS.analyzer_for(QUBIT)


def test_reanalyzability_lookup_follows_the_originating_backend(
    lab_analyzer: _RecordingAnalyzer,
) -> None:
    del lab_analyzer
    lookup = ReanalyzabilityLookup()

    assert lookup(RESONATOR, "lab_a") is True
    assert lookup(RESONATOR, "tergite_emulator") is False
    assert lookup(RESONATOR, None) is True
    assert lookup(RESONATOR, "") is True
    assert lookup("CheckRabi", None) is False


def test_reanalyzability_lookup_reads_manifests_once_per_pair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qdash.api.services.reanalysis import resolution

    calls: list[tuple[str, str | None]] = []

    def counting(task_name: str, backend_name: str | None = None) -> None:
        calls.append((task_name, backend_name))

    monkeypatch.setattr(resolution, "find_analyzer", counting)
    lookup = ReanalyzabilityLookup()
    for _ in range(3):
        lookup(RESONATOR, "qubex")
        lookup(RESONATOR, None)

    assert calls == [(RESONATOR, "qubex"), (RESONATOR, None)]


def _raw_figure() -> go.Figure:
    return go.Figure(data=[go.Heatmap(x=[6.0, 6.1], y=[-60.0, -55.0], z=[[1.0, 1.0], [1.0, 1.0]])])


def _service_for_stored(monkeypatch: pytest.MonkeyPatch, backend: str | None) -> ReanalysisService:
    doc = SimpleNamespace(
        task_id="task-1",
        name=RESONATOR,
        chip_id="chip",
        qid="1",
        run_parameters={},
        json_figure_path=["fig.json"],
        backend=backend,
    )
    service = ReanalysisService()
    monkeypatch.setattr(service, "_load_source_doc", lambda **_: doc)
    monkeypatch.setattr(
        ReanalysisService, "_load_raw_figure", staticmethod(lambda _doc: _raw_figure())
    )
    return service


def _reanalyze(service: ReanalysisService, **kwargs: Any) -> Any:
    return service.reanalyze_resonator_spectroscopy(
        project_id="p",
        chip_id="chip",
        qid="1",
        params=ReanalyzeResonatorSpectroscopyParams(),
        **kwargs,
    )


def test_stored_result_is_reanalyzed_by_its_backend_when_another_is_default(
    monkeypatch: pytest.MonkeyPatch, lab_analyzer: _RecordingAnalyzer
) -> None:
    service = _service_for_stored(monkeypatch, "lab_a")

    response = _reanalyze(service, source_task_id="task-1")

    assert response.source_task_id == "task-1"
    assert [request.source_task_id for request in lab_analyzer.requests] == ["task-1"]


@pytest.mark.parametrize("backend", ["tergite_emulator", "qibocal_emulator"])
def test_stored_result_of_a_backend_without_an_analyzer_is_a_404(
    monkeypatch: pytest.MonkeyPatch, lab_analyzer: _RecordingAnalyzer, backend: str
) -> None:
    service = _service_for_stored(monkeypatch, backend)

    with pytest.raises(HTTPException) as excinfo:
        _reanalyze(service, source_task_id="task-1")

    assert excinfo.value.status_code == 404
    detail = str(excinfo.value.detail)
    assert backend in detail
    assert RESONATOR in detail
    assert lab_analyzer.requests == []


def test_legacy_stored_result_without_a_backend_uses_the_default_backend(
    monkeypatch: pytest.MonkeyPatch, lab_analyzer: _RecordingAnalyzer
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "lab_a")
    service = _service_for_stored(monkeypatch, None)

    _reanalyze(service, source_task_id="task-1")

    assert len(lab_analyzer.requests) == 1


def test_inline_figure_uses_the_default_backend(
    monkeypatch: pytest.MonkeyPatch, lab_analyzer: _RecordingAnalyzer
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "lab_a")
    service = ReanalysisService()

    response = _reanalyze(service, figure=_raw_figure().to_plotly_json())

    assert response.source_task_id is None
    assert len(lab_analyzer.requests) == 1
    assert lab_analyzer.requests[0].source_task_id is None


@pytest.mark.parametrize(
    "stored",
    [
        "{base}/alice/fig/scan_raw_1.json",
        "alice/fig/scan_raw_1.json",
        "/app/calib_data/alice/fig/scan_raw_1.json",
    ],
)
def test_a_stored_figure_is_read_from_a_relative_or_an_absolute_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stored: str
) -> None:
    monkeypatch.setenv("CALIB_DATA_PATH", str(tmp_path))
    figure = tmp_path / "alice" / "fig" / "scan_raw_1.json"
    figure.parent.mkdir(parents=True)
    _raw_figure().write_json(figure)
    doc: Any = SimpleNamespace(task_id="task-1", json_figure_path=[stored.format(base=tmp_path)])

    assert load_raw_figure(doc).to_plotly_json() == _raw_figure().to_plotly_json()


@pytest.mark.parametrize("stored", ["absolute", "symlink", "traversal"])
def test_a_stored_figure_outside_the_tree_is_reported_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stored: str
) -> None:
    calib_data, outside = tmp_path / "calib_data", tmp_path / "outside"
    calib_data.mkdir()
    outside.mkdir()
    (calib_data / "linked").symlink_to(outside)
    monkeypatch.setenv("CALIB_DATA_PATH", str(calib_data))
    _raw_figure().write_json(outside / "scan_raw_1.json")
    path = {
        "absolute": str(outside / "scan_raw_1.json"),
        "symlink": "linked/scan_raw_1.json",
        "traversal": "../outside/scan_raw_1.json",
    }[stored]
    doc: Any = SimpleNamespace(task_id="task-1", json_figure_path=[path])

    with pytest.raises(HTTPException) as excinfo:
        load_raw_figure(doc)

    assert excinfo.value.status_code == 410


def _service_with_unread_figures(
    monkeypatch: pytest.MonkeyPatch, paths: list[str], backend: str | None
) -> ReanalysisService:
    """A service whose stored result is real about its figures: nothing loads them for it."""
    doc = SimpleNamespace(
        task_id="task-1",
        name=RESONATOR,
        chip_id="chip",
        qid="1",
        run_parameters={},
        json_figure_path=paths,
        backend=backend,
    )
    service = ReanalysisService()
    monkeypatch.setattr(service, "_load_source_doc", lambda **_: doc)
    return service


def _figure_paths(kind: str, tmp_path: Path) -> list[str]:
    return [] if kind == "no-figure" else [str(tmp_path / "missing_raw_1.json")]


@pytest.mark.parametrize("backend", ["tergite_emulator", "qibocal_emulator"])
@pytest.mark.parametrize("figures", ["no-figure", "missing-file"])
def test_backend_without_an_analyzer_is_a_404_before_its_figure_is_read(
    monkeypatch: pytest.MonkeyPatch,
    lab_analyzer: _RecordingAnalyzer,
    tmp_path: Path,
    backend: str,
    figures: str,
) -> None:
    service = _service_with_unread_figures(monkeypatch, _figure_paths(figures, tmp_path), backend)

    with pytest.raises(HTTPException) as excinfo:
        _reanalyze(service, source_task_id="task-1")

    assert excinfo.value.status_code == 404
    assert backend in str(excinfo.value.detail)
    assert lab_analyzer.requests == []


@pytest.mark.parametrize(("figures", "status"), [("no-figure", 409), ("missing-file", 410)])
def test_backend_with_an_analyzer_still_reports_its_unreadable_figure(
    monkeypatch: pytest.MonkeyPatch,
    lab_analyzer: _RecordingAnalyzer,
    tmp_path: Path,
    figures: str,
    status: int,
) -> None:
    service = _service_with_unread_figures(monkeypatch, _figure_paths(figures, tmp_path), "lab_a")

    with pytest.raises(HTTPException) as excinfo:
        _reanalyze(service, source_task_id="task-1")

    assert excinfo.value.status_code == status
    assert lab_analyzer.requests == []


def test_inline_figure_without_any_analyzer_is_a_404_before_it_is_parsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        ReanalysisService, "_find_analyzer", staticmethod(lambda _name, _backend: None)
    )

    with pytest.raises(HTTPException) as excinfo:
        _reanalyze(ReanalysisService(), figure={"data": []})

    assert excinfo.value.status_code == 404

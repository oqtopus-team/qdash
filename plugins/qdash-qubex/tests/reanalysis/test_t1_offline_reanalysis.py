"""CheckT1 re-fits offline from the NetCDF raw data its task result stored."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import numpy as np
import pytest

from qdash.plugin_sdk import (
    PreFitRawData,
    ReanalysisInputError,
    ReanalysisQubitError,
    ReanalysisRequest,
    ReanalysisSpec,
)
from qdash.plugin_sdk.figures import FIGURE_ROLE_META_KEY
from qdash_qubex.manifest import MANIFEST
from qdash_qubex.reanalysis import REANALYSIS, T1_TASK_NAME
from qdash_qubex.reanalysis.t1 import analyze_t1

if TYPE_CHECKING:
    from pathlib import Path

T1_SOURCE_TYPE = "qubex.experiment.models.experiment_result.T1Data"
TAU_US = 30.0
RABI = {"rabi_amplitude": 0.012, "rabi_offset": 0.003, "rabi_angle": 0.7}
DELAYS_NS = np.logspace(np.log10(100), np.log10(500 * 1000), 51)


def _signal(tau_us: float = TAU_US, *, noise: float = 0.002, seed: int = 0) -> np.ndarray:
    """IQ points whose Rabi-normalized population decays with ``tau_us``, as Qubex measures."""
    rng = np.random.default_rng(seed)
    population = 0.95 * np.exp(-DELAYS_NS / (tau_us * 1000)) + 0.02
    population = population + rng.normal(0, noise, DELAYS_NS.size)
    normalized = 1 - 2 * population
    rotated = 0.25 + 1j * (normalized * RABI["rabi_amplitude"] + RABI["rabi_offset"])
    return rotated * np.exp(1j * RABI["rabi_angle"])


def _write_sweep(
    path: Path,
    *,
    target: str = "Q05",
    tau_us: float = TAU_US,
    source_type: str = T1_SOURCE_TYPE,
) -> str:
    PreFitRawData(
        target=target,
        data=_signal(tau_us),
        axes={"sweep_range": DELAYS_NS},
        source_type=source_type,
    ).save_netcdf(path)
    return str(path)


def _inputs(**overrides: Any) -> dict[str, dict[str, Any]]:
    values = {**RABI, **overrides}
    return {name: {"value": value, "unit": "a.u."} for name, value in values.items()}


def _request(paths: tuple[str, ...], qid: str = "5", **kwargs: Any) -> ReanalysisRequest:
    return ReanalysisRequest(
        qid=qid,
        figure=None,
        raw_data_paths=paths,
        input_parameters=kwargs.pop("input_parameters", _inputs()),
        source_task_id="task-t1",
        **kwargs,
    )


def test_t1_is_refitted_from_the_stored_netcdf_without_hardware(tmp_path: Path) -> None:
    path = _write_sweep(tmp_path / "CheckT1_5_0.nc")
    before = {item.name: item.stat().st_mtime_ns for item in tmp_path.iterdir()}

    result = analyze_t1(_request((path,)))

    [output] = result.outputs
    assert (output.name, output.unit) == ("t1", "μs")
    assert output.value == pytest.approx(TAU_US, rel=0.03)
    assert [trace.name for trace in result.figure.data] == ["Fit", "Data"]
    assert result.figure.layout.meta[FIGURE_ROLE_META_KEY] == "marked"
    assert "Q05" in result.figure.layout.title.text
    # The analysis only reads the stored file.
    assert {item.name: item.stat().st_mtime_ns for item in tmp_path.iterdir()} == before


def test_time_window_drops_points_outside_it(tmp_path: Path) -> None:
    path = _write_sweep(tmp_path / "t1.nc")

    result = analyze_t1(_request((path,), overrides={"time_min": 1.0, "time_max": 200.0}))

    data_x = np.asarray(result.figure.data[1].x)
    assert data_x.min() >= 1.0
    assert data_x.max() <= 200.0
    assert data_x.size < DELAYS_NS.size
    assert result.outputs[0].value == pytest.approx(TAU_US, rel=0.05)


def test_time_window_with_too_few_points_is_an_input_error(tmp_path: Path) -> None:
    path = _write_sweep(tmp_path / "t1.nc")

    with pytest.raises(ReanalysisInputError, match="at least 4"):
        analyze_t1(_request((path,), overrides={"time_min": 400.0, "time_max": 500.0}))


@pytest.mark.parametrize(
    "inputs",
    [
        pytest.param({}, id="none-recorded"),
        pytest.param(_inputs(rabi_amplitude=None), id="missing-amplitude"),
        pytest.param(_inputs(rabi_amplitude=0.0), id="zero-amplitude"),
        pytest.param(_inputs(rabi_angle=float("nan")), id="nan-angle"),
        pytest.param(_inputs(rabi_offset=True), id="bool-offset"),
    ],
)
def test_unusable_rabi_inputs_are_an_input_error_naming_no_path(
    tmp_path: Path, inputs: dict[str, Any]
) -> None:
    path = _write_sweep(tmp_path / "t1.nc")

    with pytest.raises(ReanalysisInputError, match="Rabi normalization") as excinfo:
        analyze_t1(_request((path,), input_parameters=inputs))

    assert str(tmp_path) not in str(excinfo.value)


def test_zero_rabi_offset_and_angle_are_values_not_missing(tmp_path: Path) -> None:
    path = _write_sweep(tmp_path / "t1.nc")

    # Wrong normalization, but a recorded 0 must be used, not refused as missing.
    result = analyze_t1(_request((path,), input_parameters=_inputs(rabi_offset=0, rabi_angle=0)))

    assert result.outputs[0].name == "t1"


def test_files_without_a_delay_sweep_are_an_input_error(tmp_path: Path) -> None:
    corrupt = tmp_path / "broken.nc"
    corrupt.write_bytes(b"not a netcdf file")
    other = tmp_path / "other.json"
    other.write_text("{}", encoding="utf-8")
    no_axis = tmp_path / "no_axis.nc"
    PreFitRawData(target="Q05", data=_signal(), axes={}, source_type=T1_SOURCE_TYPE).save_netcdf(
        no_axis
    )

    with pytest.raises(ReanalysisInputError, match="no T1 delay sweep") as excinfo:
        analyze_t1(_request((str(corrupt), str(other), str(no_axis))))

    assert str(tmp_path) not in str(excinfo.value)


def test_no_stored_raw_data_is_an_input_error() -> None:
    with pytest.raises(ReanalysisInputError, match="no T1 delay sweep"):
        analyze_t1(_request(()))


def test_a_single_sweep_of_another_qubit_is_an_input_error(tmp_path: Path) -> None:
    path = _write_sweep(tmp_path / "q4.nc", target="Q04")

    with pytest.raises(ReanalysisInputError, match="another qubit"):
        analyze_t1(_request((path,), qid="5"))


def test_a_single_sweep_without_a_qubit_number_is_used(tmp_path: Path) -> None:
    path = _write_sweep(tmp_path / "t1.nc", target="")

    result = analyze_t1(_request((path,), qid="5"))

    assert result.outputs[0].value == pytest.approx(TAU_US, rel=0.03)


def test_the_qubits_sweep_is_picked_among_several(tmp_path: Path) -> None:
    paths = (
        _write_sweep(tmp_path / "q4.nc", target="Q04", tau_us=10.0),
        _write_sweep(tmp_path / "q5.nc", target="Q05", tau_us=TAU_US),
    )

    result = analyze_t1(_request(paths, qid="5"))

    assert result.outputs[0].value == pytest.approx(TAU_US, rel=0.03)


def test_a_t1_sweep_is_preferred_over_other_sweeps(tmp_path: Path) -> None:
    paths = (
        _write_sweep(tmp_path / "other.nc", target="Q05", tau_us=10.0, source_type="lab.Other"),
        _write_sweep(tmp_path / "t1.nc", target="Q05", tau_us=TAU_US),
    )

    result = analyze_t1(_request(paths))

    assert result.outputs[0].value == pytest.approx(TAU_US, rel=0.03)


def test_several_sweeps_without_one_for_the_qubit_are_an_input_error(tmp_path: Path) -> None:
    paths = (
        _write_sweep(tmp_path / "a.nc", target="Q04"),
        _write_sweep(tmp_path / "b.nc", target="Q06"),
    )

    with pytest.raises(ReanalysisInputError, match="several delay sweeps"):
        analyze_t1(_request(paths, qid="5"))
    with pytest.raises(ReanalysisQubitError):
        analyze_t1(_request(paths, qid="five"))


def test_offline_fit_matches_qubex_t1_data_fit(tmp_path: Path) -> None:
    pytest.importorskip("qubex")
    from qubex.experiment.models.experiment_result import T1Data
    from qubex.experiment.models.rabi_param import RabiParam

    path = _write_sweep(tmp_path / "t1.nc")
    rabi = RabiParam.nan("Q05")
    rabi.amplitude, rabi.offset, rabi.angle = (
        RABI["rabi_amplitude"],
        RABI["rabi_offset"],
        RABI["rabi_angle"],
    )
    qubex_fit = T1Data(target="Q05", data=_signal(), sweep_range=DELAYS_NS, rabi_param=rabi).fit(
        plot=False
    )

    result = analyze_t1(_request((path,)))

    # CheckT1 publishes Qubex's τ (ns) in μs.
    assert result.outputs[0].value == pytest.approx(qubex_fit["tau"] * 0.001, rel=1e-6)


def test_qubex_manifest_registers_the_t1_raw_data_analyzer() -> None:
    spec = MANIFEST.get_capability(ReanalysisSpec)

    assert spec is REANALYSIS
    reanalyzer = REANALYSIS.reanalyzer_for(T1_TASK_NAME)
    assert reanalyzer is not None
    assert reanalyzer.reads_raw_data is True
    for figure_task in ("CheckResonatorSpectroscopy", "CheckQubitSpectroscopy"):
        figure_reanalyzer = REANALYSIS.reanalyzer_for(figure_task)
        assert figure_reanalyzer is not None
        assert figure_reanalyzer.reads_raw_data is False

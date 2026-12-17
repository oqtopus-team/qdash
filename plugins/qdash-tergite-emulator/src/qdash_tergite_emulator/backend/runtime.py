"""Default Tergite session: ``tergite_tuner.run_node`` in ``MeasurementMode.dummy``.

This is the only module that imports ``tergite_tuner``, ``xarray``, or ``matplotlib``; the
backend imports it when it connects. It targets tergite-tuner 2026.10 and later, which keep the
device state in memory on their ``SessionContext``.

QDash owns the calibration state. Each run starts a fresh Tergite session whose
``calibration`` holds only the values the task resolved from the QDash database and applied
through :meth:`TergiteRuntimeSession.apply_parameters`, so a node never sees state that an
earlier run left behind. The session never calls ``tune_device``: one task runs one node.

In dummy mode Tergite still compiles every schedule for a dummy Qblox cluster, with
quantify-scheduler in 2026.10 and qblox-scheduler in 2026.12, then replaces the acquisitions
with each node's model data. The models place the resonator and the qubit at the
``VNA_frequency`` and ``VNA_f01_frequency`` priors of the device config, so the generated
device config gives every qubit its own deterministic priors.
"""

from __future__ import annotations

import contextlib
import functools
import logging
import shutil
import tempfile
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import matplotlib
import numpy as np
from tergite_tuner import NodeEnum, run_node
from tergite_tuner.backend import ExtendedTransmon
from tergite_tuner.config.types import ClusterConfig, DeviceConfig, NodeConfig, load_config
from tergite_tuner.config.types.device import DeviceConfigFile
from tergite_tuner.storage.fs.dataset import load_dataset
from tergite_tuner.utils.types.enums import MeasurementMode

from qdash_tergite_emulator.backend.adapter import NodeExecutionOutput, TergiteEmulatorOptions
from qdash_tergite_emulator.backend.compat import (
    close_element,
    scheduler_version,
    setting_value,
)
from qdash_tergite_emulator.backend.records import flatten_record, with_effective_rxy_duration
from qdash_tergite_emulator.plugin import PLUGIN

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger(__name__)

CLUSTER_NAME: Final = "qdashTergiteEmulator"
# Deterministic priors of a generated device: qubit qNN gets the NN-th slot of a 20-slot comb,
# so neighbouring qubits never share a frequency.
_PRIOR_SLOTS: Final = 20
RESONATOR_BASE_HZ: Final = 6.0e9
RESONATOR_STEP_HZ: Final = 50e6
QUBIT_BASE_HZ: Final = 4.2e9
QUBIT_STEP_HZ: Final = 80e6
ANHARMONICITY_HZ: Final = -250e6
# Local oscillators sit just above each prior, inside the Qblox RF modules' IF range.
DRIVE_LO_OFFSET_HZ: Final = 100e6
READOUT_LO_OFFSET_HZ: Final = 50e6

# Element defaults, from the upstream device_config.example.toml.
QUBIT_DEFAULTS: Final[Mapping[str, Any]] = {
    "attenuation": 12,
    "measure": {
        "acq_delay": 220e-9,
        "pulse_duration": 2.5e-6,
        "integration_time": 2.5e-6,
        "pulse_amp": 0.03,
    },
    "rxy": {"duration": 28e-9},
    "reset": {"duration": 450e-6},
}
RESONATOR_DEFAULTS: Final[Mapping[str, Any]] = {"attenuation": 10}
# Node overrides, from the upstream node_config.example.toml.
NODE_DEFAULTS: Final[Mapping[str, Any]] = {
    "resonator_spectroscopy": {"all": {"reset": {"duration": 60e-6}}},
    "qubit_01_spectroscopy": {
        "all": {"spec": {"spec_duration": 3e-6, "spec_amp": 0.03}, "reset": {"duration": 200e-6}}
    },
}


def qubit_priors(qubit: str) -> tuple[float, float]:
    """Return the generated ``(resonator, f01)`` priors of ``qubit`` in Hz."""
    slot = int(qubit[1:]) % _PRIOR_SLOTS
    return RESONATOR_BASE_HZ + slot * RESONATOR_STEP_HZ, QUBIT_BASE_HZ + slot * QUBIT_STEP_HZ


def generate_device_config(qubits: list[str]) -> DeviceConfig:
    """Return a Tergite device config holding ``qubits`` and their resonators."""
    resonators: dict[str, Any] = {"all": dict(RESONATOR_DEFAULTS)}
    transmons: dict[str, Any] = {"all": dict(QUBIT_DEFAULTS)}
    for qubit in qubits:
        resonator_hz, f01_hz = qubit_priors(qubit)
        resonators[qubit] = {"VNA_frequency": resonator_hz}
        transmons[qubit] = {
            "VNA_f01_frequency": f01_hz,
            "VNA_f12_frequency": f01_hz + ANHARMONICITY_HZ,
        }
    return DeviceConfig.model_validate(
        {"name": "qdash-tergite-emulator", "resonator": resonators, "qubit": transmons}
    )


def generate_cluster_config(qubits: list[str], device: DeviceConfig) -> ClusterConfig:
    """Return a dummy Qblox cluster wiring each qubit's drive and resonator to its own modules.

    Each qubit gets a QCM-RF module for its drive and a QRM-RF module for its readout, and
    every local oscillator sits just above the qubit's priors in ``device``.

    Raises:
        ValueError: If ``device`` lacks a qubit's VNA priors.

    """
    modules: dict[str, Any] = {}
    frequencies: dict[str, Any] = {}
    graph: list[list[str]] = []
    for index, qubit in enumerate(qubits):
        resonator_hz, f01_hz = _device_priors(device, qubit)
        drive_slot, readout_slot = str(2 * index + 1), str(2 * index + 2)
        modules[drive_slot] = {"instrument_type": "QCM_RF"}
        modules[readout_slot] = {"instrument_type": "QRM_RF"}
        graph.append([f"{CLUSTER_NAME}.module{drive_slot}.complex_output_0", f"{qubit}:mw"])
        graph.append([f"{CLUSTER_NAME}.module{readout_slot}.complex_output_0", f"{qubit}:res"])
        drive_lo = {"lo_freq": f01_hz + DRIVE_LO_OFFSET_HZ}
        frequencies[f"{qubit}:mw-{qubit}.01"] = drive_lo
        frequencies[f"{qubit}:mw-{qubit}.12"] = drive_lo
        frequencies[f"{qubit}:res-{qubit}.ro"] = {"lo_freq": resonator_hz + READOUT_LO_OFFSET_HZ}
    return ClusterConfig.model_validate(
        {
            "config_type": (
                "quantify_scheduler.backends.qblox_backend.QbloxHardwareCompilationConfig"
            ),
            "hardware_description": {
                CLUSTER_NAME: {"instrument_type": "Cluster", "ref": "internal", "modules": modules}
            },
            "hardware_options": {"modulation_frequencies": frequencies},
            "connectivity": {"graph": graph},
        }
    )


def _device_priors(device: DeviceConfig, qubit: str) -> tuple[float, float]:
    try:
        resonator_hz = float(device.resonators[qubit]["VNA_frequency"])
        f01_hz = float(device.qubits[qubit]["VNA_f01_frequency"])
    except KeyError as e:
        raise ValueError(
            f"The Tergite device config has no VNA_frequency or VNA_f01_frequency for {qubit!r}"
        ) from e
    return resonator_hz, f01_hz


@functools.cache
def tergite_default_rxy_duration() -> float:
    """Return the drive pulse duration, in s, a Tergite transmon uses when nothing sets it.

    Read from a throwaway ``ExtendedTransmon`` rather than copied, so it follows the installed
    tergite-tuner (20 ns in 2026.10 and 2026.12). The caller holds the backend's process-wide
    lock, as in 2026.10 the transmon is a QCoDeS instrument with a process-global name.
    """
    transmon = ExtendedTransmon("qdashRxyDefaultProbe")
    try:
        return setting_value(transmon.rxy.duration)
    finally:
        close_element(transmon, _qcodes_instrument_type())


def _qcodes_instrument_type() -> type | None:
    """Return the QCoDeS instrument base class, or ``None`` when QCoDeS is not installed."""
    try:
        from qcodes.instrument import Instrument
    except ImportError:
        return None
    # QCoDeS ships with tergite-tuner only, so type checking sees an unresolved import.
    return Instrument if isinstance(Instrument, type) else None


def read_s21(
    run_dir: Path, node_name: str, target: str
) -> tuple[dict[str, np.ndarray], tuple[str, ...], np.ndarray]:
    """Return the sweeps, their order, and the complex S21 of ``target`` saved in ``run_dir``.

    Tergite saves S21 split into real and imaginary parts along a trailing ``ReIm`` axis and
    names each sweep after the qubit (``ro_frequenciesq00``); the qubit suffix is dropped.

    Raises:
        FileNotFoundError: If the run saved no dataset for the node.

    """
    folders = sorted({path.parent for path in run_dir.rglob(f"dataset_{node_name}.hdf5")})
    if not folders:
        raise FileNotFoundError(f"Tergite saved no dataset_{node_name}.hdf5 under {run_dir}")
    dataset = load_dataset(node_name, folders[-1])
    try:
        variable = dataset[f"y{target}"].load()
        s21 = np.asarray(variable.isel(ReIm=0) + 1j * variable.isel(ReIm=1))
        dims = tuple(str(dim) for dim in variable.dims if dim != "ReIm")
        coords = {
            dim.removesuffix(target): np.asarray(dataset[dim].values)
            for dim in dims
            if dim in dataset.coords
        }
    finally:
        dataset.close()
    return coords, tuple(dim.removesuffix(target) for dim in dims), s21


def read_figure(run_dir: Path, node_name: str) -> bytes | None:
    """Return the analysis plot Tergite saved in ``run_dir``, or ``None`` without one."""
    for name in (f"{node_name}.png", f"{node_name}_preview.png"):
        found = sorted(run_dir.rglob(name))
        if found:
            return found[-1].read_bytes()
    return None


class TergiteRuntimeSession:
    """Runs one Tergite node per call on a fresh in-memory Tergite session."""

    def __init__(
        self,
        options: TergiteEmulatorOptions,
        *,
        device_config: DeviceConfig | None,
        cluster_config: ClusterConfig | None,
        node_config: NodeConfig,
        data_root: Path,
        owns_data_root: bool,
    ) -> None:
        self.options = options
        self._device_config = device_config
        self._cluster_config = cluster_config
        self._node_config = node_config
        self.data_root = data_root
        self._owns_data_root = owns_data_root
        self._applied: dict[str, dict[str, float]] = {}

    def apply_parameters(self, target: str, state: Mapping[str, float]) -> None:
        """Replace the QDash-supplied device state of ``target`` (Tergite paths and units)."""
        self._applied[target] = dict(state)

    def _configs(self, target: str) -> tuple[DeviceConfig, ClusterConfig]:
        device = self._device_config or generate_device_config([target])
        if target not in device.qubits or target not in device.resonators:
            raise ValueError(
                f"Qubit {target!r} is not in the Tergite device config "
                f"{self.options.device_config!r}"
            )
        cluster = self._cluster_config or generate_cluster_config([target], device)
        return device, cluster

    def run_node(self, node_name: str, target: str) -> NodeExecutionOutput:
        """Run Tergite node ``node_name`` on ``target`` in dummy mode and read its results.

        Raises:
            ValueError: If the node is unknown, or Tergite cannot compile its schedule, as when
                a value the node needs (``clock_freqs:readout``) was not applied.

        """
        node = NodeEnum(node_name)
        device, cluster = self._configs(target)
        applied = self._applied.get(target, {})
        run_dir = Path(tempfile.mkdtemp(prefix=f"{node_name}-{target}-", dir=self.data_root))
        try:
            # Tergite deletes a run folder it is told not to keep before returning, which
            # would lose the dataset and plot; this session reads them, then cleans up.
            # Qblox's dummy transport assembles each program into ./tmp.q1asm and ./tmp.hex,
            # so the node runs from run_dir and those files go with it. The working directory
            # is process-wide; the backend holds PROCESS_LOCK around every run.
            with contextlib.chdir(run_dir):
                session, _ = run_node(
                    node,
                    cluster_mode=MeasurementMode.dummy,
                    qubits=[target],
                    couplers=[],
                    device_config=device,
                    cluster_config=cluster,
                    node_config=self._node_config,
                    calibration={"transmons": {target: dict(applied)}} if applied else None,
                    data_dir=run_dir,
                    save_plot=self.options.save_plot,
                    keep_data_files=True,
                    ignore_spec=True,
                    is_recalibration=True,
                    stdout_log_level=logging.WARNING,
                )
            coords, dims, s21 = read_s21(run_dir, node_name, target)
            status = session.state.read("cs", target, node_name)
            return NodeExecutionOutput(
                node_name=node_name,
                target=target,
                transmon_result=with_effective_rxy_duration(
                    flatten_record(session.state.get_record("transmons", target)),
                    tergite_default_rxy_duration(),
                ),
                calibration_status=None if status is None else str(status),
                coords=coords,
                dims=dims,
                s21=s21,
                figure_png=read_figure(run_dir, node_name) if self.options.save_plot else None,
            )
        finally:
            if self.options.keep_data_files:
                logger.info("Tergite run files kept in %s", run_dir)
            else:
                shutil.rmtree(run_dir, ignore_errors=True)

    def version(self) -> str:
        """Return the plugin, tergite-tuner, and scheduler versions."""
        return (
            f"qdash-tergite-emulator {PLUGIN.version}, "
            f"tergite-tuner {metadata.version('tergite-tuner')}, "
            f"{scheduler_version()} (dummy mode)"
        )

    def close(self) -> None:
        """Delete the temporary data folder this session created, unless files are kept."""
        if self._owns_data_root and not self.options.keep_data_files:
            shutil.rmtree(self.data_root, ignore_errors=True)


def open_tergite_session(options: TergiteEmulatorOptions) -> TergiteRuntimeSession:
    """Load the configured Tergite config files and return a session that runs nodes.

    Config files the options name are loaded and validated here, so a bad path or schema
    fails when the backend connects rather than in the middle of a calibration.
    """
    # Tergite plots with pyplot; the QDash worker has no display and runs tasks off the main
    # thread, where an interactive backend can crash.
    matplotlib.use("Agg")
    device = (
        None
        if options.device_config is None
        else load_config(DeviceConfigFile, options.device_config).device
    )
    cluster = (
        None
        if options.cluster_config is None
        else load_config(ClusterConfig, options.cluster_config)
    )
    node = (
        NodeConfig.model_validate(dict(NODE_DEFAULTS))
        if options.node_config is None
        else load_config(NodeConfig, options.node_config)
    )
    if options.data_dir is None:
        data_root, owns = Path(tempfile.mkdtemp(prefix="qdash-tergite-")), True
    else:
        data_root, owns = Path(options.data_dir).resolve(), False
        data_root.mkdir(parents=True, exist_ok=True)
    return TergiteRuntimeSession(
        options,
        device_config=device,
        cluster_config=cluster,
        node_config=node,
        data_root=data_root,
        owns_data_root=owns,
    )

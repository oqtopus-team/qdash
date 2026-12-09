"""QibocalBackend contract, options, lifecycle, units, and parameter injection."""

from __future__ import annotations

import importlib.util
import math

import pytest
from isolation import imported_modules

from qdash.workflow.backends.registry import validate_backend_name, validate_backend_target
from qdash_qibocal import units
from qdash_qibocal.backend import MISSING_QIBOCAL_MESSAGE, QibocalBackend, QibocalOptions


def test_backend_passes_the_registry_contract():
    assert validate_backend_name(QibocalBackend.name) == "qibocal"
    assert validate_backend_target("qibocal", QibocalBackend) is QibocalBackend


def test_backend_is_database_only():
    assert QibocalBackend.config_repository_layout() is None
    assert not QibocalBackend.supports_config_sync()
    assert QibocalBackend.default_wiring_config_path("emu") is None
    assert QibocalBackend.resource_wiring_path("emu") is None
    assert not QibocalBackend.requires_mux_mapping


def test_importing_the_plugin_does_not_import_qibocal():
    modules = imported_modules(
        """
        import qdash_qibocal.backend
        import qdash_qibocal.emulator_model
        import qdash_qibocal.fits
        import qdash_qibocal.tasks
        """
    )
    assert "qdash_qibocal" in modules
    assert not modules & {"qibocal", "qibolab", "qibo"}


def test_options_default_to_the_emulator_platform():
    backend = QibocalBackend({"chip_id": "emu"})
    assert backend.options == QibocalOptions()
    assert backend.options.platform == "emulator"
    assert backend.options.nshots == 1024
    assert backend.options.relaxation_time is None
    assert not backend.is_connected


def test_options_are_read_from_backend_options():
    backend = QibocalBackend(
        {
            "backend_options": {
                "platform": "my_emulator",
                "runcard": "/platforms",
                "nshots": 256,
                "relaxation_time": 50_000,
                "qubit_map": {"0": "q0"},
            }
        }
    )
    assert backend.options == QibocalOptions(
        platform="my_emulator",
        runcard="/platforms",
        nshots=256,
        relaxation_time=50_000,
        qubit_map={"0": "q0"},
    )
    assert backend.target("0") == "q0"
    assert backend.target("1") == 1
    assert backend.target("QA") == "QA"


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"platfrom": "emulator"}, "Unknown qibocal backend_options: platfrom"),
        ({"platform": ""}, "platform must be a non-empty string"),
        ({"nshots": 0}, "nshots must be a positive integer"),
        ({"nshots": True}, "nshots must be a positive integer"),
        ({"relaxation_time": 1.5}, "relaxation_time must be a positive integer"),
        ({"runcard": 3}, "runcard must be a non-empty string"),
        ({"qubit_map": {"0": 1.5}}, "qubit_map must map qids"),
    ],
)
def test_invalid_options_are_rejected(options, message):
    with pytest.raises(ValueError, match=message):
        QibocalBackend({"backend_options": options})


def test_connect_opens_one_session_and_disconnect_closes_it(make_backend, sessions):
    backend = make_backend(platform="emu_a")
    backend.connect()
    backend.connect()
    assert backend.is_connected
    assert len(sessions) == 1
    assert sessions[0].options.platform == "emu_a"
    assert backend.version() == "fake emulator (emu_a)"
    assert backend.get_instance() is sessions[0]

    backend.disconnect()
    assert not backend.is_connected
    assert sessions[0].closed
    backend.disconnect()


def test_get_instance_connects_on_demand(make_backend, sessions):
    backend = make_backend()
    assert backend.get_instance() is sessions[0]


@pytest.mark.skipif(importlib.util.find_spec("qibocal") is not None, reason="qibocal is installed")
def test_connect_without_qibocal_asks_to_install_the_plugin():
    backend = QibocalBackend({"chip_id": "emu"})
    with pytest.raises(ImportError, match="uv pip install -e experimental/qdash-qibocal"):
        backend.connect()
    assert not backend.is_connected
    assert "qdash-qibocal" in MISSING_QIBOCAL_MESSAGE
    assert backend.version() == "qibocal (not installed)"


def test_apply_qubit_parameters_converts_to_qibolab_units(make_backend, sessions):
    backend = make_backend(qubit_map={"3": "q3"})
    backend.apply_qubit_parameters(
        "3",
        {
            "readout_frequency": 7.25,
            "qubit_frequency": 5.1,
            "pi_amplitude": 0.2,
            "pi_duration": 40.0,
            "readout_amplitude": 0.05,
        },
    )
    assert sessions[0].applied == [
        (
            "q3",
            {
                "readout_frequency": 7.25e9,
                "qubit_frequency": 5.1e9,
                "pi_amplitude": 0.2,
                "pi_duration": 40.0,
                "readout_amplitude": 0.05,
            },
        )
    ]


def test_apply_without_parameters_does_not_connect(make_backend, sessions):
    backend = make_backend()
    backend.apply_qubit_parameters("0", {})
    assert sessions == []


@pytest.mark.parametrize(
    ("parameters", "error", "message"),
    [
        ({"t1": 30.0}, ValueError, "cannot be applied to a Qibolab platform"),
        ({"qubit_frequency": math.nan}, ValueError, "must be finite"),
        ({"qubit_frequency": "5.1"}, TypeError, "must be a number"),
    ],
)
def test_apply_rejects_unsupported_or_invalid_values(make_backend, parameters, error, message):
    with pytest.raises(error, match=message):
        make_backend().apply_qubit_parameters("0", parameters)


def test_run_protocol_fills_session_defaults(make_backend, sessions):
    backend = make_backend(nshots=128, relaxation_time=20_000)
    backend.run_protocol(
        "rabi_amplitude_signal",
        ["0"],
        {"min_amp": 0.0, "max_amp": 0.4, "step_amp": 0.1, "pulse_length": 40.0, "nshots": None},
    )
    name, targets, parameters = sessions[0].runs[0]
    assert name == "rabi_amplitude_signal"
    assert targets == [0]
    assert parameters["nshots"] == 128
    assert parameters["relaxation_time"] == 20_000

    backend.run_protocol("rabi_amplitude_signal", ["0"], {**parameters, "nshots": 64})
    assert sessions[0].runs[1][2]["nshots"] == 64


def test_calibration_data_without_project_reads_nothing():
    assert QibocalBackend({"chip_id": "emu"}).calibration_data("0") == {}


def test_unit_helpers_round_trip():
    assert units.ghz_to_hz(5.1) == pytest.approx(5.1e9)
    assert units.hz_to_ghz(7.25e9) == pytest.approx(7.25)
    assert units.mhz_to_hz(20) == pytest.approx(2e7)
    assert units.ns_to_us(35_000) == pytest.approx(35.0)
    assert units.us_to_ns(35.0) == pytest.approx(35_000)
    assert units.ghz_range_to_hz((5.0, 5.2, 0.001)) == pytest.approx((5e9, 5.2e9, 1e6))
    assert list(units.hz_array_to_ghz([5e9, 6e9])) == pytest.approx([5.0, 6.0])

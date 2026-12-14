"""Unit inference and canonical-unit normalization in seed import and comparison."""

from typing import Any, cast
from unittest.mock import MagicMock

import pytest
import yaml

from qdash.api.schemas.calibration import SeedImportRequest, SeedImportSource
from qdash.api.schemas.task_file import TaskInfo
from qdash.api.services.seed_import_service import SeedImportService
from qdash.api.services.seed_units import (
    canonical_parameter_units,
    convert_seed_value,
    seed_file_unit,
    to_canonical_unit,
)
from qdash.api.services.task_file_service import TaskFileService
from qdash.common.config.metrics import load_metrics_config, metric_storage_units
from qdash.plugin_sdk import Unit

_CANONICAL_UNITS = {
    "qubit_anharmonicity": "MHz",
    "control_frequency": "GHz",
    "t1": "μs",
    "readout_amplitude": "a.u.",
}


def _service(tmp_path, stored: dict[str, dict[str, Any]] | None = None) -> SeedImportService:
    service = SeedImportService.__new__(SeedImportService)
    service._config_base = tmp_path
    service._importable_parameters = None
    service._canonical_unit_cache = dict(_CANONICAL_UNITS)
    service._activity_repo = MagicMock()
    service._activity_repo.create_activity.return_value = MagicMock(activity_id="activity-1")
    service._param_version_repo = MagicMock()
    service._relation_repo = MagicMock()
    service._user_repository = MagicMock()
    service._qubit_repo = MagicMock()
    service._qubit_repo.get_calibration_data_by_chip.return_value = stored or {}
    return service


def _write_params(tmp_path, name: str, document: dict[str, Any]) -> None:
    params_dir = tmp_path / "chip001" / "params"
    params_dir.mkdir(parents=True, exist_ok=True)
    (params_dir / f"{name}.yaml").write_text(yaml.safe_dump(document), encoding="utf-8")


def _stored_parameters(service: SeedImportService) -> dict[str, dict[str, Any]]:
    """The parameters each upsert wrote, keyed by qid."""
    qubit_repo = cast("MagicMock", service._qubit_repo)
    return {
        call.kwargs["qid"]: call.kwargs["parameters"]
        for call in qubit_repo.upsert_parameters.call_args_list
    }


@pytest.mark.parametrize("meta", [{}, {"unit": ""}, {"unit": "GHz"}])
def test_backend_anharmonicity_in_ghz_is_stored_in_mhz(tmp_path, meta: dict[str, str]) -> None:
    # Production seed files list anharmonicity in GHz, some without meta.unit.
    _write_params(tmp_path, "qubit_anharmonicity", {"meta": meta, "data": {"Q00": -0.35953}})
    service = _service(tmp_path)

    response = service.import_seeds(
        SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.BACKEND_PARAMS,
            parameters=["qubit_anharmonicity"],
        ),
        "project-001",
        "alice",
    )

    stored = _stored_parameters(service)["0"]["qubit_anharmonicity"]
    assert (stored["value"], stored["unit"]) == (-359.53, "MHz")
    assert (response.results[0].value, response.results[0].unit) == (-359.53, "MHz")
    version = cast("MagicMock", service._param_version_repo).create_version.call_args.kwargs
    assert (version["value"], version["unit"]) == (-359.53, "MHz")


@pytest.mark.parametrize(
    ("name", "meta", "value", "expected"),
    [
        ("control_frequency", {}, 5.0, (5.0, "GHz")),
        ("t1", {}, 25500.0, (25.5, "μs")),
        ("t1", {"unit": "us"}, 25.5, (25.5, "μs")),
        ("readout_amplitude", {}, 0.1, (0.1, "a.u.")),
        # A parameter no task declares keeps the unit it was given, even none.
        ("unknown_parameter", {}, 3.0, (3.0, "")),
        # A unit in another dimension is not converted on a guess.
        ("qubit_anharmonicity", {"unit": "ns"}, 4.0, (4.0, "ns")),
    ],
)
def test_backend_values_are_stored_in_the_canonical_unit(
    tmp_path, name: str, meta: dict[str, str], value: float, expected: tuple[float, str]
) -> None:
    _write_params(tmp_path, name, {"meta": meta, "data": {"Q01": value}})
    service = _service(tmp_path)

    service.import_seeds(
        SeedImportRequest(
            chip_id="chip001", source=SeedImportSource.BACKEND_PARAMS, parameters=[name]
        ),
        "project-001",
        "alice",
    )

    stored = _stored_parameters(service)["1"][name]
    assert (stored["value"], stored["unit"]) == expected


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (-210.0, (-210.0, "MHz")),
        ({"value": -210.0}, (-210.0, "MHz")),
        ({"value": -210.0, "unit": ""}, (-210.0, "MHz")),
        ({"value": -0.21, "unit": "GHz"}, (-210.0, "MHz")),
        ({"value": -210.0, "unit": "MHz"}, (-210.0, "MHz")),
    ],
)
def test_manual_values_are_stored_in_the_canonical_unit(
    tmp_path, entry: object, expected: tuple[float, str]
) -> None:
    service = _service(tmp_path)

    response = service.import_seeds(
        SeedImportRequest(
            chip_id="chip001",
            source=SeedImportSource.MANUAL,
            manual_data={"qubit_anharmonicity": {"Q02": entry}},
        ),
        "project-001",
        "alice",
    )

    stored = _stored_parameters(service)["2"]["qubit_anharmonicity"]
    assert (stored["value"], stored["unit"]) == expected
    assert (response.results[0].value, response.results[0].unit) == expected


@pytest.mark.parametrize(
    ("stored", "status"),
    [
        ({"value": -359.53, "unit": "MHz"}, "same"),
        ({"value": -0.35953, "unit": "GHz"}, "same"),
        ({"value": -190.26, "unit": "MHz"}, "different"),
        # A stored value without a unit has an unknown scale, so it never matches.
        ({"value": -0.35953, "unit": ""}, "different"),
        ({"value": -0.35953}, "different"),
        ({"value": -0.35953, "unit": "ns"}, "different"),
    ],
)
def test_compare_converts_the_stored_value_to_the_seed_unit(
    tmp_path, stored: dict[str, Any], status: str
) -> None:
    _write_params(tmp_path, "qubit_anharmonicity", {"meta": {}, "data": {"Q00": -0.35953}})
    service = _service(tmp_path, {"0": {"qubit_anharmonicity": stored}})

    result = service.compare_seed_values("chip001", "project-001", "alice")

    comparison = result.parameters["qubit_anharmonicity"]
    assert comparison.unit == "GHz"
    row = comparison.qubits["0"]
    assert row.status == status
    assert row.qdash_value == stored["value"]
    assert row.qdash_unit == stored.get("unit", "")


def test_compare_keeps_plain_equality_for_dimensionless_parameters(tmp_path) -> None:
    _write_params(tmp_path, "readout_amplitude", {"meta": {}, "data": {"Q00": 0.1}})
    service = _service(tmp_path, {"0": {"readout_amplitude": {"value": 0.1}}})

    row = service.compare_seed_values("chip001", "project-001", "alice")
    comparison = row.parameters["readout_amplitude"]

    assert comparison.unit == "a.u."
    assert comparison.qubits["0"].status == "same"


def _task(inputs: dict[str, dict[str, object]]) -> TaskInfo:
    return TaskInfo(
        name="T", class_name="T", file_path="t.py", task_type="qubit", input_parameters=inputs
    )


def test_canonical_units_come_from_task_input_declarations() -> None:
    units = canonical_parameter_units(
        [
            _task(
                {
                    "control_qubit_anharmonicity": {
                        "parameter_name": "qubit_anharmonicity",
                        "unit": "MHz",
                    }
                }
            ),
            _task({"qubit_anharmonicity": {"unit": "MHz"}, "qubit_frequency": {"unit": "GHz"}}),
            _task({"t1": {"unit": "μs"}, "count": {"unit": ""}}),
        ]
    )

    assert units == {"qubit_anharmonicity": "MHz", "qubit_frequency": "GHz", "t1": "μs"}


def test_a_parameter_declared_in_two_units_has_no_canonical_unit() -> None:
    units = canonical_parameter_units(
        [_task({"qubit_frequency": {"unit": "GHz"}}), _task({"qubit_frequency": {"unit": "MHz"}})]
    )

    assert units == {}


@pytest.mark.parametrize(
    ("declared", "canonical", "expected"),
    [
        ("", "MHz", "GHz"),
        ("  ", "μs", "ns"),
        ("", "a.u.", "a.u."),
        ("", None, ""),
        ("MHz", "MHz", "MHz"),
    ],
)
def test_seed_file_unit(declared: str, canonical: str | None, expected: str) -> None:
    assert seed_file_unit(declared, canonical) == expected


@pytest.mark.parametrize(
    ("value", "unit", "target", "expected"),
    [
        (-0.35953, "GHz", "MHz", -359.53),
        (100.0, "KHz", "MHz", 0.1),
        (25500, "ns", "μs", 25.5),
        (True, "GHz", "MHz", None),
        (float("nan"), "GHz", "MHz", None),
        ("5", "GHz", "MHz", None),
        (5.0, "", "MHz", None),
        (5.0, "ns", "MHz", None),
        (5.0, "a.u.", "a.u.", None),
    ],
)
def test_convert_seed_value(value: object, unit: str, target: str, expected: float | None) -> None:
    assert convert_seed_value(value, unit, target) == expected


def test_to_canonical_unit_keeps_values_it_cannot_convert() -> None:
    assert to_canonical_unit("n/a", "GHz", "MHz") == ("n/a", "GHz")
    assert to_canonical_unit(1.0, "GHz", None) == (1.0, "GHz")


def test_metric_units_cover_parameters_tasks_only_write() -> None:
    units = canonical_parameter_units(
        [_task({"t1": {"unit": "us"}})],
        {"t1": Unit.us, "t2_star": Unit.us, "resonator_frequency": Unit.GHz, "fidelity": None},
    )

    # "us" and "μs" are one unit, so the input declaration and the metric agree.
    assert units == {"t1": "μs", "t2_star": "μs", "resonator_frequency": "GHz"}


def test_a_metric_unit_that_disagrees_with_an_input_leaves_no_canonical_unit() -> None:
    units = canonical_parameter_units(
        [_task({"qubit_anharmonicity": {"unit": "MHz"}})], {"qubit_anharmonicity": Unit.GHz}
    )

    assert units == {}


def test_the_bundled_qubex_catalog_and_metrics_resolve_seed_parameter_units() -> None:
    tasks = TaskFileService(calibtasks_base_path=None, extra_paths=()).list_task_info("qubex")
    metrics = load_metrics_config()
    units = canonical_parameter_units(
        tasks.tasks,
        {
            **metric_storage_units(metrics.coupling_metrics),
            **metric_storage_units(metrics.qubit_metrics),
        },
    )

    assert {
        name: units.get(name)
        for name in (
            "qubit_anharmonicity",
            "t1",
            "t2_echo",
            "t2_star",
            "qubit_frequency",
            "control_frequency",
            "readout_frequency",
            "resonator_frequency",
        )
    } == {
        "qubit_anharmonicity": "MHz",
        "t1": "μs",
        "t2_echo": "μs",
        "t2_star": "μs",
        "qubit_frequency": "GHz",
        "control_frequency": "GHz",
        "readout_frequency": "GHz",
        "resonator_frequency": "GHz",
    }

"""Tests for chip repository entity model loaders and metric aggregations."""

from typing import Any

import pytest

from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.coupling import CouplingDocument
from qdash.dbmodel.hardware.qubit import QubitDocument
from qdash.plugin_sdk import Unit
from qdash.repository.chip import MongoChipRepository


def test_get_all_qubit_models_uses_project_shared_document(init_db) -> None:
    QubitDocument(
        project_id="project-1",
        username="admin",
        qid="20",
        chip_id="64Qv3",
        data={"readout_fidelity_0": {"value": 0.95}},
        system_info=SystemInfoModel(),
    ).insert()
    result = MongoChipRepository().get_all_qubit_models("project-1", "64Qv3", username="other")

    assert set(result) == {"20"}
    assert result["20"].username == "admin"
    assert "readout_fidelity_0" in result["20"].data


def test_get_all_coupling_models_uses_project_shared_document(init_db) -> None:
    CouplingDocument(
        project_id="project-1",
        username="admin",
        qid="20-21",
        chip_id="64Qv3",
        data={"zx90_gate_fidelity": {"value": 0.91}},
        system_info=SystemInfoModel(),
    ).insert()
    result = MongoChipRepository().get_all_coupling_models("project-1", "64Qv3", username="other")

    assert set(result) == {"20-21"}
    assert result["20-21"].username == "admin"
    assert "zx90_gate_fidelity" in result["20-21"].data


def _insert_chip() -> None:
    ChipDocument(
        project_id="project-1",
        username="admin",
        chip_id="64Qv3",
        size=64,
        system_info=SystemInfoModel(),
    ).insert()


def _insert_qubit(qid: str, data: dict[str, Any]) -> None:
    QubitDocument(
        project_id="project-1",
        username="admin",
        qid=qid,
        chip_id="64Qv3",
        data=data,
        system_info=SystemInfoModel(),
    ).insert()


def test_metric_heatmap_converts_legacy_ghz_and_new_khz_static_zz_to_khz(init_db) -> None:
    _insert_chip()
    for qid, record in {
        "0-1": {"value": 0.0001, "unit": "GHz"},
        "1-2": {"value": 100.0, "unit": "kHz"},
        "2-3": {"value": 0.1, "unit": "MHz"},
    }.items():
        CouplingDocument(
            project_id="project-1",
            username="admin",
            qid=qid,
            chip_id="64Qv3",
            data={"static_zz_interaction": record},
            system_info=SystemInfoModel(),
        ).insert()

    result = MongoChipRepository().aggregate_metric_heatmap(
        "project-1", "64Qv3", "static_zz_interaction", is_coupling=True, target_unit=Unit.kHz
    )

    assert result is not None
    assert result["unit"] == "kHz"
    assert result["values"] == {
        "0-1": pytest.approx(100.0),
        "1-2": pytest.approx(100.0),
        "2-3": pytest.approx(100.0),
    }


def test_metric_heatmap_without_target_unit_returns_stored_values(init_db) -> None:
    _insert_chip()
    _insert_qubit("0", {"qubit_anharmonicity": {"value": -0.33, "unit": "GHz"}})

    result = MongoChipRepository().aggregate_metric_heatmap(
        "project-1", "64Qv3", "qubit_anharmonicity"
    )

    assert result == {"values": {"0": -0.33}, "unit": "GHz"}


def test_metrics_summary_averages_mixed_anharmonicity_units_in_mhz(init_db) -> None:
    _insert_chip()
    _insert_qubit(
        "0",
        {
            "qubit_anharmonicity": {"value": -0.33, "unit": "GHz"},
            "qubit_frequency": {"value": 7.0, "unit": "GHz"},
        },
    )
    _insert_qubit(
        "1",
        {
            "qubit_anharmonicity": {"value": -310.0, "unit": "MHz"},
            "qubit_frequency": {"value": 8.0, "unit": "GHz"},
        },
    )
    _insert_qubit("2", {"qubit_frequency": {"value": 9.0, "unit": "GHz"}})

    result = MongoChipRepository().aggregate_metrics_summary(
        "project-1",
        "64Qv3",
        ["qubit_anharmonicity", "qubit_frequency", "t1"],
        target_units={"qubit_anharmonicity": Unit.MHz, "qubit_frequency": None, "t1": Unit.us},
    )

    assert result is not None
    assert result["qubit_count"] == 3
    assert result["averages"]["qubit_anharmonicity"] == pytest.approx(-320.0)
    assert result["averages"]["qubit_frequency"] == pytest.approx(8.0)
    assert result["averages"]["t1"] is None


def test_metric_heatmap_drops_incompatible_units_and_non_numeric_values(init_db) -> None:
    _insert_chip()
    _insert_qubit("0", {"qubit_anharmonicity": {"value": -300.0, "unit": "ns"}})
    _insert_qubit("1", {"qubit_anharmonicity": {"value": "bad", "unit": "MHz"}})
    _insert_qubit("2", {"qubit_anharmonicity": {"value": True, "unit": "MHz"}})
    _insert_qubit("3", {"qubit_anharmonicity": {"value": -0.3, "unit": "GHz"}})
    # A seed import without a unit stored GHz values; their scale is unknown, so they are
    # dropped rather than shown as -0.35953 MHz.
    _insert_qubit("4", {"qubit_anharmonicity": {"value": -0.35953, "unit": ""}})
    _insert_qubit("5", {"qubit_anharmonicity": {"value": -0.35953}})

    result = MongoChipRepository().aggregate_metric_heatmap(
        "project-1", "64Qv3", "qubit_anharmonicity", target_unit=Unit.MHz
    )

    assert result is not None
    assert result["unit"] == "MHz"
    assert result["values"] == {
        "0": None,
        "1": None,
        "2": None,
        "3": pytest.approx(-300.0),
        "4": None,
        "5": None,
    }


def test_metrics_summary_skips_incompatible_and_missing_units(init_db) -> None:
    _insert_chip()
    _insert_qubit("0", {"qubit_anharmonicity": {"value": -0.3, "unit": "GHz"}})
    _insert_qubit("1", {"qubit_anharmonicity": {"value": 100.0, "unit": "ns"}})
    _insert_qubit("2", {"qubit_anharmonicity": {"value": -0.35953, "unit": ""}})
    _insert_qubit("3", {"qubit_anharmonicity": {"value": -320.0, "unit": "MHz"}})

    result = MongoChipRepository().aggregate_metrics_summary(
        "project-1",
        "64Qv3",
        ["qubit_anharmonicity"],
        target_units={"qubit_anharmonicity": Unit.MHz},
    )

    assert result is not None
    assert result["averages"]["qubit_anharmonicity"] == pytest.approx(-310.0)


def test_metrics_summary_of_only_incompatible_units_is_none(init_db) -> None:
    _insert_chip()
    _insert_qubit("0", {"qubit_anharmonicity": {"value": 100.0, "unit": "ns"}})

    result = MongoChipRepository().aggregate_metrics_summary(
        "project-1",
        "64Qv3",
        ["qubit_anharmonicity"],
        target_units={"qubit_anharmonicity": Unit.MHz},
    )

    assert result is not None
    assert result["averages"]["qubit_anharmonicity"] is None


def test_metric_heatmap_reads_legacy_khz_spelling(init_db) -> None:
    _insert_chip()
    CouplingDocument(
        project_id="project-1",
        username="admin",
        qid="0-1",
        chip_id="64Qv3",
        data={"static_zz_interaction": {"value": 100.0, "unit": "KHz"}},
        system_info=SystemInfoModel(),
    ).insert()

    result = MongoChipRepository().aggregate_metric_heatmap(
        "project-1", "64Qv3", "static_zz_interaction", is_coupling=True, target_unit=Unit.kHz
    )

    assert result is not None
    assert result["values"] == {"0-1": pytest.approx(100.0)}


def test_metrics_summary_reads_qubits_in_one_facet_aggregation(init_db, monkeypatch) -> None:
    _insert_chip()
    _insert_qubit("0", {"t1": {"value": 10.0, "unit": "us"}})
    _insert_qubit("1", {"t1": {"value": 30.0, "unit": "us"}})
    pipelines: list[list[dict[str, Any]]] = []
    aggregate = QubitDocument.aggregate

    def recording(pipeline: list[dict[str, Any]], *args: Any, **kwargs: Any) -> Any:
        pipelines.append(pipeline)
        return aggregate(pipeline, *args, **kwargs)

    monkeypatch.setattr(QubitDocument, "aggregate", recording)
    repo = MongoChipRepository()

    summary = repo.aggregate_metrics_summary("project-1", "64Qv3", ["t1", "t2_echo"])
    counts_only = repo.aggregate_metrics_summary("project-1", "64Qv3")

    assert summary == {"qubit_count": 2, "averages": {"t1": pytest.approx(20.0), "t2_echo": None}}
    assert counts_only == {"qubit_count": 2, "averages": {}}
    assert len(pipelines) == 2
    assert set(pipelines[0][1]["$facet"]) == {"count", "metrics"}
    assert set(pipelines[1][1]["$facet"]) == {"count"}


def test_metrics_summary_of_chip_without_qubits_or_chip(init_db) -> None:
    _insert_chip()
    repo = MongoChipRepository()

    assert repo.aggregate_metrics_summary("project-1", "64Qv3", ["t1"]) == {
        "qubit_count": 0,
        "averages": {},
    }
    assert repo.aggregate_metrics_summary("project-1", "missing", ["t1"]) is None

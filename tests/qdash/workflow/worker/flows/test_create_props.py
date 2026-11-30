from types import SimpleNamespace
from unittest.mock import Mock

from ruamel.yaml.comments import CommentedMap

from qdash.common.config.loader import ConfigLoader
from qdash.workflow.worker.flows.push_props.create_props import (
    _normalize_qubit_data,
    get_chip_properties,
    merge_properties,
)


def test_normalize_qubit_data_maps_legacy_anharmonicity() -> None:
    legacy = {"anharmonicity": {"value": -0.3, "unit": "GHz"}}

    normalized = _normalize_qubit_data(legacy)

    assert normalized == {"qubit_anharmonicity": legacy["anharmonicity"]}


def test_normalize_qubit_data_prefers_canonical_anharmonicity() -> None:
    canonical = {"value": -0.31, "unit": "GHz"}
    data = {
        "qubit_anharmonicity": canonical,
        "anharmonicity": {"value": -0.3, "unit": "GHz"},
    }

    normalized = _normalize_qubit_data(data)

    assert normalized == {"qubit_anharmonicity": canonical}


def test_export_keeps_paired_irb_and_original_fidelities_under_distinct_keys() -> None:
    backend = Mock(config={"chip_id": "2Q"})
    backend.get_instance.return_value.get_qubit_label.side_effect = lambda qid: f"Q{qid:02d}"
    qubits = {
        "0": SimpleNamespace(
            data={
                "x90_gate_fidelity": {"value": 0.98},
                "x90_gate_fidelity_v2": {"value": 0.99},
                "x180_gate_fidelity_v2": {"value": 0.995},
            }
        )
    }
    couplings = {"0-1": SimpleNamespace(data={"zx90_gate_fidelity_v2": {"value": 0.97}})}

    properties, _ = get_chip_properties(qubits, couplings, backend)
    exported = merge_properties(CommentedMap(), properties, chip_id="2Q")["2Q"]

    assert exported["x90_gate_fidelity"]["Q00"] == 0.98
    assert exported["x90_gate_fidelity_v2"]["Q00"] == 0.99
    assert exported["x180_gate_fidelity_v2"]["Q00"] == 0.995
    assert exported["zx90_gate_fidelity_v2"]["Q00-Q01"] == 0.97
    workflow_config = ConfigLoader.load_workflow()
    for metric in ("x90_gate_fidelity_v2", "x180_gate_fidelity_v2", "zx90_gate_fidelity_v2"):
        filename = workflow_config["params_updater"]["parameter_file_map"][metric]
        assert filename == f"{metric}.yaml"
        assert filename in workflow_config["github"]["params_file_names"]

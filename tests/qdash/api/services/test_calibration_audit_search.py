import pytest

from qdash.api.services.calibration_audit_search import measure


@pytest.mark.parametrize(
    ("version", "error"),
    [("", 0.005), ("_v2", 0.0)],
)
def test_measure_reports_zx90_fidelity_from_either_benchmark(version: str, error: float) -> None:
    name = "ZX90InterleavedRandomizedBenchmarking" + ("V2" if version else "")
    task = {
        "task_id": "irb",
        "execution_id": "execution",
        "name": name,
        "status": "completed",
        "output_parameters": {
            f"zx90_gate_fidelity{version}": {"value": 0.99, "error": error},
        },
    }

    fidelity = measure(None, [], [task]).gate_fidelity

    assert fidelity is not None
    assert fidelity.value == 0.99
    assert fidelity.error == error
    assert fidelity.task_name == name
    assert fidelity.task_id == "irb"

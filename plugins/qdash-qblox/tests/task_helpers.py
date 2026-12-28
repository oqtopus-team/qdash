"""Helpers the task tests share: the task runner's call sequence and stored calibration."""

from __future__ import annotations


def execute(task, backend, qid="0"):
    """Drive the steps the QDash task runner calls for one qid."""
    task.resolve_inputs(backend, qid)
    task.prepare_run(backend, qid)
    run = task.run(backend, qid)
    raw = task.extract_raw_data(backend, qid, run)
    post = task.postprocess(backend, qid, run)
    return run, raw, post


class StoredCalibration:
    """Stored calibration of each qid, shaped like QubitDocument.data."""

    def __init__(self, data: dict[str, dict[str, dict[str, object]]] | None = None) -> None:
        self.data = {} if data is None else data

    def get_qubit_calibration_data(self, qid: str) -> dict[str, dict[str, object]]:
        return self.data.get(qid, {})

    def get_coupling_calibration_data(self, qid: str) -> dict[str, dict[str, object]]:
        return {}

    def store(self, qid: str, outputs) -> None:
        """Store accepted outputs the way QDash's database would."""
        entry = self.data.setdefault(qid, {})
        for name, parameter in outputs.items():
            entry[name] = {"value": parameter.value, "unit": parameter.unit}

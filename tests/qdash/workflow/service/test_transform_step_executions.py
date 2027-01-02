"""The keys a run's steps are recorded under."""

from __future__ import annotations

from qdash.datamodel.step_record import step_keys


def test_step_keys_keep_repeated_transforms_apart() -> None:
    assert step_keys(
        [
            ("check", "check"),
            ("filter_by_status", None),
            ("filter_by_t1", None),
            ("filter_by_status", None),
            ("generate_cr_schedule", None),
        ]
    ) == [
        "check",
        "filter_by_status_2",
        "filter_by_t1",
        "filter_by_status_4",
        "generate_cr_schedule",
    ]
    # A transform never takes a calibration step's ID.
    assert step_keys([("filter_by_status", "filter_by_status"), ("filter_by_status", None)]) == [
        "filter_by_status",
        "filter_by_status_2",
    ]

from datetime import UTC, datetime

from qdash.workflow.engine.execution.models import ExecutionNote, StageResult


def test_from_dict_loads_legacy_stage_without_timestamp() -> None:
    note = ExecutionNote.from_dict(
        {"stage_results": {"missing": {"result": {"ok": True}}, "empty": {"timestamp": ""}}}
    )

    assert note.stage_results["missing"] == StageResult(result={"ok": True}, timestamp=None)
    assert note.stage_results["empty"] == StageResult(result={}, timestamp=None)


def test_from_dict_round_trips_known_and_extra_fields() -> None:
    timestamp = datetime(2026, 12, 3, tzinfo=UTC)
    data = {
        "stage_results": {"one_qubit": {"result": {"q0": "done"}, "timestamp": timestamp}},
        "github_push_results": {"params": "abc123"},
        "config_commit_id": "deadbeef",
        "custom_key": 1,
    }

    note = ExecutionNote.from_dict(data)

    assert note.extra == {"custom_key": 1}
    assert note.to_dict() == data


def test_from_dict_skips_malformed_stage_entries() -> None:
    note = ExecutionNote.from_dict({"stage_results": {"bad": "not-a-dict"}})

    assert note.stage_results == {}

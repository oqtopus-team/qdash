"""Tests for calibration session reads, list filters, and conditional admission writes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from qdash.datamodel.calibration_session import (
    CalibrationChildKind,
    CalibrationChildReservation,
    CalibrationSessionCloseOrigin,
    CalibrationSessionOrigin,
    CalibrationSessionStatus,
)
from qdash.repository.calibration_session import (
    AutomaticClose,
    CalibrationSessionRecord,
    ManualClose,
    MongoCalibrationSessionRepository,
    SessionListFilter,
)

BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _session(
    session_id: str,
    *,
    project_id: str = "proj-1",
    chip_id: str = "chip-1",
    created_by: str = "alice",
    origin: CalibrationSessionOrigin = CalibrationSessionOrigin.MANUAL,
    minutes: int = 0,
) -> CalibrationSessionRecord:
    at = BASE + timedelta(minutes=minutes)
    return CalibrationSessionRecord(
        calibration_session_id=session_id,
        project_id=project_id,
        chip_id=chip_id,
        objective=f"objective {session_id}",
        created_by=created_by,
        origin=origin,
        created_at=at,
        updated_at=at,
    )


def _reservation(reservation_id: str = "csr-1") -> CalibrationChildReservation:
    return CalibrationChildReservation(
        reservation_id=reservation_id,
        kind=CalibrationChildKind.RUN,
        child_id=f"run-of-{reservation_id}",
        reserved_by="alice",
        reserved_at=BASE,
    )


def _stored(session_id: str) -> CalibrationSessionRecord:
    stored = MongoCalibrationSessionRepository().find("proj-1", session_id)
    assert stored is not None
    return stored


def test_list_page_filters_and_orders_newest_first(init_db: Any) -> None:
    repo = MongoCalibrationSessionRepository()
    repo.insert(_session("cs-old", minutes=0))
    repo.insert(_session("cs-new", minutes=5))
    repo.insert(_session("cs-bob", created_by="bob", minutes=3))
    repo.insert(_session("cs-other-chip", chip_id="chip-2", minutes=4))
    repo.insert(_session("cs-other-project", project_id="proj-2", minutes=6))

    everything = repo.list_page("proj-1", SessionListFilter(), skip=0, limit=10)
    alice_chip_1 = repo.list_page(
        "proj-1", SessionListFilter(chip_id="chip-1", created_by="alice"), skip=0, limit=10
    )
    second = repo.list_page("proj-1", SessionListFilter(), skip=1, limit=1)

    assert [s.calibration_session_id for s in everything] == [
        "cs-new",
        "cs-other-chip",
        "cs-bob",
        "cs-old",
    ]
    assert [s.calibration_session_id for s in alice_chip_1] == ["cs-new", "cs-old"]
    assert [s.calibration_session_id for s in second] == ["cs-other-chip"]


def test_a_manual_origin_filter_also_matches_sessions_recorded_without_origin(
    init_db: Any,
) -> None:
    repo = MongoCalibrationSessionRepository()
    repo.insert(_session("cs-auto", origin=CalibrationSessionOrigin.AUTOMATIC, minutes=2))
    repo.insert(_session("cs-manual", minutes=1))
    collection = CalibrationSessionRecord.get_collection()
    collection.insert_one(
        {**_session("cs-legacy").model_dump(exclude={"id", "origin"}), "created_at": BASE}
    )

    manual = repo.list_page(
        "proj-1",
        SessionListFilter(origins=[CalibrationSessionOrigin.MANUAL]),
        skip=0,
        limit=10,
    )
    automatic = repo.list_page(
        "proj-1",
        SessionListFilter(origins=[CalibrationSessionOrigin.AUTOMATIC]),
        skip=0,
        limit=10,
    )
    closed = repo.list_page(
        "proj-1",
        SessionListFilter(statuses=[CalibrationSessionStatus.CLOSED]),
        skip=0,
        limit=10,
    )

    assert [s.calibration_session_id for s in manual] == ["cs-manual", "cs-legacy"]
    assert [s.calibration_session_id for s in automatic] == ["cs-auto"]
    assert closed == []


def test_list_open_automatic_reads_the_least_recently_checked_first(init_db: Any) -> None:
    repo = MongoCalibrationSessionRepository()
    automatic = CalibrationSessionOrigin.AUTOMATIC
    repo.insert(_session("cs-a", origin=automatic, minutes=0))
    repo.insert(_session("cs-b", origin=automatic, minutes=1))
    repo.insert(_session("cs-manual", minutes=2))
    repo.mark_checked("proj-1", "cs-a", BASE + timedelta(hours=1))

    due = repo.list_open_automatic(limit=10)

    assert [s.calibration_session_id for s in due] == ["cs-b", "cs-a"]
    assert _stored("cs-a").lifecycle_checked_at is not None
    assert [s.calibration_session_id for s in repo.list_open_automatic(limit=1)] == ["cs-b"]


def test_projected_reads_return_only_the_rows_fields(init_db: Any) -> None:
    repo = MongoCalibrationSessionRepository()
    repo.insert(_session("cs-1"))
    repo.insert(_session("cs-2", chip_id="chip-2"))
    repo.insert(_session("cs-3", project_id="proj-2"))

    rows = repo.list_chip_rows("proj-1", "chip-1")
    refs = repo.list_refs("proj-1", ["cs-1", "cs-2", "cs-3"])

    assert [row["calibration_session_id"] for row in rows] == ["cs-1"]
    assert set(rows[0]) == {
        "calibration_session_id",
        "chip_id",
        "objective",
        "status",
        "origin",
        "created_by",
        "created_at",
        "closed_at",
    }
    assert sorted(ref["calibration_session_id"] for ref in refs) == ["cs-1", "cs-2"]
    assert all(
        set(ref) == {"calibration_session_id", "chip_id", "objective", "status"} for ref in refs
    )


def test_a_reservation_is_counted_while_open_and_removed_once(init_db: Any) -> None:
    repo = MongoCalibrationSessionRepository()
    repo.insert(_session("cs-1"))

    assert repo.reserve_child("proj-1", "cs-1", _reservation("csr-1"))
    stored = _stored("cs-1")
    assert stored.child_count == 1
    assert [r.reservation_id for r in stored.pending_children] == ["csr-1"]

    at = BASE + timedelta(minutes=1)
    assert repo.remove_reservation("proj-1", "cs-1", "csr-1", admit=True, at=at)
    assert not repo.remove_reservation("proj-1", "cs-1", "csr-1", admit=False, at=at)
    stored = _stored("cs-1")
    assert stored.pending_children == []
    assert stored.admitted_reservation_ids == ["csr-1"]
    assert not repo.reserve_child("proj-2", "cs-1", _reservation("csr-2"))


def test_a_reservation_stored_with_the_legacy_run_kind_is_read_as_run(init_db: Any) -> None:
    repo = MongoCalibrationSessionRepository()
    repo.insert(_session("cs-1"))
    assert repo.reserve_child("proj-1", "cs-1", _reservation())
    CalibrationSessionRecord.get_collection().update_one(
        {"calibration_session_id": "cs-1"}, {"$set": {"pending_children.0.kind": "pipeline_run"}}
    )
    [reservation] = _stored("cs-1").pending_children
    assert reservation.kind is CalibrationChildKind.RUN


def test_a_manual_close_fails_when_a_child_was_reserved_after_the_read(init_db: Any) -> None:
    repo = MongoCalibrationSessionRepository()
    repo.insert(_session("cs-1"))
    repo.reserve_child("proj-1", "cs-1", _reservation("csr-1"))
    close = ManualClose(
        closed_at=BASE,
        closed_by="alice",
        closing_note="done",
        child_count=0,
        pending_count=0,
    )

    assert not repo.close_manual("proj-1", "cs-1", close)
    assert _stored("cs-1").status == CalibrationSessionStatus.OPEN

    unknown = _reservation("csr-1")
    assert repo.close_manual(
        "proj-1",
        "cs-1",
        ManualClose(
            closed_at=BASE,
            closed_by="alice",
            closing_note="done",
            child_count=1,
            pending_count=1,
            unknown_runs=["run-x"],
            unknown_starts=[unknown],
        ),
    )
    stored = _stored("cs-1")
    assert stored.status == CalibrationSessionStatus.CLOSED
    assert stored.close_origin == CalibrationSessionCloseOrigin.MANUAL
    assert stored.closed_by == "alice"
    assert stored.pending_children == []
    assert stored.closed_with_unknown_runs == ["run-x"]
    assert [r.reservation_id for r in stored.closed_with_unknown_starts] == ["csr-1"]
    assert not repo.reserve_child("proj-1", "cs-1", _reservation("csr-2"))


def test_an_automatic_close_needs_an_open_automatic_session_without_reservations(
    init_db: Any,
) -> None:
    repo = MongoCalibrationSessionRepository()
    repo.insert(_session("cs-manual"))
    repo.insert(_session("cs-auto", origin=CalibrationSessionOrigin.AUTOMATIC))
    close = AutomaticClose(
        closed_at=BASE, closed_by="system:auto-close", closing_note="ended", child_count=0
    )

    assert not repo.close_automatic("proj-1", "cs-manual", close)
    repo.reserve_child("proj-1", "cs-auto", _reservation("csr-1"))
    assert not repo.close_automatic(
        "proj-1",
        "cs-auto",
        AutomaticClose(closed_at=BASE, closed_by="system", closing_note="ended", child_count=1),
    )
    repo.remove_reservation("proj-1", "cs-auto", "csr-1", admit=False, at=BASE)
    assert repo.close_automatic(
        "proj-1",
        "cs-auto",
        AutomaticClose(closed_at=BASE, closed_by="system", closing_note="ended", child_count=1),
    )
    stored = _stored("cs-auto")
    assert stored.status == CalibrationSessionStatus.CLOSED
    assert stored.close_origin == CalibrationSessionCloseOrigin.AUTOMATIC
    assert stored.closing_note == "ended"
    assert stored.lifecycle_checked_at is not None

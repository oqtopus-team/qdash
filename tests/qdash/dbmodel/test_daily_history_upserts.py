"""Daily chip, qubit, and coupling history records are written with one atomic upsert.

Each ``create_history`` must issue a single ``findAndModify`` on the daily key and never
read the document first. Qubit and coupling history have a unique daily index, so concurrent
first-of-day writers cannot race into a ``DuplicateKeyError``. Chip history's unique index is
shadowed by ``init_odm``; its record is kept single by updating in place instead of inserting.
"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import wraps
from threading import RLock, local
from typing import Any

import pytest
from pydantic import ValidationError
from pymongo.database import Database

from qdash.datamodel.coupling import CouplingModel
from qdash.datamodel.qubit import QubitModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.hardware.chip import ChipDocument
from qdash.dbmodel.hardware.chip_history import ChipHistoryDocument
from qdash.dbmodel.hardware.coupling_history import CouplingHistoryDocument
from qdash.dbmodel.hardware.qubit_history import QubitHistoryDocument

_COMMANDS = ("insert_one", "find_one", "find", "update_one", "find_one_and_update", "replace_one")


@pytest.fixture
def commands(init_db: Database[Any], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every command on the history collections; make each write atomic.

    mongomock runs an upsert in several steps, so a lock gives it MongoDB's per-document
    atomicity for the threaded tests.
    """
    calls: list[str] = []
    lock = RLock()
    depth = local()

    def recording(name: str, method: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(method)
        def call(*args: Any, **kwargs: Any) -> Any:
            # mongomock implements one command through others; count only the outer one.
            outer = getattr(depth, "value", 0) == 0
            if outer:
                calls.append(name)
            depth.value = getattr(depth, "value", 0) + 1
            try:
                with lock:
                    return method(*args, **kwargs)
            finally:
                depth.value -= 1

        return call

    for model in (ChipHistoryDocument, QubitHistoryDocument, CouplingHistoryDocument):
        collection = init_db[model.Settings.name]
        for name in _COMMANDS:
            monkeypatch.setattr(collection, name, recording(name, getattr(collection, name)))
    return calls


def _chip(size: int = 64, username: str = "alice") -> ChipDocument:
    return ChipDocument(
        project_id="p1",
        chip_id="chip-1",
        user_id="u-alice",
        username=username,
        size=size,
        installed_at=datetime(2026, 1, 1, tzinfo=UTC),
        system_info=SystemInfoModel(),
    )


def _qubit(t1: float, username: str = "alice") -> QubitModel:
    return QubitModel(
        project_id="p1",
        user_id="u-alice",
        username=username,
        qid="0",
        status="active",
        chip_id="chip-1",
        data={"t1": {"value": t1}},
    )


def _coupling(fidelity: float, username: str = "alice") -> CouplingModel:
    return CouplingModel(
        project_id="p1",
        user_id="u-alice",
        username=username,
        qid="0-1",
        status="active",
        chip_id="chip-1",
        data={"cz_fidelity": {"value": fidelity}},
    )


class TestChipHistory:
    def test_first_write_of_the_day_creates_the_record(self, commands: list[str]) -> None:
        stored = ChipHistoryDocument.create_history(_chip())

        assert stored.id is not None
        assert stored.username == "alice"
        assert stored.size == 64
        assert commands == ["find_one_and_update"]

    def test_later_writes_update_in_place_and_keep_the_creator(self, commands: list[str]) -> None:
        first = ChipHistoryDocument.create_history(_chip())
        commands.clear()

        second = ChipHistoryDocument.create_history(_chip(size=144, username="bob"))

        assert commands == ["find_one_and_update"]
        assert second.id == first.id
        assert second.size == 144
        assert second.username == "alice"
        assert ChipHistoryDocument.find_all().count() == 1


class TestQubitHistory:
    def test_later_writes_refresh_data_and_keep_system_info(self, commands: list[str]) -> None:
        first = QubitHistoryDocument.create_history(_qubit(10.0))
        commands.clear()

        second = QubitHistoryDocument.create_history(_qubit(12.0, username="bob"))

        assert commands == ["find_one_and_update"]
        assert second.id == first.id
        assert second.data == {"t1": {"value": 12.0}}
        assert second.username == "bob"
        assert second.system_info == first.system_info
        assert QubitHistoryDocument.find_all().count() == 1

    def test_concurrent_first_writers_share_one_record(self, commands: list[str]) -> None:
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = set(
                pool.map(
                    lambda i: QubitHistoryDocument.create_history(_qubit(float(i))).id, range(32)
                )
            )

        assert len(ids) == 1
        assert QubitHistoryDocument.find_all().count() == 1
        assert set(commands) == {"find_one_and_update"}

    def test_missing_username_is_rejected_before_writing(self, commands: list[str]) -> None:
        qubit = _qubit(10.0).model_copy(update={"username": None})

        with pytest.raises(ValueError, match="username is required"):
            QubitHistoryDocument.create_history(qubit)

        assert commands == []


class TestCouplingHistory:
    def test_later_writes_refresh_data_and_keep_system_info(self, commands: list[str]) -> None:
        first = CouplingHistoryDocument.create_history(_coupling(0.99))
        commands.clear()

        second = CouplingHistoryDocument.create_history(_coupling(0.995))

        assert commands == ["find_one_and_update"]
        assert second.id == first.id
        assert second.data == {"cz_fidelity": {"value": 0.995}}
        assert second.system_info == first.system_info
        assert CouplingHistoryDocument.find_all().count() == 1

    def test_concurrent_first_writers_share_one_record(self, commands: list[str]) -> None:
        with ThreadPoolExecutor(max_workers=8) as pool:
            ids = set(
                pool.map(
                    lambda i: CouplingHistoryDocument.create_history(_coupling(i / 100)).id,
                    range(32),
                )
            )

        assert len(ids) == 1
        assert CouplingHistoryDocument.find_all().count() == 1
        assert set(commands) == {"find_one_and_update"}


@pytest.mark.parametrize("missing", ["project_id", "chip_id"])
@pytest.mark.parametrize(
    ("write", "model"),
    [
        (QubitHistoryDocument.create_history, _qubit(10.0)),
        (CouplingHistoryDocument.create_history, _coupling(0.99)),
    ],
    ids=["qubit", "coupling"],
)
def test_invalid_identifiers_are_rejected_before_writing(
    init_db: Database[Any],
    commands: list[str],
    write: Callable[[Any], Any],
    model: QubitModel | CouplingModel,
    missing: str,
) -> None:
    entity = model.model_copy(update={missing: None})

    with pytest.raises(ValidationError):
        write(entity)

    assert commands == []
    assert init_db[QubitHistoryDocument.Settings.name].count_documents({}) == 0
    assert init_db[CouplingHistoryDocument.Settings.name].count_documents({}) == 0


@pytest.mark.parametrize("field", ["project_id", "username"])
def test_invalid_chip_is_rejected_before_writing(
    init_db: Database[Any], commands: list[str], field: str
) -> None:
    chip = _chip().model_copy(update={field: None})

    with pytest.raises(ValidationError):
        ChipHistoryDocument.create_history(chip)

    assert commands == []
    assert init_db[ChipHistoryDocument.Settings.name].count_documents({}) == 0

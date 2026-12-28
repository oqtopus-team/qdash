"""Tests for MongoExecutionLockRepository."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest

from qdash.dbmodel.execution.execution_lock import ExecutionLockDocument
from qdash.repository.execution_lock import MongoExecutionLockRepository
from qdash.repository.inmemory.execution_lock import InMemoryExecutionLockRepository

if TYPE_CHECKING:
    from qdash.repository.protocols import ExecutionLockRepository

PROJECT_ID = "proj-1"


def _reload_lock(project_id: str = PROJECT_ID) -> ExecutionLockDocument | None:
    """Reload the ExecutionLockDocument for the given project_id from the database."""
    return ExecutionLockDocument.find_one({"project_id": project_id}).run()


def test_lock_with_execution_id_stores_locked_and_owner(init_db: object) -> None:
    """lock(project_id, execution_id) stores locked=True and records the owning execution."""
    repo = MongoExecutionLockRepository()

    repo.lock(project_id=PROJECT_ID, execution_id="exec-1")

    doc = _reload_lock()
    assert doc is not None
    assert doc.locked is True
    assert doc.execution_id == "exec-1"


def test_lock_without_execution_id_leaves_owner_none(init_db: object) -> None:
    """lock(project_id) without an execution_id leaves the owner as None."""
    repo = MongoExecutionLockRepository()

    repo.lock(project_id=PROJECT_ID)

    doc = _reload_lock()
    assert doc is not None
    assert doc.locked is True
    assert doc.execution_id is None


def test_unlock_clears_locked_and_owner(init_db: object) -> None:
    """unlock(project_id) clears both the locked flag and the recorded owner."""
    repo = MongoExecutionLockRepository()
    repo.lock(project_id=PROJECT_ID, execution_id="exec-1")

    repo.unlock(project_id=PROJECT_ID)

    doc = _reload_lock()
    assert doc is not None
    assert doc.locked is False
    assert doc.execution_id is None


def test_is_locked_reflects_lock_state(init_db: object) -> None:
    """is_locked() reflects whether the project is currently locked."""
    repo = MongoExecutionLockRepository()

    assert repo.is_locked(project_id=PROJECT_ID) is False

    repo.lock(project_id=PROJECT_ID, execution_id="exec-1")
    assert repo.is_locked(project_id=PROJECT_ID) is True

    repo.unlock(project_id=PROJECT_ID)
    assert repo.is_locked(project_id=PROJECT_ID) is False


def test_try_lock_acquires_a_free_lock_and_records_the_owner(init_db: object) -> None:
    """try_lock takes a free lock and records the execution that owns it."""
    repo = MongoExecutionLockRepository()

    assert repo.try_lock(project_id=PROJECT_ID, execution_id="exec-1") is True

    doc = _reload_lock()
    assert doc is not None
    assert doc.locked is True
    assert doc.execution_id == "exec-1"


def test_try_lock_refuses_a_held_lock_and_leaves_the_owner_alone(init_db: object) -> None:
    """A second try_lock is refused and does not overwrite the current owner."""
    repo = MongoExecutionLockRepository()
    repo.try_lock(project_id=PROJECT_ID, execution_id="exec-1")

    assert repo.try_lock(project_id=PROJECT_ID, execution_id="exec-2") is False

    doc = _reload_lock()
    assert doc is not None
    assert doc.locked is True
    assert doc.execution_id == "exec-1"


def test_try_lock_reacquires_a_lock_owned_by_the_same_execution(init_db: object) -> None:
    """The owning execution can take the lock again, which is how a flow adopts it."""
    repo = MongoExecutionLockRepository()
    repo.try_lock(project_id=PROJECT_ID, execution_id="exec-1")

    assert repo.try_lock(project_id=PROJECT_ID, execution_id="exec-1") is True

    doc = _reload_lock()
    assert doc is not None
    assert doc.locked is True
    assert doc.execution_id == "exec-1"


def test_try_lock_succeeds_again_after_unlock(init_db: object) -> None:
    """Releasing the lock lets the next execution take it."""
    repo = MongoExecutionLockRepository()
    repo.try_lock(project_id=PROJECT_ID, execution_id="exec-1")
    repo.unlock(project_id=PROJECT_ID)

    assert repo.try_lock(project_id=PROJECT_ID, execution_id="exec-2") is True

    doc = _reload_lock()
    assert doc is not None
    assert doc.execution_id == "exec-2"


def test_try_lock_is_scoped_to_the_project(init_db: object) -> None:
    """A lock held by one project does not block another."""
    repo = MongoExecutionLockRepository()
    repo.try_lock(project_id=PROJECT_ID, execution_id="exec-1")

    assert repo.try_lock(project_id="proj-2", execution_id="exec-2") is True


def test_non_conflicting_resource_claims_run_concurrently(init_db: object) -> None:
    repo = MongoExecutionLockRepository()

    assert repo.try_lock(PROJECT_ID, "exec-1", "chip-1", ("mux:0",), False)
    assert repo.try_lock(PROJECT_ID, "exec-2", "chip-1", ("mux:1",), False)

    doc = _reload_lock()
    assert doc is not None
    assert {claim.execution_id for claim in doc.claims} == {"exec-1", "exec-2"}


def test_overlapping_resource_claim_is_rejected(init_db: object) -> None:
    repo = MongoExecutionLockRepository()

    assert repo.try_lock(PROJECT_ID, "exec-1", "chip-1", ("channel:box-1",), False)
    assert not repo.try_lock(PROJECT_ID, "exec-2", "chip-1", ("channel:box-1",), False)


def test_unlock_releases_only_the_owning_execution(init_db: object) -> None:
    repo = MongoExecutionLockRepository()
    repo.try_lock(PROJECT_ID, "exec-1", "chip-1", ("mux:0",), False)
    repo.try_lock(PROJECT_ID, "exec-2", "chip-1", ("mux:1",), False)

    repo.unlock(PROJECT_ID, "exec-1")

    doc = _reload_lock()
    assert doc is not None
    assert doc.locked is True
    assert [claim.execution_id for claim in doc.claims] == ["exec-2"]


@pytest.fixture(params=["mongo", "inmemory"])
def resource_repo(request: pytest.FixtureRequest, init_db: object) -> ExecutionLockRepository:
    if request.param == "mongo":
        return MongoExecutionLockRepository()
    return InMemoryExecutionLockRepository()


def test_anonymous_claim_cannot_be_reacquired(resource_repo: ExecutionLockRepository) -> None:
    assert resource_repo.try_lock(PROJECT_ID)
    assert not resource_repo.try_lock(PROJECT_ID)
    assert not resource_repo.try_lock(PROJECT_ID, "other", "chip-1", ("mux:0",), False)


def test_legacy_lock_blocks_new_claims(resource_repo: ExecutionLockRepository) -> None:
    resource_repo.lock(PROJECT_ID, "owner")
    assert not resource_repo.try_lock(PROJECT_ID, "other", "chip-1", ("mux:0",), False)
    assert resource_repo.try_lock(PROJECT_ID, "owner", "chip-1", ("mux:0",), False)
    # Reacquisition must preserve the original project-wide reservation.
    assert not resource_repo.try_lock(PROJECT_ID, "other", "chip-2", ("mux:1",), False)
    resource_repo.unlock(PROJECT_ID, "other")
    assert resource_repo.is_locked(PROJECT_ID)
    resource_repo.unlock(PROJECT_ID, "owner")
    assert resource_repo.try_lock(PROJECT_ID, "other", "chip-1", ("mux:0",), False)


def test_expansion_rechecks_conflicts_and_preserves_claims(
    resource_repo: ExecutionLockRepository,
) -> None:
    assert resource_repo.try_lock(PROJECT_ID, "A", "chip-1", ("mux:0",), False)
    assert resource_repo.try_lock(PROJECT_ID, "B", "chip-1", ("mux:1",), False)
    assert not resource_repo.try_lock(PROJECT_ID, "A", "chip-1", ("mux:0", "mux:1"), False)
    assert not resource_repo.try_lock(PROJECT_ID, "A", "chip-1", (), True)
    resource_repo.unlock(PROJECT_ID, "B")
    assert resource_repo.try_lock(PROJECT_ID, "A", "chip-1", ("mux:1",), False)
    assert not resource_repo.try_lock(PROJECT_ID, "B", "chip-1", ("mux:0",), False)
    assert not resource_repo.try_lock(PROJECT_ID, "B", "chip-1", ("mux:1",), False)
    resource_repo.unlock(PROJECT_ID, "A")
    assert resource_repo.try_lock(PROJECT_ID, "B", "chip-1", (), True)


def test_reacquisition_preserves_chip_exclusivity(resource_repo: ExecutionLockRepository) -> None:
    assert resource_repo.try_lock(PROJECT_ID, "A", "chip-1", (), True)
    assert resource_repo.try_lock(PROJECT_ID, "A", "chip-1", ("mux:0",), False)
    assert not resource_repo.try_lock(PROJECT_ID, "B", "chip-1", ("mux:1",), False)
    assert resource_repo.try_lock(PROJECT_ID, "B", "chip-2", ("mux:1",), False)


def test_expansion_to_another_chip_checks_and_retains_both_scopes(
    resource_repo: ExecutionLockRepository,
) -> None:
    assert resource_repo.try_lock(PROJECT_ID, "A", "chip-1", ("mux:0",), False)
    assert resource_repo.try_lock(PROJECT_ID, "B", "chip-2", ("mux:0",), False)
    assert not resource_repo.try_lock(PROJECT_ID, "A", "chip-2", ("mux:0",), False)
    resource_repo.unlock(PROJECT_ID, "B")
    assert resource_repo.try_lock(PROJECT_ID, "A", "chip-2", ("mux:0",), False)
    assert not resource_repo.try_lock(PROJECT_ID, "B", "chip-1", ("mux:0",), False)
    assert not resource_repo.try_lock(PROJECT_ID, "B", "chip-2", ("mux:0",), False)


def test_legacy_record_without_claims_preserves_ownership(init_db: object) -> None:
    collection = ExecutionLockDocument.get_collection()
    collection.insert_one({"project_id": PROJECT_ID, "locked": True, "execution_id": "A"})
    repo = MongoExecutionLockRepository()
    assert not repo.try_lock(PROJECT_ID, "B", "chip-1", ("mux:0",), False)
    assert repo.try_lock(PROJECT_ID, "A", "chip-1", ("mux:0",), False)
    assert not repo.try_lock(PROJECT_ID, "B", "chip-2", ("mux:0",), False)
    repo.unlock(PROJECT_ID, "A")
    assert repo.try_lock(PROJECT_ID, "B", "chip-1", ("mux:0",), False)


def test_reacquisition_does_not_trust_stale_owner_snapshot(
    init_db: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = MongoExecutionLockRepository()
    assert repo.try_lock(PROJECT_ID, "A", "chip-1", ("mux:0",), False)
    stale_owner = _reload_lock()
    repo.unlock(PROJECT_ID, "A")
    assert repo.try_lock(PROJECT_ID, "B", "chip-1", ("mux:0",), False)
    # Model a read of A's ownership that completed before release and B's acquisition.
    stale_read = MagicMock()
    stale_read.run.return_value = stale_owner
    monkeypatch.setattr(ExecutionLockDocument, "find_one", lambda *args, **kwargs: stale_read)
    assert not repo.try_lock(PROJECT_ID, "A", "chip-1", ("mux:0",), False)
    raw = ExecutionLockDocument.get_collection().find_one({"project_id": PROJECT_ID})
    assert raw is not None
    assert [claim["execution_id"] for claim in raw["claims"]] == ["B"]


@pytest.mark.parametrize(
    (
        "held_chip",
        "held_resources",
        "held_exclusive",
        "target_chip",
        "target_resources",
        "target_exclusive",
    ),
    [
        ("chip-1", ("mux:0",), False, "chip-1", ("mux:0",), False),
        ("chip-1", ("mux:0",), False, "chip-1", ("mux:1",), False),
        ("chip-1", ("mux:0",), False, "chip-2", ("mux:0",), False),
        ("chip-1", (), True, "chip-1", ("mux:1",), False),
        ("chip-1", ("mux:0",), False, "chip-1", (), True),
        ("", (), True, "chip-1", ("mux:1",), False),
        ("chip-1", ("module:ctrl:box",), False, "chip-1", ("module:ctrl:box",), False),
    ],
)
def test_availability_matches_admission_without_mutating_claims(
    init_db: object,
    held_chip: str,
    held_resources: tuple[str, ...],
    held_exclusive: bool,
    target_chip: str,
    target_resources: tuple[str, ...],
    target_exclusive: bool,
) -> None:
    from qdash.common.execution_resources import ExecutionResourceScope

    repo = MongoExecutionLockRepository()
    assert repo.try_lock(PROJECT_ID, "A", held_chip, held_resources, held_exclusive)
    before = _reload_lock()
    scope = ExecutionResourceScope(target_chip, target_resources, target_exclusive)
    conflict = repo.has_conflict(PROJECT_ID, scope)
    assert _reload_lock() == before
    assert (
        repo.try_lock(PROJECT_ID, "B", target_chip, target_resources, target_exclusive) != conflict
    )


def test_availability_does_not_create_lock_and_respects_legacy_lock(init_db: object) -> None:
    from qdash.common.execution_resources import ExecutionResourceScope

    repo = MongoExecutionLockRepository()
    scope = ExecutionResourceScope("chip-1", ("mux:0",))
    assert not repo.has_conflict(PROJECT_ID, scope)
    assert _reload_lock() is None
    repo.lock(PROJECT_ID, "legacy")
    assert repo.has_conflict(PROJECT_ID, scope)
    repo.unlock(PROJECT_ID, "legacy")
    assert not repo.has_conflict(PROJECT_ID, scope)


@pytest.mark.parametrize("legacy", [False, True])
def test_list_reservation_owners_is_project_scoped(init_db: object, legacy: bool) -> None:
    """Polling discovers all owners for its project without including another project's claims."""
    repo = MongoExecutionLockRepository()
    assert repo.list_owner_execution_ids(PROJECT_ID) == []
    if legacy:
        repo.lock(PROJECT_ID, "exec-1")
        expected = ["exec-1"]
    else:
        assert repo.try_lock(PROJECT_ID, "exec-1", "chip-1", ("mux:20",), False)
        assert repo.try_lock(PROJECT_ID, "exec-2", "chip-1", ("mux:21",), False)
        expected = ["exec-1", "exec-2"]
    repo.lock("other-project", "other-execution")
    assert repo.list_owner_execution_ids(PROJECT_ID) == expected
    repo.unlock(PROJECT_ID)
    assert repo.list_owner_execution_ids(PROJECT_ID) == []


def test_a_claim_records_when_it_was_taken_and_reacquiring_keeps_one_entry(
    init_db: object,
) -> None:
    """Reacquiring the same claim neither duplicates it nor resets its claim time."""
    repo = MongoExecutionLockRepository()
    assert repo.try_lock(PROJECT_ID, "exec-1", "chip-1", ("mux:0",), False)
    first = _reload_lock()
    assert first is not None
    assert len(first.claims) == 1
    claimed_at = first.claims[0].claimed_at
    assert claimed_at is not None

    assert repo.try_lock(PROJECT_ID, "exec-1", "chip-1", ("mux:0",), False)
    assert repo.try_lock(PROJECT_ID, "exec-1", "chip-1", ("mux:1",), False)

    doc = _reload_lock()
    assert doc is not None
    assert [claim.resources for claim in doc.claims] == [["mux:0"], ["mux:1"]]
    assert doc.claims[0].claimed_at == claimed_at
    claims = repo.list_claims(PROJECT_ID)
    assert [claim.execution_id for claim in claims] == ["exec-1"]
    assert claims[0].claimed_at.replace(tzinfo=None) == claimed_at.replace(tzinfo=None)


def test_list_claims_falls_back_to_the_record_update_for_legacy_reservations(
    init_db: object,
) -> None:
    """A project-wide legacy reservation has no claims; its record's update time ages it."""
    repo = MongoExecutionLockRepository()
    assert repo.list_claims(PROJECT_ID) == []
    repo.lock(PROJECT_ID, "legacy")

    claims = repo.list_claims(PROJECT_ID)

    assert [claim.execution_id for claim in claims] == ["legacy"]
    assert claims[0].claimed_at is not None


def test_list_locked_projects_lists_only_held_locks(init_db: object) -> None:
    repo = MongoExecutionLockRepository()
    assert repo.try_lock("proj-b", "exec-1", "chip-1")
    assert repo.try_lock("proj-a", "exec-2", "chip-1")
    assert repo.try_lock("proj-c", "exec-3", "chip-1")
    repo.unlock("proj-c", "exec-3")

    assert repo.list_locked_projects() == ["proj-a", "proj-b"]


def test_interleaved_acquisitions_by_one_owner_leave_one_claim(
    init_db: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two requests of one owner racing to claim the same scope record a single claim."""
    repo = MongoExecutionLockRepository()
    collection = ExecutionLockDocument.get_collection()
    real_update_one = collection.update_one
    raced: list[bool] = []

    class _Interleaving:
        """Runs the competing request just before the first request's own write lands."""

        def update_one(self, *args: Any, **kwargs: Any) -> object:
            if kwargs.get("upsert") and not raced:
                raced.append(True)
                assert repo.try_lock(PROJECT_ID, "exec-1", "chip-1", ("mux:0",), False)
            return real_update_one(*args, **kwargs)

        def __getattr__(self, name: str) -> object:
            return getattr(collection, name)

    monkeypatch.setattr(
        ExecutionLockDocument, "get_collection", classmethod(lambda _cls: _Interleaving())
    )
    # The project's record must exist for the race to meet the unique index.
    collection.insert_one({"project_id": PROJECT_ID, "locked": False, "claims": []})

    assert repo.try_lock(PROJECT_ID, "exec-1", "chip-1", ("mux:0",), False)

    assert raced == [True]
    doc = _reload_lock()
    assert doc is not None
    assert len(doc.claims) == 1


def _claimed_lock(project_id: str, *owners: str, locked: bool = True) -> None:
    from qdash.dbmodel.execution.execution_lock import ExecutionLockClaim

    ExecutionLockDocument(
        project_id=project_id,
        locked=locked,
        execution_id=owners[-1] if owners else None,
        claims=[ExecutionLockClaim(execution_id=owner) for owner in owners],
    ).insert()


def test_find_by_project_returns_the_lock_record(init_db: object) -> None:
    repo = MongoExecutionLockRepository()
    repo.lock(project_id=PROJECT_ID, execution_id="exec-1")

    doc = repo.find_by_project(PROJECT_ID)

    assert doc is not None
    assert doc.execution_id == "exec-1"
    assert repo.find_by_project("missing") is None


def test_list_held_or_claimed_lists_held_and_claimed_locks_by_project(init_db: object) -> None:
    _claimed_lock("proj-b", "exec-b")
    _claimed_lock("proj-a", "exec-a", locked=False)
    _claimed_lock("proj-c")
    MongoExecutionLockRepository().lock(project_id="proj-d")

    docs = MongoExecutionLockRepository().list_held_or_claimed()

    assert [doc.project_id for doc in docs] == ["proj-a", "proj-b", "proj-c", "proj-d"]


def test_list_held_or_claimed_skips_released_locks(init_db: object) -> None:
    _claimed_lock(PROJECT_ID, locked=False)

    assert MongoExecutionLockRepository().list_held_or_claimed() == []


def test_release_owners_unlocks_once_the_last_claim_is_pulled(init_db: object) -> None:
    _claimed_lock(PROJECT_ID, "exec-1", "exec-2")
    repo = MongoExecutionLockRepository()

    repo.release_owners(PROJECT_ID, {"exec-1"})
    doc = _reload_lock()
    assert doc is not None
    assert doc.locked is True
    assert [claim.execution_id for claim in doc.claims] == ["exec-2"]

    repo.release_owners(PROJECT_ID, {"exec-2"})
    doc = _reload_lock()
    assert doc is not None
    assert (doc.locked, doc.execution_id, doc.claims) == (False, None, [])


def test_release_owners_releases_a_legacy_lock_only_for_its_owner(init_db: object) -> None:
    repo = MongoExecutionLockRepository()
    repo.lock(project_id=PROJECT_ID, execution_id="exec-1")

    repo.release_owners(PROJECT_ID, {"exec-other"})
    doc = _reload_lock()
    assert doc is not None
    assert doc.locked is True

    repo.release_owners(PROJECT_ID, {"exec-1"})
    doc = _reload_lock()
    assert doc is not None
    assert (doc.locked, doc.execution_id) == (False, None)

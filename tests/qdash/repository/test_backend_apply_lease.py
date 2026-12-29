"""Tests of the leases that serialize multi-step writes of backend parameters."""

from __future__ import annotations

import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from qdash.plugin_sdk import ConfigSyncCapability, ConfigTreeSpec
from qdash.repository import backend_apply_lease
from qdash.repository.backend_apply_lease import (
    BackendApplyLeaseLostError,
    BackendApplyLeaseUnavailableError,
    LeaseHolder,
    MongoBackendApplyLeaseStore,
    ResourceClaim,
    chip_claims,
    hold_backend_resources,
    in_config_repository,
)

ALICE = LeaseHolder("alice", "the edit of alice")
BOB = LeaseHolder("bob", "the edit of bob")
TTL = timedelta(minutes=10)
EXPIRED = timedelta(seconds=-1)


@pytest.fixture
def store(init_db: Any) -> MongoBackendApplyLeaseStore:
    return MongoBackendApplyLeaseStore()


CHIP = ResourceClaim("chip:c")
SHARED = ResourceClaim("config-repository", "shared")
EXCLUSIVE = ResourceClaim("config-repository", "exclusive")


def test_the_claims_of_a_chip_name_the_checkout_only_when_it_is_used() -> None:
    assert chip_claims("c", repository=None) == (CHIP,)
    assert chip_claims("c", repository="shared") == (CHIP, SHARED)


@pytest.mark.parametrize(
    ("sync", "tree", "expected"),
    [
        (None, None, False),
        (None, ConfigTreeSpec(), False),
        (None, ConfigTreeSpec(root_resolver=lambda: None), False),
        (None, ConfigTreeSpec(root_resolver=lambda: Path("tree")), True),
        (ConfigSyncCapability(), ConfigTreeSpec(root_resolver=lambda: Path("tree")), False),
    ],
)
def test_the_backends_declaration_says_whether_its_files_are_in_the_checkout(
    sync: ConfigSyncCapability | None, tree: ConfigTreeSpec | None, expected: bool
) -> None:
    assert in_config_repository(sync, tree) is expected


def test_shared_leases_coexist_and_exclude_only_an_exclusive_one(
    store: MongoBackendApplyLeaseStore,
) -> None:
    first = store.try_acquire(SHARED, ALICE, TTL)
    second = store.try_acquire(SHARED, BOB, TTL)
    assert first is not None
    assert second is not None
    assert second.fence > first.fence
    assert store.try_acquire(EXCLUSIVE, BOB, TTL) is None

    store.release(first)
    assert store.try_acquire(EXCLUSIVE, BOB, TTL) is None
    assert store.renew(second, TTL) is True
    store.release(second)

    assert store.try_acquire(EXCLUSIVE, BOB, TTL) is not None
    assert store.try_acquire(SHARED, ALICE, TTL) is None


def test_an_expired_shared_lease_is_taken_over_by_an_exclusive_one(
    store: MongoBackendApplyLeaseStore,
) -> None:
    old = store.try_acquire(SHARED, ALICE, EXPIRED)
    assert old is not None
    assert store.renew(old, EXPIRED) is True

    assert store.try_acquire(EXCLUSIVE, BOB, TTL) is not None

    assert store.renew(old, TTL) is False


def test_an_expired_exclusive_lease_is_taken_over_by_a_shared_one(
    store: MongoBackendApplyLeaseStore,
) -> None:
    old = store.try_acquire(EXCLUSIVE, ALICE, EXPIRED)
    assert old is not None

    assert store.try_acquire(SHARED, BOB, TTL) is not None

    assert store.renew(old, TTL) is False


def test_a_dead_holder_gives_its_shared_lease_back(store: MongoBackendApplyLeaseStore) -> None:
    store.try_acquire(SHARED, ALICE, TTL)
    kept = store.try_acquire(SHARED, BOB, TTL)
    assert kept is not None

    store.release_holder(ALICE.holder_id)

    assert store.renew(kept, TTL) is True
    store.release(kept)
    assert store.try_acquire(EXCLUSIVE, BOB, TTL) is not None


def test_a_held_resource_is_refused_until_it_is_released(
    store: MongoBackendApplyLeaseStore,
) -> None:
    lease = store.try_acquire(CHIP, ALICE, TTL)
    assert lease is not None
    assert store.try_acquire(CHIP, BOB, TTL) is None
    assert store.try_acquire(ResourceClaim("chip:other"), BOB, TTL) is not None

    store.release(lease)

    assert store.try_acquire(CHIP, BOB, TTL) is not None


def test_every_acquisition_gets_a_higher_fence(store: MongoBackendApplyLeaseStore) -> None:
    fences = []
    for ttl in (TTL, EXPIRED, TTL):
        lease = store.try_acquire(CHIP, ALICE, ttl)
        assert lease is not None
        fences.append(lease.fence)
        if ttl is TTL:
            store.release(lease)
    assert fences == [1, 2, 3]


def test_an_expired_lease_is_taken_over_and_its_holder_can_do_nothing_more(
    store: MongoBackendApplyLeaseStore,
) -> None:
    old = store.try_acquire(CHIP, ALICE, EXPIRED)
    new = store.try_acquire(CHIP, BOB, TTL)
    assert old is not None
    assert new is not None

    assert store.renew(old, TTL) is False
    store.release(old)
    store.release_holder(ALICE.holder_id)

    assert store.renew(new, TTL) is True


def test_an_expired_lease_nobody_took_over_can_still_be_renewed(
    store: MongoBackendApplyLeaseStore,
) -> None:
    lease = store.try_acquire(CHIP, ALICE, EXPIRED)
    assert lease is not None
    assert store.renew(lease, TTL) is True
    assert store.try_acquire(CHIP, BOB, TTL) is None


def test_a_transaction_takes_every_resource_or_none(store: MongoBackendApplyLeaseStore) -> None:
    store.try_acquire(EXCLUSIVE, BOB, TTL)

    with pytest.raises(BackendApplyLeaseUnavailableError, match="the edit of bob"):
        hold_backend_resources([EXCLUSIVE, CHIP], ALICE, wait_seconds=0)

    assert store.try_acquire(CHIP, BOB, TTL) is not None


def test_a_transaction_waits_for_a_resource(
    store: MongoBackendApplyLeaseStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    lease = store.try_acquire(CHIP, BOB, TTL)
    assert lease is not None
    monkeypatch.setattr(backend_apply_lease.time, "sleep", lambda _seconds: store.release(lease))

    with hold_backend_resources([CHIP], ALICE, wait_seconds=60) as held:
        held.renew()
        assert store.try_acquire(CHIP, BOB, TTL) is None
    assert store.try_acquire(CHIP, BOB, TTL) is not None


def test_a_transaction_learns_that_it_was_taken_over(store: MongoBackendApplyLeaseStore) -> None:
    held = hold_backend_resources([CHIP], ALICE, wait_seconds=0)
    store.release_holder(ALICE.holder_id)
    store.try_acquire(CHIP, BOB, TTL)

    with pytest.raises(BackendApplyLeaseLostError, match="chip:c"):
        held.renew()
    held.release()

    assert store.try_acquire(CHIP, ALICE, TTL) is None


def test_an_interrupted_wait_leaves_nothing_held(
    store: MongoBackendApplyLeaseStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.try_acquire(EXCLUSIVE, BOB, TTL)

    def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(backend_apply_lease.time, "sleep", interrupt)
    with pytest.raises(KeyboardInterrupt):
        hold_backend_resources([CHIP, EXCLUSIVE], ALICE, wait_seconds=60)

    assert store.try_acquire(CHIP, BOB, TTL) is not None


def test_only_one_of_many_racing_writers_takes_a_resource(
    store: MongoBackendApplyLeaseStore,
) -> None:
    start = threading.Barrier(8)
    taken: list[object] = []

    def race(index: int) -> None:
        start.wait()
        lease = store.try_acquire(CHIP, LeaseHolder(str(index), str(index)), TTL)
        if lease is not None:
            taken.append(lease)

    threads = [threading.Thread(target=race, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(taken) == 1

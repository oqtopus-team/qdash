"""Leases for multi-step writes of a backend's native parameters.

A transaction that writes parameter files in several steps, such as an agent apply, a manual
edit, or a sync followed by a GitHub push, holds a lease on every resource it changes, so no
other transaction changes them in between. A single export of a task result takes none: it reads
the calibration database again after its write instead.

The resources follow from what the backend declares:

- ``chip:<chip_id>``: the chip's parameter files. Always held exclusively.
- ``config-repository``: the configuration checkout, when the files are in one. An operation
  that rewrites the checkout as a whole (a pull, or a push, which resets it afterward) holds it
  exclusively. One that writes or reads files of one chip shares it, so chips do not wait for
  each other, only for such a rewrite.

A lease expires, so a killed holder blocks a resource only for its TTL. A holder renews it
before each step; :class:`BackendApplyLeaseLostError` then says another transaction took it over
and this one must stop. Every acquisition gets a higher ``fence``, which orders the holders of a
resource.

The agent apply reservation (``qdash.repository.agent_parameter_state``) is separate: it admits
one agent apply per chip from the API request on, however long its run is queued.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.dbmodel.calibration.backend_apply_lease import BackendApplyLeaseDocument

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime
    from types import TracebackType

    from qdash.plugin_sdk import ConfigSyncCapability, ConfigTreeSpec

logger = logging.getLogger(__name__)

BACKEND_APPLY_LEASE_TTL: Final = timedelta(minutes=10)
"""How long a lease lasts without a renewal. It must outlast one step, such as a Git push."""
CONFIG_REPOSITORY_RESOURCE: Final = "config-repository"
_POLL_SECONDS: Final = 0.5

LeaseMode = Literal["shared", "exclusive"]


@dataclass(frozen=True)
class ResourceClaim:
    """A resource to lease, and whether other shared leases may coexist with this one."""

    resource_key: str
    mode: LeaseMode = "exclusive"


def in_config_repository(
    config_sync: ConfigSyncCapability | None, config_tree: ConfigTreeSpec | None
) -> bool:
    """Whether a backend's parameter files are in the configuration checkout.

    A backend that declares ``ConfigSyncCapability`` says so itself. For another one, a
    configuration tree counts: the Config page pulls into it.
    """
    if config_sync is not None:
        return config_sync.synced_config_root() is not None
    if config_tree is None or config_tree.root_resolver is None:
        return False
    return config_tree.root_resolver() is not None


def chip_claims(chip_id: str, *, repository: LeaseMode | None) -> tuple[ResourceClaim, ...]:
    """The claims of a transaction on a chip's parameter files.

    ``repository`` is how it uses the configuration checkout, or None when the backend's files
    are not in it.
    """
    chip = ResourceClaim(f"chip:{chip_id}")
    if repository is None:
        return (chip,)
    return (chip, ResourceClaim(CONFIG_REPOSITORY_RESOURCE, repository))


def repository_claim(mode: LeaseMode) -> tuple[ResourceClaim, ...]:
    """The claim of an operation on the configuration checkout and no chip in particular."""
    return (ResourceClaim(CONFIG_REPOSITORY_RESOURCE, mode),)


@dataclass(frozen=True)
class LeaseHolder:
    """Who takes a lease: an ID to release it by, and a description for messages."""

    holder_id: str
    description: str


def agent_apply_holder(commit_id: str, token: str | None) -> LeaseHolder:
    """The holder for one attempt to apply an agent's commit, named by its dispatch token."""
    return LeaseHolder(
        holder_id=f"agent-apply:{commit_id}:{token}",
        description=f"the backend apply of commit {commit_id}",
    )


@dataclass(frozen=True)
class BackendApplyLease:
    """A lease as taken; ``token`` identifies this acquisition and ``fence`` orders it."""

    resource_key: str
    mode: LeaseMode
    token: str
    fence: int


class BackendApplyLeaseUnavailableError(RuntimeError):
    """Another transaction kept a resource for as long as the caller would wait."""

    def __init__(self, resource_key: str, holder: str) -> None:
        super().__init__(
            f"The backend parameters ({resource_key}) are being used by {holder}; "
            "nothing was written"
        )
        self.resource_key = resource_key
        self.holder = holder


class BackendApplyLeaseLostError(RuntimeError):
    """The lease expired and another transaction took the resource over."""

    def __init__(self, resource_key: str) -> None:
        super().__init__(
            f"The lease on the backend parameters ({resource_key}) expired and was taken over"
        )
        self.resource_key = resource_key


class BackendApplyLeaseStore(Protocol):
    """Atomically grants, renews, and releases leases."""

    def try_acquire(
        self, claim: ResourceClaim, holder: LeaseHolder, ttl: timedelta
    ) -> BackendApplyLease | None:
        """Take a lease no unexpired one conflicts with; None while there is a conflict."""
        ...

    def renew(self, lease: BackendApplyLease, ttl: timedelta) -> bool:
        """Extend a lease that was not taken over; False when it was."""
        ...

    def release(self, lease: BackendApplyLease) -> None:
        """Give the lease back if it was not taken over."""
        ...

    def release_holder(self, holder_id: str) -> None:
        """Give back every lease of ``holder_id``, on behalf of a holder that died."""
        ...

    def current_holder(self, resource_key: str) -> str:
        """The description of a holder of the resource, for messages."""
        ...


_NO_EXCLUSIVE: Final[dict[str, Any]] = {"token": None, "expires_at": None}


class MongoBackendApplyLeaseStore:
    """Keeps one record per resource; each operation is one conditional update."""

    def try_acquire(
        self, claim: ResourceClaim, holder: LeaseHolder, ttl: timedelta
    ) -> BackendApplyLease | None:
        """Take a lease no unexpired one conflicts with; None while there is a conflict."""
        token = str(uuid4())
        timestamp = now()
        query: dict[str, Any] = {
            "resource_key": claim.resource_key,
            "$or": [{"token": None}, {"expires_at": {"$lte": timestamp}}],
        }
        update: dict[str, Any] = {"$inc": {"fence": 1}}
        entry = {
            "token": token,
            "holder_id": holder.holder_id,
            "holder": holder.description,
            "expires_at": timestamp + ttl,
        }
        if claim.mode == "exclusive":
            query["shared"] = {"$not": {"$elemMatch": {"expires_at": {"$gt": timestamp}}}}
            # Dropping the expired shared leases is what tells their holders.
            update["$set"] = {**entry, "acquired_at": timestamp, "shared": []}
        else:
            update["$set"] = dict(_NO_EXCLUSIVE)
            update["$push"] = {"shared": entry}
        try:
            row = BackendApplyLeaseDocument.get_collection().find_one_and_update(
                query, update, upsert=True, return_document=ReturnDocument.AFTER
            )
        except DuplicateKeyError:
            # The record exists but did not match, so a conflicting holder is alive.
            return None
        if row is None:
            raise RuntimeError(f"MongoDB returned no lease record for {claim.resource_key}")
        return BackendApplyLease(claim.resource_key, claim.mode, token, int(row["fence"]))

    def renew(self, lease: BackendApplyLease, ttl: timedelta) -> bool:
        """Extend a lease that was not taken over; False when it was."""
        expires_at: datetime = now() + ttl
        if lease.mode == "exclusive":
            query = {"resource_key": lease.resource_key, "token": lease.token}
            field = "expires_at"
        else:
            query = {"resource_key": lease.resource_key, "shared.token": lease.token}
            field = "shared.$.expires_at"
        result = BackendApplyLeaseDocument.get_collection().update_one(
            query, {"$set": {field: expires_at}}
        )
        return result.matched_count == 1

    def release(self, lease: BackendApplyLease) -> None:
        """Give the lease back if it was not taken over."""
        collection = BackendApplyLeaseDocument.get_collection()
        if lease.mode == "exclusive":
            collection.update_one(
                {"resource_key": lease.resource_key, "token": lease.token},
                {"$set": dict(_NO_EXCLUSIVE)},
            )
        else:
            collection.update_one(
                {"resource_key": lease.resource_key},
                {"$pull": {"shared": {"token": lease.token}}},
            )

    def release_holder(self, holder_id: str) -> None:
        """Give back every lease of ``holder_id``, on behalf of a holder that died."""
        collection = BackendApplyLeaseDocument.get_collection()
        collection.update_many({"holder_id": holder_id}, {"$set": dict(_NO_EXCLUSIVE)})
        collection.update_many(
            {"shared.holder_id": holder_id}, {"$pull": {"shared": {"holder_id": holder_id}}}
        )

    def current_holder(self, resource_key: str) -> str:
        """The description of a holder of the resource, for messages."""
        row = BackendApplyLeaseDocument.get_collection().find_one({"resource_key": resource_key})
        if row is None:
            return "another transaction"
        if row.get("token") is not None:
            return str(row.get("holder"))
        shared = row.get("shared") or []
        return str(shared[-1].get("holder")) if shared else "another transaction"


class HeldBackendResources:
    """The leases of one transaction; a context manager that releases them."""

    def __init__(self, store: BackendApplyLeaseStore, holder: LeaseHolder, ttl: timedelta) -> None:
        self._store = store
        self._holder = holder
        self._ttl = ttl
        self.leases: list[BackendApplyLease] = []

    def acquire(self, claim: ResourceClaim, deadline: float) -> None:
        """Take one more lease, polling until the monotonic ``deadline``.

        Raises
        ------
        BackendApplyLeaseUnavailableError
            A conflicting lease was still held at the deadline.
        """
        waiting = False
        while (lease := self._store.try_acquire(claim, self._holder, self._ttl)) is None:
            if time.monotonic() >= deadline:
                raise BackendApplyLeaseUnavailableError(
                    claim.resource_key, self._store.current_holder(claim.resource_key)
                )
            if not waiting:
                waiting = True
                logger.info(
                    "%s waits for %s, used by %s",
                    self._holder.description,
                    claim.resource_key,
                    self._store.current_holder(claim.resource_key),
                )
            time.sleep(_POLL_SECONDS)
        self.leases.append(lease)

    def renew(self) -> None:
        """Confirm and extend every lease before the next step.

        Raises
        ------
        BackendApplyLeaseLostError
            Another transaction took a resource over, so nothing more may be written.
        """
        for lease in self.leases:
            if not self._store.renew(lease, self._ttl):
                raise BackendApplyLeaseLostError(lease.resource_key)

    def release(self) -> None:
        """Release every lease; one that cannot be released is left to expire."""
        for lease in reversed(self.leases):
            try:
                self._store.release(lease)
            except Exception:
                logger.warning(
                    "Could not release the lease on %s; it expires on its own",
                    lease.resource_key,
                    exc_info=True,
                )

    def __enter__(self) -> HeldBackendResources:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.release()


def hold_backend_resources(
    claims: Iterable[ResourceClaim],
    holder: LeaseHolder,
    *,
    wait_seconds: float,
    ttl: timedelta = BACKEND_APPLY_LEASE_TTL,
    store: BackendApplyLeaseStore | None = None,
) -> HeldBackendResources:
    """Take a lease for every claim, or for none.

    Resources are taken in one order everywhere, so two transactions never wait for each other.
    A transaction must not call this again while it holds leases: pass them on instead.

    Raises
    ------
    BackendApplyLeaseUnavailableError
        A resource was still held after ``wait_seconds``.
    """
    held = HeldBackendResources(store or MongoBackendApplyLeaseStore(), holder, ttl)
    deadline = time.monotonic() + wait_seconds
    try:
        for claim in sorted(claims, key=lambda item: item.resource_key):
            held.acquire(claim, deadline)
        # The first lease may have aged while the last one was waited for.
        held.renew()
    except BaseException:
        held.release()
        raise
    return held


__all__ = [
    "BACKEND_APPLY_LEASE_TTL",
    "CONFIG_REPOSITORY_RESOURCE",
    "BackendApplyLease",
    "BackendApplyLeaseLostError",
    "BackendApplyLeaseStore",
    "BackendApplyLeaseUnavailableError",
    "HeldBackendResources",
    "LeaseHolder",
    "LeaseMode",
    "MongoBackendApplyLeaseStore",
    "ResourceClaim",
    "agent_apply_holder",
    "chip_claims",
    "hold_backend_resources",
    "in_config_repository",
    "repository_claim",
]

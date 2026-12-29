"""Leases on a backend's parameter files for API requests, which cannot wait long."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from qdash.common.errors import ConflictError
from qdash.repository.backend_apply_lease import (
    BackendApplyLeaseUnavailableError,
    hold_backend_resources,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from qdash.repository.backend_apply_lease import (
        HeldBackendResources,
        LeaseHolder,
        ResourceClaim,
    )

REQUEST_WAIT_SECONDS: Final = 10.0
"""How long a request waits for another transaction before it is refused."""


def hold_for_request(claims: Iterable[ResourceClaim], holder: LeaseHolder) -> HeldBackendResources:
    """Take a lease for every claim, or refuse the request with ``ConflictError`` (HTTP 409)."""
    try:
        return hold_backend_resources(claims, holder, wait_seconds=REQUEST_WAIT_SECONDS)
    except BackendApplyLeaseUnavailableError as exc:
        raise ConflictError(f"{exc}. Try again when it has finished.") from exc

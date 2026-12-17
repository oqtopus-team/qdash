"""Request hashes: what a retry must repeat to reuse a run's idempotency key."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from qdash.datamodel.run import RunKind


def _canonical(value: object) -> object:
    """``value`` with every mapping as a ``dict``, so ``sort_keys`` orders all of them.

    ``json.dumps`` sorts only ``dict`` keys; any other mapping would reach ``default=str``
    and hash in insertion order. Plain dicts and lists encode exactly as before.
    """
    if isinstance(value, Mapping):
        return {key: _canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    return value


def _digest(fields: Mapping[str, Any]) -> str:
    payload = json.dumps(_canonical(fields), sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def run_request_hash(kind: RunKind, chip_id: str, request: Mapping[str, Any]) -> str:
    """Hash of what a retry of a workflow or task run must repeat to reuse its key."""
    return _digest({"run_kind": kind.value, "chip_id": chip_id, "request": request})


def pipeline_request_hash(
    chip_id: str,
    spec: Mapping[str, Any],
    backend_name: str | None,
    decision_id: str | None = None,
) -> str:
    """Hash of what a retry must repeat to reuse a pipeline run's idempotency key.

    ``decision_id`` enters the hash only when given, so a request without one hashes as it
    always did.
    """
    fields: dict[str, Any] = {"chip_id": chip_id, "spec": spec, "backend_name": backend_name}
    if decision_id is not None:
        fields["decision_id"] = decision_id
    return _digest(fields)


def plan_request_hash(
    plan_id: str,
    expected_review_digest: str,
    chip_id: str,
    backend_name: str | None,
    decision_id: str | None = None,
) -> str:
    """Hash of what a retry of a stored plan's run must repeat to reuse its idempotency key.

    It is derived from the request alone, never from the stored plan, so a retry of a run
    already dispatched is answered after the plan expired or was deleted. The ``request``
    namespace keeps it apart from every spec request's hash.
    """
    fields: dict[str, Any] = {
        "request": "calibration_pipeline_plan_execute/v1",
        "plan_id": plan_id,
        "expected_review_digest": expected_review_digest,
        "chip_id": chip_id,
        "backend_name": backend_name,
    }
    if decision_id is not None:
        fields["decision_id"] = decision_id
    return _digest(fields)


def scoped_request_hash(request_hash: str, calibration_session_id: str | None) -> str:
    """The hash a run recorded with a scope stores: the request and the session it named.

    A request that names no session hashes as the request alone, so its retry matches the
    automatic session the first attempt was given, or none for a run recorded without one. A
    request that names one also hashes that session, so the same key with another session, or
    without one, is a different request.
    """
    if calibration_session_id is None:
        return request_hash
    return hashlib.sha256(
        f"{request_hash}\x1fcalibration_session:{calibration_session_id}".encode()
    ).hexdigest()

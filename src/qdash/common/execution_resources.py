"""Resolve calibration targets to hardware resources used for execution locking."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import yaml

from qdash.common.mux_mapping import MuxMapping
from qdash.plugin_sdk.wiring import mux_module_resources

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


# A database migration that must keep executions out claims the execution lock under an owner
# id with this prefix. Such a claim has no execution record, so lock reconciliation releases
# it only after MIGRATION_LOCK_LEASE, the lease a migration run holds its locks for.
MIGRATION_EXECUTION_LOCK_PREFIX = "migration:"
MIGRATION_LOCK_LEASE = timedelta(minutes=30)

# An Execution whose run lost track of a worker process (one never seen to end, which may
# still drive the hardware) lists those workers under this note key, each batch with its
# fence path and why. Terminal hooks and reconciliation then keep the project's execution
# lock: only an operator who confirmed the workers ended releases it.
UNCONFIRMED_WORKERS_NOTE_KEY = "unconfirmed_workers"


@dataclass(frozen=True)
class ExecutionResourceScope:
    """Hardware scope claimed by one calibration execution."""

    chip_id: str
    resources: tuple[str, ...] = ()
    exclusive: bool = False


def resolve_execution_resource_scope(
    chip_id: str,
    parameters: Mapping[str, Any],
    *,
    wiring_path: Path | None,
    mux_mapping: MuxMapping | None = None,
) -> ExecutionResourceScope:
    """Resolve flow parameters into a conservative hardware resource scope.

    Explicit MUX targets and qubit/coupling targets are mapped to their wiring
    modules and channels through the chip's MUX mapping (``mux_mapping``;
    without it the legacy ``qid // 4`` convention applies). Callers resolve a
    stored chip's mapping with ``qdash.repository.chip_mux_mapping`` and claim
    the whole chip when that fails. Unresolved targets, mapping or wiring
    claim the whole chip. So does any standalone qubit (one the topology lists
    in no MUX): ``wiring.yaml`` maps only MUXes to hardware, so the modules a
    standalone qubit shares with other targets are unknown.

    ``wiring_path`` is the chip's ``wiring.yaml``, which the caller resolves for
    the deployment's backend; ``None`` means the backend has none, so MUX
    targets claim the whole chip.
    """
    normalized_chip_id = chip_id.strip()
    if not normalized_chip_id:
        return ExecutionResourceScope(chip_id=normalized_chip_id, exclusive=True)
    if mux_mapping is None:
        mux_mapping = MuxMapping.legacy()
    mux_ids = _target_mux_ids(parameters, mux_mapping)
    if mux_ids is None:
        return ExecutionResourceScope(chip_id=normalized_chip_id, exclusive=True)

    resources = {f"mux:{mux_id}" for mux_id in mux_ids}
    entries = _load_wiring_entries(normalized_chip_id, wiring_path)
    wiring = _wiring_resources(entries)
    if any(mux_id not in wiring for mux_id in mux_ids):
        return ExecutionResourceScope(chip_id=normalized_chip_id, exclusive=True)
    # A member slot without a control port means the mapping and the wiring
    # disagree about the hardware; claim everything rather than guess.
    if mux_mapping.wiring_errors(entry for entry in entries if entry.get("mux") in mux_ids):
        return ExecutionResourceScope(chip_id=normalized_chip_id, exclusive=True)
    for mux_id in mux_ids:
        resources.update(wiring[mux_id])
    return ExecutionResourceScope(
        chip_id=normalized_chip_id,
        resources=tuple(sorted(resources)),
    )


def scopes_conflict(left: ExecutionResourceScope, right: ExecutionResourceScope) -> bool:
    """Return whether two scopes contend for the same physical hardware."""
    if left.chip_id and right.chip_id and left.chip_id != right.chip_id:
        return False
    if left.exclusive or right.exclusive:
        return True
    return bool(set(left.resources).intersection(right.resources))


def merge_resource_scopes(
    left: ExecutionResourceScope, right: ExecutionResourceScope
) -> ExecutionResourceScope:
    """Keep every reservation when planning additional steps on the same chip."""
    if left.chip_id != right.chip_id:
        raise ValueError("A calibration run cannot change chips within its hardware reservation")
    return ExecutionResourceScope(
        left.chip_id,
        tuple(sorted(set(left.resources).union(right.resources))),
        left.exclusive or right.exclusive,
    )


def scope_contains(reserved: ExecutionResourceScope, requested: ExecutionResourceScope) -> bool:
    """Whether an operation is entirely covered by the original reservation."""
    if reserved.chip_id != requested.chip_id:
        return False
    return reserved.exclusive or (
        not requested.exclusive and set(requested.resources).issubset(reserved.resources)
    )


def resolve_workflow_resource_scope(chip_id: str) -> ExecutionResourceScope:
    """Saved Python flows have unknown future steps: reserve the complete chip."""
    return ExecutionResourceScope(chip_id.strip(), exclusive=True)


def _target_mux_ids(parameters: Mapping[str, Any], mapping: MuxMapping) -> set[int] | None:
    mux_ids = parameters.get("mux_ids")
    if isinstance(mux_ids, list) and mux_ids:
        try:
            requested = {int(mux_id) for mux_id in mux_ids}
        except (TypeError, ValueError):
            return None
        # A MUX the topology does not define has no known members to protect.
        return requested if all(mapping.has_mux(mux_id) for mux_id in requested) else None

    targets: list[Any] | None = None
    qids = parameters.get("qids")
    if isinstance(qids, list) and qids:
        targets = qids
    elif parameters.get("qid") not in (None, ""):
        targets = [parameters["qid"]]
    if targets is None:
        return None

    resolved: set[int] = set()
    for target in targets:
        parts = str(target).split("-")
        for part in parts:
            match = re.search(r"(\d+)$", part.strip())
            if match is None:
                return None
            mux_id = mapping.find_mux(int(match.group(1)))
            if mux_id is None:
                # Standalone or unknown qubit: its hardware is not mapped.
                return None
            resolved.add(mux_id)
    return resolved or None


def _load_wiring_entries(chip_id: str, path: Path | None) -> list[dict[str, Any]]:
    """MUX rows of the chip's ``wiring.yaml``; ``[]`` when absent, unreadable or malformed."""
    if path is None:
        return []
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return []
    if not isinstance(raw, dict):
        return []
    # Match the schedulers' chip-keyed and group-keyed wiring formats.
    groups = [raw[chip_id]] if chip_id in raw else list(raw.values())
    if any(not isinstance(group, list) for group in groups):
        return []
    entries = [entry for group in groups for entry in group]
    if any(not isinstance(entry, dict) for entry in entries):
        return []
    return entries


def _wiring_resources(entries: list[dict[str, Any]]) -> dict[int, tuple[str, ...]]:
    result: dict[int, tuple[str, ...]] = {}
    for entry in entries:
        mux_id = entry.get("mux")
        if type(mux_id) is not int or mux_id < 0 or mux_id in result:
            return {}
        ctrl = entry.get("ctrl")
        read_out = entry.get("read_out")
        if (
            not isinstance(ctrl, list)
            or not ctrl
            or any(not isinstance(channel, str) or not channel.strip() for channel in ctrl)
            or not isinstance(read_out, str)
            or not read_out.strip()
        ):
            return {}
        resources = mux_module_resources(entry)
        for key in ("ctrl", "read_out", "read_in", "pump"):
            value = entry.get(key)
            values = value if isinstance(value, list) else [value]
            for channel in values:
                if channel in (None, ""):
                    continue
                if not isinstance(channel, str):
                    return {}
                resources.add(f"channel:{channel}")
        result[mux_id] = tuple(sorted(resources))
    return result

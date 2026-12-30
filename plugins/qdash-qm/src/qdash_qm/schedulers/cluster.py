"""Which targets a QM step runs, and which of them to batch into one QUA program.

A Quantum Machines cluster has no readout MUX: the planner selects the step's qubits or
couplings as offered, and hints that targets on the same controller (and FEM) share one
program, which QDash's scheduler honours only where their resource claims allow. The
planner imports only the plugin SDK, so it runs without ``qm-qua`` or QuAM.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, Final

from qdash.plugin_sdk import ExcludedTarget, TargetPlan, TargetPlanRequest

if TYPE_CHECKING:
    from typing import Any

__all__ = ["QMTargetPlanner"]

_QUBIT_NUMBER: Final = re.compile(r"0|[1-9][0-9]*")
"""A qubit ID as QDash's targets name one: a decimal number without leading zeros."""

_ONE_CLUSTER = "cluster"
"""The batch hint group of a qubit the wiring places nowhere: one cluster runs them all."""


class QMTargetPlanner:
    """Selects the targets of a QM step and hints which share a QUA program.

    A target's hint names the controllers (and FEMs) of its qubits: option ``cluster_of``
    (qubit ID to a group name) wins, then the wiring's qubit tags, then the
    ``<controller>/<FEM>`` prefixes of its resources; a qubit the wiring places nowhere is on
    the one cluster. A two-qubit step without listed couplings runs every coupling of the
    topology on candidate qubits.

    Option ``frequency_groups`` (target ID to a group number, lowest first) ranks targets by
    group; with ``strict_rounds`` the groups run in order, targets without one last.
    """

    name: str = "qm-cluster"
    supported_kinds: frozenset[str] = frozenset({"one_qubit", "two_qubit", "bringup"})

    def plan(self, request: TargetPlanRequest) -> TargetPlan:
        """Select ``request``'s targets, hinted by controller.

        Raises:
            TypeError: An option is of the wrong type.
        """
        two_qubit = request.operation_kind == "two_qubit"
        selected: list[str] = []
        excluded: list[ExcludedTarget] = []
        for target in _candidates(request, two_qubit=two_qubit):
            reason = _screen(request, target, two_qubit=two_qubit)
            if reason is None:
                selected.append(target)
            else:
                excluded.append(ExcludedTarget(target, reason))

        groups = _frequency_groups(request.options)
        last = max(groups.values(), default=-1) + 1
        selected.sort(key=lambda target: groups.get(target, last))
        priorities = {target: last - groups[target] for target in selected if target in groups}
        rounds: dict[int, list[str]] = {}
        for target in selected:
            rounds.setdefault(groups.get(target, last), []).append(target)
        strict = _flag(request.options, "strict_rounds")
        clusters = _cluster_of(request)
        hints = {target: _hint(target, clusters) for target in selected}
        return TargetPlan(
            selected_targets=tuple(selected),
            excluded=tuple(excluded),
            priorities=priorities,
            ordering_groups=(
                tuple(tuple(rounds[number]) for number in sorted(rounds))
                if strict and groups and selected
                else None
            ),
            batch_hints=hints,
            metadata={
                "planner_name": self.name,
                "batch_groups": len(set(hints.values())),
                "strict_rounds": strict,
            },
        )


def _qubits_of(target: str) -> tuple[str, ...] | None:
    """The qubits a qubit ID (``"0"``) or a coupling of two distinct qubit IDs (``"0-1"``)
    names, else ``None``: ``"00"``, ``"q1"``, ``"0-0"`` and ``"0-00"`` name none."""
    parts = tuple(target.split("-"))
    if len(parts) > 2 or len(set(parts)) != len(parts):
        return None
    if not all(_QUBIT_NUMBER.fullmatch(part) for part in parts):
        return None
    return parts


def _candidates(request: TargetPlanRequest, *, two_qubit: bool) -> tuple[str, ...]:
    if request.candidate_targets:
        return tuple(dict.fromkeys(request.candidate_targets))
    if not request.candidate_qids:
        # Nothing is offered: a filter before the step dropped every qubit.
        return ()
    if not two_qubit:
        return tuple(sorted(request.candidate_qids, key=_qid_order))
    topology = request.topology
    if topology is None:
        return ()
    return tuple(dict.fromkeys(f"{control}-{target}" for control, target in topology.couplings))


def _screen(request: TargetPlanRequest, target: str, *, two_qubit: bool) -> str | None:
    """Why ``target`` may not run, or ``None``."""
    qubits = _qubits_of(target)
    wanted = 2 if two_qubit else 1
    if qubits is None or len(qubits) != wanted:
        if two_qubit:
            return "not a coupling of two distinct qubit IDs, such as '0-1'"
        return "not a qubit ID, such as '0'"
    if request.candidate_qids:
        missing = sorted(set(qubits) - request.candidate_qids)
        if missing:
            return f"qubits {missing} are not candidate qubits"
    return None


def _qid_order(qid: str) -> tuple[int, int | str]:
    return (0, int(qid)) if _QUBIT_NUMBER.fullmatch(qid) else (1, qid)


def _flag(options: Mapping[str, Any], name: str) -> bool:
    value = options.get(name, False)
    if not isinstance(value, bool):
        msg = f"Option {name!r} must be true or false, got {value!r}"
        raise TypeError(msg)
    return value


def _frequency_groups(options: Mapping[str, Any]) -> dict[str, int]:
    given = options.get("frequency_groups", {})
    if not isinstance(given, Mapping) or not all(
        isinstance(target, str)
        and isinstance(group, int)
        and not isinstance(group, bool)
        and group >= 0
        for target, group in given.items()
    ):
        msg = f"Option 'frequency_groups' must map target IDs to non-negative ints, got {given!r}"
        raise TypeError(msg)
    return dict(given)


def _cluster_of(request: TargetPlanRequest) -> dict[str, str]:
    """Each qubit's controller group, from option ``cluster_of``, the wiring's tags, or the
    controller (and FEM) of its resources."""
    given = request.options.get("cluster_of", {})
    if not isinstance(given, Mapping) or not all(
        isinstance(qid, str) and isinstance(group, str) and group.strip()
        for qid, group in given.items()
    ):
        msg = f"Option 'cluster_of' must map qubit IDs to group names, got {given!r}"
        raise TypeError(msg)
    found: dict[str, str] = {}
    wiring = request.wiring
    if wiring is not None:
        for qid, resources in wiring.qubit_resources.items():
            # "con1/2/3" is port 3 of FEM 2 of controller con1; "con1/3" a port of con1.
            prefixes = {
                "/".join(parts[:2]) if len(parts) >= 3 else parts[0]
                for parts in (resource.split("/") for resource in resources)
            }
            if prefixes:
                found[qid] = "+".join(sorted(prefixes))
        for qid, tags in wiring.qubit_tags.items():
            if tags:
                found[qid] = "+".join(sorted(tags))
    return found | {str(qid): str(group) for qid, group in given.items()}


def _hint(target: str, clusters: Mapping[str, str]) -> str:
    qubits = _qubits_of(target) or (target,)
    groups = sorted({clusters.get(qid, _ONE_CLUSTER) for qid in qubits})
    return "qm:" + "+".join(groups)

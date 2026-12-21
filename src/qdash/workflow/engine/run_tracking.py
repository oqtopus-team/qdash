"""Session bookkeeping that ExecutionRunner keeps across task runs.

``DistributedRunTracker`` remembers the runs a MUX-level task fanned out to qubits other
than its targets, and ``PublishedParameterTracker`` remembers which task owns each
published parameter alias so a rerun can drop the aliases it no longer publishes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from qdash.common.mux_mapping import canonical_qid
from qdash.plugin_sdk import TaskTypes
from qdash.workflow.engine.task.state_manager.lookup import CallKey, call_key

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, MutableMapping

    from qdash.datamodel.task import CalibDataModel, TaskResultModel
    from qdash.datamodel.task_invocation import TaskInvocation


@dataclass(frozen=True)
class DistributedRun:
    """A MUX-level task run on a qubit it was distributed to.

    Attributes:
        representative_qid: Canonical qid of the representative whose run distributed it.
        task_id: The distributed run's task id.
        failed: Whether the distributed run failed.
        error: The run's failure message; empty when it did not fail.
    """

    representative_qid: str
    task_id: str
    failed: bool
    error: str = ""


class DistributedRunTracker:
    """The last MUX-distributed run of each planned call, by canonical sibling qid.

    The call identity keeps two calls of one task in a step from overwriting each other.
    """

    def __init__(self) -> None:
        self._runs: dict[tuple[str, CallKey], DistributedRun] = {}

    def track(
        self,
        task_result: TaskResultModel,
        task_name: str,
        task_type: str,
        qids: list[str],
        invocation: TaskInvocation | None,
        last_task_id_by_qid: MutableMapping[str, str],
        representative_of: Callable[[str], str | None] | None = None,
    ) -> None:
        """Track runs a MUX-level task fanned out to qubits other than ``qids``.

        ``task_result`` belongs to a context that is fresh per call, so a run of
        ``task_name`` on another qubit came from this call's MUX distribution. Recording
        it in ``last_task_id_by_qid`` lets that qubit's next task chain to its own run,
        not the representative's, and tracking it lets the step stop that qubit's later
        calls when its run failed.

        A single-target run is the representative of everything it fanned out. A batch
        over several MUX representatives attributes each fanned-out run to the
        representative ``representative_of`` names for that qubit, when that
        representative is one of ``qids``; without it a batch tracks no failures.
        """
        if task_type != TaskTypes.QUBIT:
            return
        targets = {canonical_qid(qid) for qid in qids}
        key_of_call = call_key(task_name, invocation)
        single_representative = canonical_qid(qids[0]) if len(qids) == 1 else None
        for qid, tasks in task_result.qubit_tasks.items():
            key = canonical_qid(qid)
            if key in targets:
                continue
            representative = single_representative
            if representative is None and representative_of is not None:
                candidate = representative_of(key)
                if candidate is not None and canonical_qid(candidate) in targets:
                    representative = canonical_qid(candidate)
            for task in tasks:
                if task.name != task_name:
                    continue
                last_task_id_by_qid[key] = task.task_id
                if representative is None:
                    continue
                failed = task.status.value == "failed"
                self._runs[(key, key_of_call)] = DistributedRun(
                    representative_qid=representative,
                    task_id=task.task_id,
                    failed=failed,
                    error=(task.message or "failed") if failed else "",
                )

    def forget(self, task_name: str, invocation: TaskInvocation | None, qids: list[str]) -> None:
        """Drop the runs an earlier run of the same call on ``qids`` distributed."""
        key_of_call = call_key(task_name, invocation)
        representatives = {canonical_qid(qid) for qid in qids}
        stale = [
            key
            for key, run in self._runs.items()
            if key[1] == key_of_call and run.representative_qid in representatives
        ]
        for key in stale:
            del self._runs[key]

    def get(
        self, task_name: str, qid: str, invocation: TaskInvocation | None
    ) -> DistributedRun | None:
        """Return the last distributed run of this call on ``qid``, if any."""
        return self._runs.get((canonical_qid(qid), call_key(task_name, invocation)))


class PublishedParameterTracker:
    """Which task last published each parameter alias, per qubit or coupling."""

    def __init__(self) -> None:
        self._names_by_task: dict[tuple[str, str, str], set[str]] = {}
        self._owner: dict[tuple[str, str, str], tuple[str, str, str]] = {}

    def reconcile(
        self,
        published_names: set[str],
        task_name: str,
        task_type: str,
        qid: str,
        calib_data: Iterable[CalibDataModel],
    ) -> None:
        """Record a completed run's aliases and remove the ones its rerun dropped.

        An alias is removed from ``calib_data`` only while the same task still owns it,
        so a value another task published since is kept.
        """
        if task_type not in (TaskTypes.QUBIT, TaskTypes.COUPLING):
            return
        task_key = (task_name, task_type, qid)
        previous_names = self._names_by_task.get(task_key, set())
        targets = list(calib_data)
        for name in previous_names - published_names:
            owner_key = (task_type, qid, name)
            if self._owner.get(owner_key) == task_key:
                for current in targets:
                    data = current.qubit if task_type == TaskTypes.QUBIT else current.coupling
                    data.get(qid, {}).pop(name, None)
                del self._owner[owner_key]
        for name in published_names:
            self._owner[(task_type, qid, name)] = task_key
        self._names_by_task[task_key] = published_names

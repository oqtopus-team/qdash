"""What becomes of a batch's results that do not stand as it stored them.

A batch writes the calibration database, provenance, and the backend's parameter files while it
runs, before the scheduler accepted its results. :class:`Retractor` settles the difference once
it did:

- A value the database acknowledged is retracted when an input of its op was invalidated
  meanwhile, when the device state is unknown, or when the scheduler's store refused it: the
  database, provenance and the files get back what they held, or lose the value when what they
  held cannot be used either. No other session, now or later, takes it for calibrated.
- The calibration notes of the results the driver reports are published, and those of a value
  that is gone are cleared.
- What else an op that did not succeed may have written is held invalid by this session, never
  taken for verified.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from qdash.common.utils.redaction import error_diagnostic
from qdash.plugin_sdk import DeferredCalibrationNoteCapability
from qdash.plugin_sdk.qubit import resolve_qid
from qdash.repository.calibration_state import (
    CalibrationTarget,
    CalibrationWriteOptions,
    StoredParameter,
)
from qdash.workflow.backends.adapters import backend_params_updater, resolve_backend_capability
from qdash.workflow.core import TargetId
from qdash.workflow.execution.batch_runner import stored_parts
from qdash.workflow.execution.task.results.native_export import (
    restore_stored,
    still_held,
    undo_export,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence

    from qdash.plugin_sdk import ParamsUpdater
    from qdash.repository.calibration_state import CalibrationWriteResult
    from qdash.workflow.core import ParamStore, Scheduler, TaskRun
    from qdash.workflow.core.operation import Batch, ParamKey
    from qdash.workflow.core.parameters import ParamValue
    from qdash.workflow.execution.batch_runner import OpResult
    from qdash.workflow.execution.guards import Writes
    from qdash.workflow.execution.record.record import ExecutionRecord
    from qdash.workflow.execution.session import ExecutionSession

__all__ = ["Prior", "Retractor", "written_by"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Prior:
    """The record of a parameter before a batch wrote it, and what it was computed from."""

    record: ParamValue
    ancestry: Mapping[ParamKey, int]

    def recommit(self, store: ParamStore, key: ParamKey) -> None:
        """Make it current again, if it is not, no longer usable than it was."""
        if store.current(key) is self.record:
            return
        since, until = self.record.valid_from, self.record.expires_at
        store.commit(
            key,
            self.record.value,
            at=since,
            ttl_s=None if until is None else until - since,
            dependency_versions=self.ancestry,
        )


@dataclass
class _Retraction:
    """What became of each value a retracted op stored, by parameter."""

    restored: dict[str, Any] = field(default_factory=dict)
    """Taken back, and what was there before can be used: the backend's files get it back."""
    cleared: dict[str, Any] = field(default_factory=dict)
    """Taken back, and what was there before cannot be used either: the files lose it too."""
    superseded: dict[str, Any] = field(default_factory=dict)
    """Left alone: a newer write replaced it."""
    failed: dict[str, Any] = field(default_factory=dict)
    """May still be stored."""

    @property
    def kept(self) -> dict[str, Any]:
        return {**self.superseded, **self.failed}


class Retractor:
    """Takes back, publishes, or holds what the batches of one run left (see the module
    docstring). What it could not undo is added to the run's ``errors``, by op ID."""

    def __init__(
        self,
        session: ExecutionSession,
        scheduler: Scheduler,
        record: ExecutionRecord,
        errors: dict[str, str],
    ) -> None:
        self.session = session
        self.scheduler = scheduler
        self.record = record
        self.errors = errors

    def prior_values(self, stored: Mapping[str, CalibrationWriteResult]) -> dict[ParamKey, Prior]:
        """What the session holds for each parameter a batch ``stored``, by key: read before
        its completion replaces them, as :meth:`retract` needs those of the ops it retracts."""
        store = self.session.store
        return {
            key: Prior(record, store.ancestry(key))
            for site, written in stored.items()
            for name in written.updated_values
            if (record := store.current(key := (site, name))) is not None
        }

    def publish_notes(
        self, batch: Batch, noted: Mapping[str, Mapping[str, Any]], withheld: Collection[str]
    ) -> None:
        """Publish the calibration note entries ``noted`` per target of ``batch``, rejected
        results included, but not those of the ``withheld`` ops, measured with an invalidated
        input or ended ambiguous: a later execution, and this one's next session, start from
        the published note. Best effort: a note that could not be published fails nothing."""
        session, record = self.session, self.record
        notes = {
            op.op_id: note
            for op in batch.every_op
            if op.op_id not in withheld and (note := noted.get(op.sites[0], {}))
        }
        if not notes:
            return
        capability = resolve_backend_capability(session.backend, DeferredCalibrationNoteCapability)
        for op_id, note in notes.items():
            if capability is None:
                logger.warning("The backend cannot publish the note of %s", op_id)
                continue
            try:
                capability.publish_note(
                    note=note,
                    username=session.username,
                    chip_id=record.chip_id,
                    execution_id=record.execution_id,
                    project_id=record.project_id,
                )
            except Exception:
                logger.warning("The calibration note of %s was not published", op_id, exc_info=True)

    def _clear_note(self, op: TaskRun, names: Collection[str]) -> None:
        """Remove what the published calibration note holds for the parameters ``names`` of
        ``op``'s target, which no longer have a value. Best effort, as publishing is."""
        session, record = self.session, self.record
        capability = resolve_backend_capability(session.backend, DeferredCalibrationNoteCapability)
        if capability is None or not names:
            return
        try:
            capability.clear_note(
                parameter_names=sorted(names),
                username=session.username,
                chip_id=record.chip_id,
                execution_id=record.execution_id,
                project_id=record.project_id,
                qid=op.sites[0],
            )
        except Exception:
            logger.warning("The calibration note of %s was not cleared", op.op_id, exc_info=True)

    def retract(
        self,
        batch: Batch,
        void: Sequence[TaskRun],
        results: Mapping[str, OpResult],
        stored: Mapping[str, CalibrationWriteResult],
        prior: Mapping[ParamKey, Prior],
    ) -> None:
        """Retract the ``void`` ops of ``batch``, whose values (``stored``, by target) replaced
        the ``prior`` ones, and keep in the backend's parameter files what its other ops
        published. One without a result in ``results`` raised after its value was stored.

        Targets may share a field, such as a MUX setting. Only the first to export a value
        records its undo, so undoing that one also undoes the others: their stored values are
        exported again where the files no longer hold them, those of the other ops last."""
        session = self.session
        updater, problem = None, None
        try:
            updater = backend_params_updater(session.backend, session.chip_id)
        except Exception as error:
            problem = error_diagnostic(error)
        retractions: dict[str, _Retraction] = {}
        files: dict[str, dict[str, frozenset[str | int]]] = {}
        undos = [
            None if (result := results.get(op.sites[0])) is None else result.native_export_undo
            for op in void
        ]
        # The last export first: each undo then finds what its own export left.
        for index, op in reversed(list(enumerate(void))):
            undo = undos[index]
            result = results.get(op.sites[0])
            retracted = retractions[op.op_id] = self._retract_op(
                op, stored[op.sites[0]], result.task_id if result is not None else "", prior
            )
            self._clear_note(op, retracted.cleared)
            files[op.op_id] = {}
            if undo is None or not (retracted.restored or retracted.cleared):
                continue
            left = problem
            if left is None:
                files[op.op_id], left = undo_export(
                    updater,
                    undo,
                    retracted.restored,
                    retracted.cleared,
                    retracted.kept,
                    earlier=[first for first in undos[:index] if first is not None],
                )
            if left is not None:
                logger.warning(
                    "Backend parameter files of %s were not restored: %s", op.op_id, left
                )
                self.errors[op.op_id] += f"; backend parameter files not restored: {left}"
        for op in void:
            site, retracted = op.sites[0], retractions[op.op_id]
            previous = stored[site].previous_values
            # The same value as before has no undo; another one is of a target sharing the field.
            held = [
                name
                for name in still_held(updater, site, retracted.cleared)
                if still_held(updater, site, {name: previous[name]})
            ]
            if site not in results:
                # Its run never reported what it exported, so nothing could undo that either.
                left = {**retracted.restored, **retracted.cleared}
                held += [name for name in still_held(updater, site, left) if name not in held]
            if held:
                message = f"backend parameter files still hold a void value of {', '.join(held)}"
                logger.warning("%s: %s", op.op_id, message)
                self.errors[op.op_id] += f"; {message}"
        if any(files.values()):
            self._export_again(batch, results, retractions, files, updater)

    def _export_again(
        self,
        batch: Batch,
        results: Mapping[str, OpResult],
        retractions: Mapping[str, _Retraction],
        files: Mapping[str, Mapping[str, frozenset[str | int]]],
        updater: ParamsUpdater | None,
    ) -> None:
        """Export what the database holds for the ops of ``batch`` again, where undoing the
        export of another one of them, which changed those fields of ``files``, may have taken
        it away."""
        session = self.session
        # A value restored in the database may share a field cleared for another op.
        cleared = [op_id for op_id, found in retractions.items() if found.cleared]
        exports: list[tuple[TaskRun, Mapping[str, Any], Collection[str]]] = [
            (op, retractions[op.op_id].restored, cleared)
            for op in batch.every_op
            if op.op_id in retractions
        ]
        for op in batch.every_op:
            if op.op_id in retractions:
                exports.append((op, retractions[op.op_id].superseded, files))
            elif self.scheduler.status(op.op_id) == "succeeded":
                written = written_by(results.get(op.sites[0]))
                exports.append((op, written.updated_values if written else {}, files))
        lacking: list[str] = []
        for op, values, undone in exports:
            site = op.sites[0]
            undo = result.native_export_undo if (result := results.get(site)) else None
            wrote = undo.files if undo is not None else {}
            own = {name: file.fields.keys() for name, file in wrote.items() if file.fields}
            # A file where its own export wrote only other fields still holds its values.
            where = frozenset(
                name
                for op_id in undone
                if op_id != op.op_id
                for name, fields in files[op_id].items()
                if name not in own or fields & own[name]
            )
            # Only qubit outputs are ever exported.
            if not values or not where or TargetId(site).kind == "coupling":
                continue
            target = CalibrationTarget(session.project_id, session.chip_id, site, "qubit")
            left = restore_stored(
                updater,
                where,
                site,
                sorted(values),
                lambda wanted, target=target: (
                    session.state_store.read_parameters(target, names=wanted) or {}
                ),
            )
            if left is not None:
                lacking.append(left)
        if lacking:
            message = "; ".join(lacking)
            logger.warning("Backend parameter files may lack valid values: %s", message)
            for op_id in retractions:
                if files[op_id]:
                    self.errors[op_id] += (
                        f"; backend parameter files may lack valid values: {message}"
                    )

    def _retract_op(
        self,
        op: TaskRun,
        written: CalibrationWriteResult,
        task_id: str,
        prior: Mapping[ParamKey, Prior],
    ) -> _Retraction:
        """Take back what ``op`` stored (``written``, by the run ``task_id``) and may not stand,
        so that no other session takes it for calibrated.

        Each parameter gets the value it had before, exactly, when that one can still be used;
        otherwise it is removed, and this session holds it invalid until a new value is stored.
        Either happens only while the database still holds what ``op`` stored, at that revision:
        a newer write is never touched, be it of the same value, and the next read takes it as
        any other. Provenance follows each value taken back. What stays in the database, or had
        nothing to give way to, this session holds invalid.

        Until then, another session may still read what ``op`` stored: its writes and their
        retraction are not one transaction."""
        session, site, by = self.session, op.sites[0], _unverified(op)
        revoked = self.scheduler.revoked(op.op_id)
        retraction = _Retraction()
        kind = "coupling" if TargetId(site).kind == "coupling" else "qubit"
        target = CalibrationTarget(session.project_id, session.chip_id, site, kind)
        for name, value in sorted(written.updated_values.items()):
            key, revision = (site, name), written.revisions.get(name)
            replaced = (True, (revision or 1) - 1)
            # The session's own record says nothing of a value stored since it was read.
            before = prior.get(key) if session.last_revisions.get(key) == replaced else None
            restore = (
                name in written.previous_values
                and (before is None or before.record.is_valid(session.now()))
                # Nor may it come from a write this session never verified.
                and session.unverified_by(key, written.previous_values[name], replaced) is None
            )
            session.note_own_write(key, revision or 0)
            options = CalibrationWriteOptions(
                username=session.username,
                source="workflow",
                # A missing history snapshot must not bring the value back.
                rollback_on_history_failure=False,
                expected_parameters={name: StoredParameter(True, value)},
                expected_revisions=None if revision is None else {name: revision},
                # Nothing of the revoked value may stay merged into the one before.
                replace_existing=True,
            )
            try:
                if restore:
                    values = {name: written.previous_values[name]}
                    undone = session.state_store.apply_parameters(target, values, options)
                else:
                    undone = session.state_store.delete_parameter(target, name, options)
            except Exception:
                logger.exception("The void %s of %s was not taken back", name, op.op_id)
                retraction.failed[name] = value
                if not revoked:
                    session.hold_unverified(key, value, revision or 0, by=by)
                continue
            if not undone.applied:
                retraction.superseded[name] = value
                if not revoked:
                    session.hold_unverified(key, value, revision or 0, by=by)
                continue
            # A value the database never held, set by hand in the files, is not distrusted.
            in_files = restore or name not in written.previous_values
            (retraction.restored if in_files else retraction.cleared)[name] = value
            self._withdraw_provenance(site, name, value, task_id, restore_previous=restore)
            if not restore:
                session.last_revisions[key] = (False, 0)
                if not revoked:
                    # The store never took the void value, so it holds what that one replaced.
                    session.store.invalidate(key, by=by, create_if_missing=True)
                continue
            session.note_own_write(key, undone.revisions.get(name, 0))
            if before is not None:
                before.recommit(session.store, key)
            else:
                session.commit_stored(key, stored_parts(written.previous_values[name])[0])
        if retraction.failed:
            names = ", ".join(retraction.failed)
            self.errors[op.op_id] += f"; may still be stored in the database: {names}"
        return retraction

    def _withdraw_provenance(
        self, site: str, name: str, value: Any, task_id: str, *, restore_previous: bool
    ) -> None:
        """Withdraw the version recorded for ``value``, which the database no longer holds."""
        session = self.session
        recorder = session.history.provenance_recorder
        if session.project_id is None or recorder is None:
            return
        fields: Mapping[str, Any] = value if isinstance(value, dict) else {}
        recorder.withdraw_parameter(
            project_id=session.project_id,
            parameter_name=name,
            # A coupling's output may be recorded on one of its qubits.
            qid=resolve_qid(site, fields.get("qid_role") or ""),
            execution_id=fields.get("execution_id") or self.record.execution_id,
            task_id=fields.get("task_id") or task_id,
            restore_previous=restore_previous,
        )

    def hold_unverified(self, op: TaskRun, writes: Writes) -> None:
        """Hold what the write of ``op``, which failed, stored, as invalid: an
        acknowledged write at the revisions it reported; an unacknowledged one is suspected
        and read back now (or by the next read, if this one fails)."""
        session, site = self.session, op.sites[0]
        by = _unverified(op)
        written = writes.applied.get(site)
        if written is not None:
            for name in sorted(written.updated_values):
                session.hold_unverified(
                    (site, name),
                    written.updated_values[name],
                    written.revisions.get(name, 0),
                    by=by,
                )
            return
        attempted = writes.attempted.get(site)
        if attempted is None or session.project_id is None:
            return
        session.suspect({(site, name): task_id for name, task_id in attempted.items()}, by=by)
        try:
            session.sync_sites(session.project_id, {site: frozenset(attempted)})
        except Exception:
            logger.exception("The unacknowledged write of %s was not read back", op.op_id)

    def hold_lost(self, op: TaskRun, baseline: Mapping[ParamKey, tuple[bool, int]]) -> None:
        """Hold every write ``op`` was planned to make, in a batch whose outcome was lost
        (its worker no longer runs, so nothing lands later), as unverified: any revision
        past the one seen when it was sent (``baseline``), now or at any later read."""
        session, project_id = self.session, self.session.project_id
        if project_id is None or not op.writes:
            return
        for key in op.writes:
            session.unverified_writes.lose(key, _unverified(op), baseline.get(key, (False, 0)))
        sites: dict[str, set[str]] = {}
        for site, name in op.writes:
            sites.setdefault(site, set()).add(name)
        try:
            session.sync_sites(project_id, {s: frozenset(names) for s, names in sites.items()})
        except Exception:
            logger.exception("The lost writes of %s were not read back", op.op_id)


def _unverified(op: TaskRun) -> str:
    """Why a value ``op`` may have stored without succeeding is held invalid."""
    return f"{op.op_id}: written but not verified"


def written_by(result: OpResult | None) -> CalibrationWriteResult | None:
    """What the successful run ``result`` published to the database, if anything."""
    return result.calibration_write if result is not None and result.published else None

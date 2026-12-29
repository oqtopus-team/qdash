"""Bring a backend's params files in line with the calibration database before they are pushed.

An execution says which parameters it published; the database says what their values are now.
:class:`ParamsSync` writes the stored values and reports, for each parameter, whether the files
are known to hold the current one. Only then may a file be published: a value that could not be
read or written, was deleted, is missing (``None``, unlike a measured ``0``), is not settled yet,
or keeps changing is a problem, never a guess. A ``VerifiedParamsUpdater`` reads its writes back.
For an exporter with only ``update``, a call that did not raise is all there is to go by.

Other tasks commit while the qubits are written one after another. Each pass reads every qubit
again and skips those still at the revision their values were read at, so the last pass over a
qubit is always a check without a write.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from qdash.datamodel.task import NativeExportStatus
from qdash.plugin_sdk import VerifiedParamsUpdater
from qdash.repository.calibration_state import CalibrationTarget
from qdash.workflow.engine.task.results.native_export import NO_VALUE, export_parameters

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from qdash.plugin_sdk import ParamsUpdater
    from qdash.repository.backend_apply_lease import HeldBackendResources
    from qdash.repository.calibration_state import CalibrationStateStore, TargetRevision

# Passes that may write, before the one that only checks.
_MAX_WRITE_PASSES: Final = 3
# Pause before a value that is not settled yet is read again.
_SETTLE_SECONDS: Final = 0.5

NOT_STORED: Final = "the calibration database no longer holds it"
UNREADABLE: Final = "the calibration database could not be read"
UNSETTLED: Final = "its latest write has not settled"
UNSTABLE: Final = "it kept changing"
NOT_CONFIRMED: Final = "its export could not be confirmed"


@dataclass
class _Qubit:
    """What one qubit's files are known to hold."""

    published: dict[str, Any]
    revision: TargetRevision | None = None
    synced: dict[str, Any] | None = None
    failed: dict[str, str] = field(default_factory=dict)
    problems: dict[str, str] = field(default_factory=dict)
    files: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class ParamsSyncResult:
    """Which params files may be published.

    Attributes
    ----------
    files
        The files that hold a current value of the execution, changed or not.
    withheld
        The files that may hold an outdated value.
    every_file_withheld
        Set when the exporter cannot say which files a problem affects.
    problems
        One line for each parameter with a problem.
    """

    files: frozenset[str] = frozenset()
    withheld: frozenset[str] = frozenset()
    every_file_withheld: bool = False
    problems: tuple[str, ...] = ()


class ParamsSync:
    """Writes the stored values of published parameters while its caller holds the leases."""

    def __init__(
        self,
        store: CalibrationStateStore,
        updater: ParamsUpdater,
        resources: HeldBackendResources,
        *,
        project_id: str,
        chip_id: str,
    ) -> None:
        self._store = store
        self._updater = updater
        self._resources = resources
        self._project_id = project_id
        self._chip_id = chip_id

    def run(self, publishable: Mapping[str, dict[str, Any]]) -> ParamsSyncResult:
        """Sync the ``publishable`` parameters of each qubit.

        Raises
        ------
        BackendApplyLeaseLostError
            Another transaction took the files over; nothing was written after that.
        """
        qubits = {qid: _Qubit(dict(params)) for qid, params in publishable.items()}
        for remaining in reversed(range(_MAX_WRITE_PASSES + 1)):
            again = [
                self._sync(qid, qubit, may_write=remaining > 0) for qid, qubit in qubits.items()
            ]
            if not any(again):
                break
            if remaining and any(UNSETTLED in item.problems.values() for item in qubits.values()):
                time.sleep(_SETTLE_SECONDS)
        return self._result(qubits)

    def _sync(self, qid: str, qubit: _Qubit, *, may_write: bool) -> bool:
        """Read one qubit and write what changed; whether it must be read again."""
        target = CalibrationTarget(
            project_id=self._project_id, chip_id=self._chip_id, qid=qid, target_type="qubit"
        )
        try:
            state = self._store.read_state(target)
        except Exception:
            qubit.revision = None
            qubit.problems = dict.fromkeys(qubit.published, UNREADABLE)
            return True
        if state is None:
            qubit.revision = None
            qubit.problems = dict.fromkeys(qubit.published, NOT_STORED)
            return False
        if qubit.revision == state.revision:
            return False
        problems = {
            name: UNSETTLED if name in state.unsettled else NOT_STORED
            for name in qubit.published
            if name in state.unsettled or name not in state.parameters
        }
        current = {name: state.parameters[name] for name in qubit.published if name not in problems}
        changed = {
            name: item
            for name, item in current.items()
            if qubit.synced is None or name not in qubit.synced or qubit.synced[name] != item
        }
        if changed and may_write:
            self._export(qid, qubit, changed)
        elif changed:
            problems |= dict.fromkeys(changed, UNSTABLE)
        unsettled = UNSETTLED in problems.values()
        qubit.problems = problems | {
            name: error for name, error in qubit.failed.items() if name in current
        }
        # An unsettled value settles without a new revision, so it has to be read again.
        qubit.revision = None if unsettled else state.revision
        return unsettled or bool(changed)

    def _export(self, qid: str, qubit: _Qubit, parameters: dict[str, Any]) -> None:
        """Write ``parameters`` under the leases and note which ones are confirmed."""

        def before_write() -> None:
            # Raises when the leases were lost, which ends the whole sync.
            self._resources.renew()

        result = export_parameters(
            self._updater, qid, parameters, before_write=before_write, verify_first=True
        )
        outcomes = {outcome.parameter_name: outcome for outcome in result.outcomes}
        for name in parameters:
            outcome = outcomes.get(name)
            # An unmapped parameter is in no file. One without a value was not written, so its
            # file, if it has one, still holds an earlier value.
            confirmed = outcome is not None and (
                outcome.status == NativeExportStatus.COMPLETED
                or (
                    outcome.status == NativeExportStatus.NOT_APPLICABLE
                    and outcome.error != NO_VALUE
                )
            )
            if confirmed:
                qubit.failed.pop(name, None)
            else:
                error = outcome.error if outcome is not None else result.error
                qubit.failed[name] = error or NOT_CONFIRMED
        qubit.files |= result.changed_files
        qubit.synced = {**(qubit.synced or {}), **parameters}

    def _result(self, qubits: Mapping[str, _Qubit]) -> ParamsSyncResult:
        files: set[str] = set()
        withheld: set[str] = set()
        every_file = False
        problems: list[str] = []
        for qid, qubit in qubits.items():
            confirmed = [name for name in qubit.published if name not in qubit.problems]
            problems += [f"{name} of qubit {qid}: {why}" for name, why in qubit.problems.items()]
            if isinstance(self._updater, VerifiedParamsUpdater):
                try:
                    files |= self._targets(qubit, confirmed)
                    withheld |= self._targets(qubit, qubit.problems)
                except Exception:
                    every_file = True
            else:
                files |= qubit.files
                # ``update`` is the only one to know the files, so any may be affected.
                every_file = every_file or bool(qubit.problems)
        return ParamsSyncResult(
            files=frozenset(files - withheld),
            withheld=frozenset(withheld),
            every_file_withheld=every_file,
            problems=tuple(problems),
        )

    def _targets(self, qubit: _Qubit, names: Iterable[str]) -> set[str]:
        """The files ``names`` are mapped to, whether or not a write changed them."""
        updater = self._updater
        parameters = {name: (qubit.synced or {}).get(name, qubit.published[name]) for name in names}
        if not parameters or not isinstance(updater, VerifiedParamsUpdater):
            return set()
        return updater.target_files(parameters)

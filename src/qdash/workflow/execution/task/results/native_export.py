"""Write published calibration values to a backend's native parameters and say what landed.

The calibration database is written first and stays authoritative; no transaction or lock
spans it and the backend's files. An export therefore never raises for a failure: it returns
what is known about each parameter, and :func:`record_result` turns that into the
``NativeExportRecord`` stored with the task result. ``ResultSaver`` uses it for a measured
result and ``NativeExportReconciler`` for a retry.

:func:`export_current` closes the race with other writers. It reads the database again after
each write; when a value changed meanwhile, the newer one is exported over it. A writer that
commits after that read exports its own value.

Only a :class:`~qdash.plugin_sdk.VerifiedParamsUpdater` can confirm a write. For an exporter
that offers only ``update``, a completed export is recorded with ``verified=False``, and an
``update`` that raised leaves its parameters ``unknown``, since part of them may be written.
Such an ambiguous write is never followed by another one automatically.

Everything an exporter reports (errors and file identifiers) is redacted before it reaches a
record.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final, Protocol

from pydantic import BaseModel

from qdash.common.utils.datetime import now
from qdash.common.utils.redaction import error_diagnostic, safe_text
from qdash.datamodel.task import (
    RECOVERABLE_NATIVE_EXPORT_STATUSES,
    NativeExportParameterOutcome,
    NativeExportRecord,
    NativeExportStatus,
)
from qdash.plugin_sdk import (
    ParamsApplyRecord,
    ParamsFieldUndo,
    ParamsFileUndo,
    VerifiedParamsUpdater,
)
from qdash.repository.calibration_state.types import stored_values_equal

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from datetime import datetime

    from qdash.plugin_sdk import ParamsUpdater

    ReadStored = Callable[[Sequence[str]], Mapping[str, Any]]
    BeforeWrite = Callable[[], str | None]

logger = logging.getLogger(__name__)

_IDENTITY_FIELDS = ("value", "unit", "execution_id", "task_id")
# Exports in a row whose values were replaced while they were written.
_MAX_PASSES: Final = 3
SETTLED: Final = frozenset(
    {
        NativeExportStatus.COMPLETED,
        NativeExportStatus.SUPERSEDED,
        NativeExportStatus.NOT_APPLICABLE,
    }
)
"""Outcomes that leave nothing to export for a parameter."""
INTERRUPTED: Final = "The export started and has not reported back"
UNVERIFIABLE: Final = (
    "An earlier export may have run and this exporter cannot verify it, so it was not repeated. "
    "Retry with allow_unverified_retry=True to write the values again"
)
NO_VALUE: Final = "The parameter has no measured value to export"
SUPERSEDED: Final = "The calibration database holds a newer value"
DELETED: Final = "The calibration database no longer holds this parameter"
_UNSETTLED: Final = (
    f"The stored values kept changing during {_MAX_PASSES} exports; the native parameters may "
    "hold an older one"
)

CHECKPOINT_FAILED: Final = (
    "The export record could not be stored in task history, so nothing was exported"
)

HANDED_OVER: Final = (
    "Another worker is still exporting what an earlier run of this task published; the values "
    "were left to the next reconciliation"
)

NATIVE_EXPORT_CLAIM_TTL: Final = timedelta(seconds=300)
"""How long a worker owns an export it started. It must outlast one ``update`` of the slowest
exporter: once it expired, another worker may export the same parameters."""

# Each repetition follows one more run of the same task publishing during one export.
_MAX_STORE_ATTEMPTS: Final = 5

_Outcomes = tuple[NativeExportParameterOutcome, ...]


class NativeExportStore(Protocol):
    """The part of the task result history a worker stores its export records through."""

    def update_native_export(
        self,
        *,
        project_id: str | None,
        task_id: str,
        native_export: NativeExportRecord,
        expected: NativeExportRecord | None = None,
        unclaimed_at: datetime | None = None,
    ) -> bool:
        """Store the record on the task result and return whether it was stored.

        Atomically, and only while the stored record is the revision ``expected``, or there
        is none when it is omitted; with ``unclaimed_at``, also only when no worker holds an
        unexpired claim on it then.
        """
        ...

    def find_native_export(
        self, *, project_id: str | None, task_id: str
    ) -> tuple[bool, NativeExportRecord | None]:
        """Whether the task result exists, and its native export record if it has one."""
        ...


@dataclass(frozen=True)
class NativeExportResult:
    """What one export did.

    ``wrote`` says whether the exporter's ``update`` was called, even if it raised. File
    identifiers are redacted. ``apply_record`` is what a :class:`VerifiedParamsUpdater` needs to
    undo its writes (see :func:`undo_export`), also those of an ``apply`` that raised part way;
    None when it changed nothing or cannot undo.
    """

    status: NativeExportStatus
    outcomes: _Outcomes = ()
    changed_files: frozenset[str] = field(default_factory=frozenset)
    unmapped: frozenset[str] = field(default_factory=frozenset)
    error: str | None = None
    wrote: bool = False
    apply_record: ParamsApplyRecord | None = None


NOT_EXPORTED: Final = NativeExportResult(status=NativeExportStatus.NOT_APPLICABLE)
"""The backend has no exporter, so there was nothing to do."""


def parameter_version(stored: object) -> dict[str, Any]:
    """The value and producer of a stored parameter, enough to recognize it later."""
    if isinstance(stored, BaseModel):
        stored = stored.model_dump()
    if not isinstance(stored, Mapping):
        return {"value": stored}
    version = {name: stored.get(name) for name in _IDENTITY_FIELDS}
    version["calibrated_at"] = stored.get("calibrated_at")
    return version


def same_version(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    """Whether two parameter versions are one publication of one value.

    ``calibrated_at`` is not compared, because MongoDB stores it with less precision. An
    equal value another task published is another version.
    """
    return stored_values_equal(left.get("value"), right.get("value")) and all(
        (left.get(name) or "") == (right.get(name) or "") for name in _IDENTITY_FIELDS[1:]
    )


def superseded_parameters(record: NativeExportRecord, stored: Mapping[str, Any]) -> dict[str, str]:
    """The published parameters not stored as recorded any more, with the reason for each.

    A parameter queued in ``resync_parameters`` is to be exported as it is stored now, so only
    its deletion counts.
    """
    reasons = {}
    for name in record.published_parameters:
        recorded = record.parameter_versions.get(name)
        if name not in stored:
            reasons[name] = DELETED
        elif name in record.resync_parameters:
            continue
        elif recorded is None or not same_version(recorded, parameter_version(stored[name])):
            reasons[name] = SUPERSEDED
    return reasons


def can_verify(updater: ParamsUpdater) -> bool:
    """Whether ``updater`` can read its writes back."""
    return isinstance(updater, VerifiedParamsUpdater)


def failed_export(error: Exception | str) -> NativeExportResult:
    """The result of an export that failed before its exporter was asked to write."""
    diagnostic = safe_text(error) if isinstance(error, str) else error_diagnostic(error)
    return NativeExportResult(status=NativeExportStatus.FAILED, error=diagnostic)


def outcomes_of(
    names: Iterable[str], status: NativeExportStatus, error: str | None = None
) -> _Outcomes:
    """The same outcome for each of ``names``."""
    return tuple(
        NativeExportParameterOutcome(parameter_name=name, status=status, error=error)
        for name in names
    )


def settled_status(outcomes: Iterable[NativeExportParameterOutcome]) -> NativeExportStatus:
    """The status of an export without an error, from the outcome of each parameter."""
    statuses = {outcome.status for outcome in outcomes}
    for unsettled in (
        NativeExportStatus.UNKNOWN,
        NativeExportStatus.FAILED,
        NativeExportStatus.PENDING,
    ):
        if unsettled in statuses:
            return unsettled
    if len(statuses) == 1:
        return statuses.pop()
    if NativeExportStatus.COMPLETED in statuses:
        return NativeExportStatus.PARTIAL
    return NativeExportStatus.NOT_APPLICABLE


def mark_superseded(result: NativeExportResult, reasons: Mapping[str, str]) -> NativeExportResult:
    """``result`` with the parameters in ``reasons`` reported as superseded.

    A parameter whose export failed or is unknown keeps that outcome: the backend may still
    hold an older value, so it has to stay recoverable.
    """
    outcomes_by_name = {outcome.parameter_name: outcome for outcome in result.outcomes}
    for name, reason in reasons.items():
        outcome = outcomes_by_name.get(name) or NativeExportParameterOutcome(
            parameter_name=name, status=NativeExportStatus.NOT_APPLICABLE
        )
        if outcome.status in {NativeExportStatus.COMPLETED, NativeExportStatus.NOT_APPLICABLE}:
            outcomes_by_name[name] = outcome.model_copy(
                update={"status": NativeExportStatus.SUPERSEDED, "error": reason}
            )
    outcomes = tuple(outcomes_by_name.values())
    return replace(
        result,
        outcomes=outcomes,
        unmapped=result.unmapped - reasons.keys(),
        status=result.status if result.error is not None else settled_status(outcomes),
    )


def keep_exported_versions(
    outcomes: Iterable[NativeExportParameterOutcome],
    earlier: Iterable[NativeExportParameterOutcome],
) -> _Outcomes:
    """``outcomes`` with the version an ``earlier`` one says the backend was given.

    Only for a parameter this attempt did not write. An uncertain write, now or earlier, leaves
    it open what the backend holds.
    """
    given = {
        outcome.parameter_name: outcome.exported_version
        for outcome in earlier
        if outcome.status not in {NativeExportStatus.UNKNOWN, NativeExportStatus.FAILED}
    }
    return tuple(
        outcome.model_copy(update={"exported_version": given.get(outcome.parameter_name)})
        if outcome.exported_version is None
        and outcome.status in {NativeExportStatus.SUPERSEDED, NativeExportStatus.NOT_APPLICABLE}
        else outcome
        for outcome in outcomes
    )


def record_result(record: NativeExportRecord, result: NativeExportResult) -> NativeExportRecord:
    """``record`` after an export that ended with ``result``.

    A refusal to write, whose status is ``unknown``, is not counted as an attempt.
    """
    failed = result.error is not None and result.status != NativeExportStatus.UNKNOWN
    exported = [
        outcome for outcome in result.outcomes if outcome.status == NativeExportStatus.COMPLETED
    ]
    unverified = {
        name for outcome in result.outcomes if not outcome.verified for name in outcome.target_files
    }
    return record.model_copy(
        update={
            "status": result.status,
            "changed_files": sorted(result.changed_files),
            "verified_files": sorted(
                {
                    name
                    for outcome in result.outcomes
                    if outcome.verified
                    for name in outcome.target_files
                }
                - unverified
            ),
            "unmapped_parameters": sorted(result.unmapped),
            "parameter_outcomes": sorted(result.outcomes, key=lambda item: item.parameter_name),
            "verified": result.error is None
            and bool(exported)
            and all(outcome.verified for outcome in exported),
            "attempts": record.attempts + int(result.wrote or failed),
            "error": result.error,
            "updated_at": now(),
            "claim_expires_at": None,
            "claim_id": None,
        }
    )


def next_revision(
    record: NativeExportRecord, previous: NativeExportRecord | None
) -> NativeExportRecord:
    """``record`` as the stored change that follows ``previous``."""
    revision = 1 if previous is None else previous.revision + 1
    return record.model_copy(update={"revision": revision})


def claimed(record: NativeExportRecord, ttl: timedelta, claim_id: str) -> NativeExportRecord:
    """``record`` owned by the worker that stores it until ``ttl`` from now.

    ``claim_id`` is unique to the attempt and stays the same when the claim is renewed.
    """
    return record.model_copy(update={"claim_expires_at": now() + ttl, "claim_id": claim_id})


def may_have_run(record: NativeExportRecord, name: str) -> bool:
    """Whether an earlier export of ``name`` may have run without its effect being known.

    A pending or unknown record without an outcome for ``name`` was interrupted, unless the
    parameter was only queued and no worker ever took it up, which would have recorded its
    version. An export that failed before it wrote leaves no outcome.
    """
    for outcome in record.parameter_outcomes:
        if outcome.parameter_name == name:
            return outcome.status in {NativeExportStatus.UNKNOWN, NativeExportStatus.FAILED}
    interrupted = record.status in {NativeExportStatus.PENDING, NativeExportStatus.UNKNOWN}
    return interrupted and name in record.parameter_versions


def following(record: NativeExportRecord, earlier: NativeExportRecord) -> NativeExportRecord:
    """``record`` of a new publication as the stored change after ``earlier``.

    What ``earlier`` still had to export stays recoverable with its outcome. A parameter the
    new publication names as well is queued: the run that stores its record last is not
    always the one that published last, so only the database tells which value to export.
    """
    record = next_revision(record, earlier)
    same_target = all(
        getattr(record, name) == getattr(earlier, name)
        for name in ("backend", "chip_id", "qid", "target_type")
    )
    if not same_target:
        return record
    known = {outcome.parameter_name: outcome for outcome in earlier.parameter_outcomes}
    recoverable = earlier.status in RECOVERABLE_NATIVE_EXPORT_STATUSES
    queued = set(earlier.resync_parameters)
    kept = []
    for name in earlier.published_parameters:
        unsettled = name in queued or (
            recoverable and (name not in known or known[name].status not in SETTLED)
        )
        if name not in record.published_parameters:
            if recoverable or unsettled:
                kept.append(name)
        elif unsettled:
            kept.append(name)
            queued.add(name)
        elif name in known and known[name].exported_version is not None:
            # Nothing was left to export, but what the backend was given still counts.
            kept.append(name)
            version = record.parameter_versions.get(name, {})
            known[name] = given_already(known[name], version) or known[name].model_copy(
                update={"status": NativeExportStatus.PENDING, "error": None}
            )
    present = {outcome.parameter_name for outcome in record.parameter_outcomes}
    return record.model_copy(
        update={
            "published_parameters": sorted({*record.published_parameters, *kept}),
            "parameter_versions": {
                name: earlier.parameter_versions[name]
                for name in kept
                if name in earlier.parameter_versions
            }
            | record.parameter_versions,
            "parameter_outcomes": [
                *record.parameter_outcomes,
                *(
                    known.get(name)
                    or NativeExportParameterOutcome(
                        parameter_name=name,
                        status=NativeExportStatus.UNKNOWN
                        if may_have_run(earlier, name)
                        else NativeExportStatus.PENDING,
                    )
                    for name in kept
                    if name not in present
                ),
            ],
            "resync_parameters": sorted({*record.resync_parameters, *queued}),
        }
    )


def dequeued(
    record: NativeExportRecord, stored: Mapping[str, Mapping[str, Any]]
) -> NativeExportRecord:
    """``record`` without the queued parameters that are settled, at the version they are now.

    ``stored`` holds the versions read from the database, for a parameter that had nothing to
    export. A deleted one is settled too; one that failed or is uncertain stays queued.
    """
    if not record.resync_parameters:
        return record
    versions = dict(record.parameter_versions)
    remaining = set(record.resync_parameters)
    for outcome in record.parameter_outcomes:
        name = outcome.parameter_name
        if name not in remaining or outcome.status not in SETTLED:
            continue
        remaining.discard(name)
        version = (
            outcome.exported_version
            if outcome.status == NativeExportStatus.COMPLETED
            else stored.get(name)
        )
        if version is not None:
            versions[name] = dict(version)
    return record.model_copy(
        update={"parameter_versions": versions, "resync_parameters": sorted(remaining)}
    )


def given_already(
    outcome: NativeExportParameterOutcome | None, version: Mapping[str, Any]
) -> NativeExportParameterOutcome | None:
    """The completed ``outcome`` when the backend is known to have been given ``version``."""
    if outcome is None or outcome.exported_version is None:
        return None
    if outcome.status in {NativeExportStatus.UNKNOWN, NativeExportStatus.FAILED}:
        return None
    if not same_version(outcome.exported_version, version):
        return None
    return outcome.model_copy(update={"status": NativeExportStatus.COMPLETED, "error": None})


def store_owned(
    repo: NativeExportStore,
    record: NativeExportRecord,
    held: NativeExportRecord,
    *,
    project_id: str | None,
    task_id: str,
) -> NativeExportRecord | None:
    """Store ``record`` over ``held``, which this worker claimed; None when the claim is lost.

    While the worker held the claim, another run of the task may have added a publication to
    the stored record. The claim survives that, and so does the publication: see
    :func:`_with_resync`. Returns the record as stored.
    """
    for _ in range(_MAX_STORE_ATTEMPTS):
        following_record = next_revision(
            _with_resync(record, held) if held.resync_requested else record, held
        )
        if repo.update_native_export(
            project_id=project_id,
            task_id=task_id,
            native_export=following_record,
            expected=held,
        ):
            return following_record
        _, stored = repo.find_native_export(project_id=project_id, task_id=task_id)
        if stored is None or held.claim_id is None or stored.claim_id != held.claim_id:
            return None
        held = stored
    return None


def _with_resync(record: NativeExportRecord, held: NativeExportRecord) -> NativeExportRecord:
    """``record`` with the parameters another run queued on ``held``.

    A record that still claims the export keeps the request. A final one becomes pending, so
    the next reconciliation exports what the database then holds for each queued parameter.
    Such a parameter is pending too, which is no uncertain write; an uncertain one stays
    uncertain. The version the backend was given is kept, to tell whether a write is needed.
    """
    queued = {
        "published_parameters": sorted(held.published_parameters),
        "resync_parameters": sorted(held.resync_parameters),
    }
    if record.claim_id is not None:
        return record.model_copy(update={**queued, "resync_requested": True})
    outcomes = {outcome.parameter_name: outcome for outcome in record.parameter_outcomes}
    for name in held.published_parameters:
        outcome = outcomes.get(name) or NativeExportParameterOutcome(
            parameter_name=name, status=NativeExportStatus.PENDING
        )
        uncertain = outcome.status in {NativeExportStatus.UNKNOWN, NativeExportStatus.FAILED}
        if name in held.resync_parameters and not uncertain:
            outcome = outcome.model_copy(
                update={"status": NativeExportStatus.PENDING, "error": None}
            )
        outcomes[name] = outcome
    return record.model_copy(
        update={
            **queued,
            "status": NativeExportStatus.PENDING,
            "parameter_outcomes": [outcomes[name] for name in sorted(outcomes)],
            "verified": False,
            "resync_requested": False,
        }
    )


def export_current(
    updater: ParamsUpdater,
    qid: str,
    parameters: Mapping[str, Any],
    *,
    read: ReadStored,
    versions: Mapping[str, Mapping[str, Any]] | None = None,
    before_write: BeforeWrite | None = None,
    verify_first: bool = True,
) -> tuple[NativeExportResult, frozenset[str]]:
    """Export ``parameters``, following values that are replaced while they are written.

    ``read`` returns the stored form of the named parameters, and ``versions`` the stored
    versions of ``parameters`` when these are not in stored form. Returns the result, whose
    completed outcomes name the version the backend was given, and the names whose stored
    value is no longer the one in ``parameters``. A deleted parameter is reported as
    superseded. Never raises an ``Exception``.
    """
    verifiable = can_verify(updater)
    current = dict(parameters)
    known = {name: parameter_version(item) for name, item in current.items()} | dict(versions or {})
    replaced: set[str] = set()
    deleted: dict[str, str] = {}
    newer: dict[str, Any] = {}
    given: dict[str, dict[str, Any]] = {}
    batch = current
    result = NOT_EXPORTED
    for _ in range(_MAX_PASSES):
        latest = export_parameters(
            updater, qid, batch, before_write=before_write, verify_first=verify_first
        )
        result = _merged(result, latest, batch)
        given |= {
            outcome.parameter_name: dict(known[outcome.parameter_name])
            for outcome in latest.outcomes
            if outcome.status == NativeExportStatus.COMPLETED
        }
        # Values the backend already held cannot have overwritten a newer export, and an
        # unverifiable write that raised must not be repeated without the caller's consent.
        if not latest.wrote or (latest.error is not None and not verifiable):
            break
        verify_first = True
        try:
            stored = read(list(current))
        except Exception as error:
            result = _unconfirmed(
                result,
                current,
                f"Could not confirm that the exported values are current: {error_diagnostic(error)}",
            )
            break
        deleted |= {name: DELETED for name in current if name not in stored}
        current = {name: item for name, item in current.items() if name in stored}
        newer = {
            name: stored[name]
            for name in current
            if not same_version(known[name], parameter_version(stored[name]))
        }
        if not newer:
            break
        logger.info("Calibration of qid=%s changed during its export: %s", qid, sorted(newer))
        replaced.update(newer)
        current |= newer
        known |= {name: parameter_version(item) for name, item in newer.items()}
        # A verified exporter skips what it already holds; another one gets only the news.
        batch = current if verifiable else newer
    else:
        result = _unconfirmed(result, newer, _UNSETTLED)
    outcomes = tuple(
        outcome.model_copy(update={"exported_version": given.get(outcome.parameter_name)})
        if outcome.status in SETTLED
        else outcome
        for outcome in result.outcomes
    )
    return mark_superseded(replace(result, outcomes=outcomes), deleted), frozenset(replaced)


def export_parameters(
    updater: ParamsUpdater,
    qid: str,
    parameters: Mapping[str, Any],
    *,
    before_write: BeforeWrite | None = None,
    verify_first: bool = False,
) -> NativeExportResult:
    """Export ``parameters`` of ``qid`` once and verify them when ``updater`` can.

    A parameter without a finite value is left out: a missing measurement never overwrites a
    native value. ``verify_first`` leaves out the values the backend already holds. ``before_write`` runs just before the exporter writes, and an error it returns
    stops the export. Never raises an ``Exception``.
    """
    exportable = {name: item for name, item in parameters.items() if _has_value(item)}
    missing = outcomes_of(
        (name for name in parameters if name not in exportable),
        NativeExportStatus.NOT_APPLICABLE,
        NO_VALUE,
    )
    if not exportable:
        return NativeExportResult(status=NativeExportStatus.NOT_APPLICABLE, outcomes=missing)
    if isinstance(updater, VerifiedParamsUpdater):
        return _export_verified(
            updater, qid, exportable, missing, before_write=before_write, verify_first=verify_first
        )
    return _export_unverified(updater, qid, exportable, missing, before_write=before_write)


def _merged(
    earlier: NativeExportResult, latest: NativeExportResult, batch: Iterable[str]
) -> NativeExportResult:
    """``latest`` of a chain of exports, with what ``earlier`` ones did that it did not redo."""
    if not earlier.wrote:
        return latest
    news = latest.outcomes
    if latest.error is not None and not news:
        # It failed before writing, so the backend still holds what was replaced since.
        news = outcomes_of(batch, NativeExportStatus.UNKNOWN, latest.error)
    outcomes = {item.parameter_name: item for item in (*earlier.outcomes, *news)}
    return replace(
        latest,
        outcomes=tuple(outcomes.values()),
        status=latest.status if latest.error is not None else settled_status(outcomes.values()),
        changed_files=earlier.changed_files | latest.changed_files,
        unmapped=earlier.unmapped | latest.unmapped,
        wrote=True,
        apply_record=_merged_record(earlier.apply_record, latest.apply_record),
    )


def _merged_record(
    earlier: ParamsApplyRecord | None, latest: ParamsApplyRecord | None
) -> ParamsApplyRecord | None:
    """One record undoing both applies: what was there before the first, over what the last
    wrote."""
    if earlier is None or latest is None:
        return latest if earlier is None else earlier
    files = dict(earlier.files)
    for name, undo in latest.files.items():
        first = files.get(name)
        if first is None:
            files[name] = undo
            continue
        fields = dict(first.fields)
        for key, change in undo.fields.items():
            fields[key] = replace(fields[key], written=change.written) if key in fields else change
        files[name] = replace(first, added_unit=first.added_unit or undo.added_unit, fields=fields)
    return ParamsApplyRecord(files)


def _unconfirmed(
    result: NativeExportResult, names: Iterable[str], error: str
) -> NativeExportResult:
    """``result`` with ``names`` failed: the backend may hold a value that was replaced."""
    affected = set(names)
    diagnostic = safe_text(error)
    return replace(
        result,
        status=NativeExportStatus.FAILED,
        error=diagnostic,
        outcomes=tuple(
            outcome.model_copy(
                update={
                    "status": NativeExportStatus.FAILED,
                    "verified": False,
                    "error": diagnostic,
                }
            )
            if outcome.parameter_name in affected and outcome.status == NativeExportStatus.COMPLETED
            else outcome
            for outcome in result.outcomes
        ),
    )


def undo_export(
    updater: ParamsUpdater | None,
    record: ParamsApplyRecord,
    restored: Mapping[str, Any],
    cleared: Mapping[str, Any],
    kept: Mapping[str, Any],
    *,
    earlier: Sequence[ParamsApplyRecord] = (),
) -> tuple[dict[str, frozenset[str | int]], str | None]:
    """Undo what an export wrote: the files of the ``restored`` parameters get back what they
    held, and those of the ``cleared`` ones lose the fields, since what they held must not be
    used again either.

    An exporter names its fields as it likes, so a file is left alone when it also holds one of
    the ``kept`` parameters, or both restored and cleared ones. Otherwise only the fields that
    still hold what the export wrote are changed, so a later writer's value stays. A cleared
    field that held what one of the ``earlier`` exports wrote gets that back: undoing that one
    too, which comes next, decides what becomes of it.

    Returns the fields it undid in each file it changed, which another target can share (see
    :func:`restore_stored`), and what it left in place. Never raises an ``Exception``.
    """
    if not isinstance(updater, VerifiedParamsUpdater):
        return {}, "the backend has no exporter that can undo a write"
    try:
        to_restore, to_clear, shared = (
            _file_names(updater.target_files(dict(parameters))) if parameters else frozenset[str]()
            for parameters in (restored, cleared, kept)
        )
    except Exception as error:
        return {}, error_diagnostic(error)
    changed: dict[str, frozenset[str | int]] = {}
    left: list[str] = []
    for name, undo in sorted(record.files.items()):
        if name not in to_restore | to_clear:
            if name not in shared:
                left.append(f"{name}: none of the exported parameters maps to this file any more")
            continue
        if name in shared:
            left.append(f"{name}: also holds parameters that were not removed")
            continue
        if name in to_restore & to_clear:
            left.append(f"{name}: holds both parameters to restore and parameters to remove")
            continue
        before = [other.files[name] for other in earlier if name in other.files]
        undoing = _clearing(undo, before) if name in to_clear else undo
        try:
            # One file at a time: an exporter names what it restored as it likes, so only this
            # tells a restored file from one a later writer changed.
            result = updater.rollback(ParamsApplyRecord({name: undoing}))
        except Exception as error:
            left.append(f"{name}: {error_diagnostic(error)}")
            continue
        if result.restored or result.removed_files:
            changed[name] = frozenset(undo.fields)
        left += result.conflicts
    return changed, _joined(left)


def _clearing(undo: ParamsFileUndo, earlier: Sequence[ParamsFileUndo]) -> ParamsFileUndo:
    """``undo``, but removing its fields instead of restoring them, except one that held what an
    ``earlier`` export wrote."""
    removed = {
        key: ParamsFieldUndo(had_value=False, previous=None, written=change.written)
        for key, change in undo.fields.items()
        if not any(
            change.had_value
            and key in first.fields
            and first.fields[key].written == change.previous
            for first in earlier
        )
    }
    data = {key: value for key, value in undo.previous_data.items() if key not in removed}
    return replace(undo, previous_data=data, fields={**undo.fields, **removed})


def _joined(messages: Sequence[str]) -> str | None:
    return safe_text("; ".join(messages)) if messages else None


def restore_stored(
    updater: ParamsUpdater | None,
    files: frozenset[str],
    qid: str,
    names: Sequence[str],
    read: ReadStored,
) -> str | None:
    """Make ``files`` hold what the database stores for ``names`` of ``qid`` again.

    Undoing another target's export takes a field both share, such as a MUX setting, back to
    before either was exported. Parameters the files still hold are not written. Returns which
    values could not be confirmed and why, if any. Never raises an ``Exception``.
    """
    everything = f"{', '.join(names)} of {qid}"
    if not isinstance(updater, VerifiedParamsUpdater):
        return f"{everything}: the backend has no exporter that can verify a write"
    try:
        affected = {
            name: item
            for name, item in read(names).items()
            if files & _file_names(updater.target_files({name: item}))
        }
    except Exception as error:
        return f"{everything}: {error_diagnostic(error)}"
    if not affected:
        return None
    result, _ = export_current(updater, qid, affected, read=read)
    if result.error is None:
        return None
    unsettled = [item.parameter_name for item in result.outcomes if item.status not in SETTLED]
    return f"{', '.join(unsettled or affected)} of {qid}: {result.error}"


def still_held(updater: ParamsUpdater | None, qid: str, parameters: Mapping[str, Any]) -> list[str]:
    """Which of ``parameters`` of ``qid`` the files hold at their given value. An export that
    found its value there already has no undo, so nothing could remove it."""
    held: list[str] = []
    if isinstance(updater, VerifiedParamsUpdater):
        for name, item in parameters.items():
            try:
                if updater.verify(qid, {name: item}):
                    held.append(name)
            except Exception as error:
                logger.debug("%s of %s is not in its files: %s", name, qid, error_diagnostic(error))
    return held


def may_have_written(
    updater: ParamsUpdater | None, record: ParamsApplyRecord, name: str, item: Any
) -> bool:
    """Whether the export of ``record`` may be what made the files hold ``item`` as ``name`` of
    another target, in a field both share. It was not when a field it did not write held the
    same value already: that one may be the other target's own."""
    if not isinstance(updater, VerifiedParamsUpdater):
        return False
    try:
        files = _file_names(updater.target_files({name: item}))
    except Exception as error:
        logger.debug("No files of %s: %s", name, error_diagnostic(error))
        return False
    for undo in (record.files[file] for file in files & record.files.keys()):
        others = [value for key, value in undo.previous_data.items() if key not in undo.fields]
        if any(change.written not in others for change in undo.fields.values()):
            return True
    return False


def _has_value(parameter: object) -> bool:
    value = parameter_version(parameter)["value"]
    return value is not None and not (isinstance(value, float) and not math.isfinite(value))


def _file_names(files: Iterable[object]) -> frozenset[str]:
    """The file identifiers an exporter returned, as text."""
    return frozenset(str(item) for item in files)


def _reported(files: Iterable[str]) -> frozenset[str]:
    """File identifiers safe to store: an exporter may name files by a signed URL."""
    return frozenset(safe_text(name) for name in files)


def _export_unverified(
    updater: ParamsUpdater,
    qid: str,
    parameters: dict[str, Any],
    missing: _Outcomes,
    *,
    before_write: BeforeWrite | None,
) -> NativeExportResult:
    """Export through an ``update`` whose effect cannot be read back."""
    refusal = before_write() if before_write is not None else None
    if refusal is not None:
        return failed_export(refusal)
    try:
        changed = _reported(_file_names(updater.update(qid, parameters)))
    except Exception as error:
        diagnostic = error_diagnostic(error)
        return NativeExportResult(
            status=NativeExportStatus.FAILED,
            outcomes=missing + outcomes_of(parameters, NativeExportStatus.UNKNOWN, diagnostic),
            error=diagnostic,
            wrote=True,
        )
    outcomes = missing + outcomes_of(parameters, NativeExportStatus.COMPLETED)
    return NativeExportResult(
        status=settled_status(outcomes), outcomes=outcomes, changed_files=changed, wrote=True
    )


def _export_verified(
    updater: VerifiedParamsUpdater,
    qid: str,
    parameters: dict[str, Any],
    missing: _Outcomes,
    *,
    before_write: BeforeWrite | None,
    verify_first: bool,
) -> NativeExportResult:
    """Export the mapped parameters and read them back."""
    try:
        targets = {
            name: _file_names(updater.target_files({name: parameter}))
            for name, parameter in parameters.items()
        }
    except Exception as error:
        return failed_export(error)

    unmapped = frozenset(name for name, files in targets.items() if not files)
    left_out = missing + outcomes_of(sorted(unmapped), NativeExportStatus.NOT_APPLICABLE)
    mapped = {name: parameter for name, parameter in parameters.items() if targets[name]}
    if not mapped:
        return NativeExportResult(
            status=NativeExportStatus.NOT_APPLICABLE, outcomes=left_out, unmapped=unmapped
        )

    expected = frozenset[str]().union(*(targets[name] for name in mapped))
    changed: frozenset[str] = frozenset()
    verified: frozenset[str] = frozenset()
    error_text: str | None = None
    raised = False
    record = ParamsApplyRecord()
    # Leaving out what the backend already holds keeps the window for a race small.
    unheld = {
        name: parameter
        for name, parameter in mapped.items()
        if not (verify_first and _holds(updater, qid, {name: parameter}, targets[name]))
    }
    if unheld:
        refusal = before_write() if before_write is not None else None
        if refusal is not None:
            return failed_export(refusal)
        try:
            changed = _file_names(updater.apply(qid, unheld, record))
            verified = _file_names(updater.verify(qid, mapped))
        except Exception as error:
            raised = True
            error_text = error_diagnostic(error)
        else:
            if verified != expected:
                error_text = safe_text(
                    "Verification did not cover the target files: "
                    f"target={sorted(_reported(expected))}, verified={sorted(_reported(verified))}"
                )

    if error_text is None:
        held = set(mapped)
    else:
        # Part of the write may have landed, so ask about each parameter on its own.
        held = {
            name
            for name, parameter in mapped.items()
            if _holds(updater, qid, {name: parameter}, targets[name])
        }
    outcomes = left_out + tuple(
        NativeExportParameterOutcome(
            parameter_name=name,
            status=NativeExportStatus.COMPLETED if name in held else NativeExportStatus.FAILED,
            target_files=sorted(_reported(targets[name])),
            changed_files=sorted(_reported(targets[name] & changed)),
            verified=name in held,
            error=None if name in held else error_text,
        )
        for name in mapped
    )
    if error_text is None:
        status = settled_status(outcomes)
    elif not raised and (held or verified or changed):
        status = NativeExportStatus.PARTIAL
    else:
        status = NativeExportStatus.FAILED
    return NativeExportResult(
        status=status,
        outcomes=outcomes,
        changed_files=_reported(changed),
        unmapped=unmapped,
        error=error_text,
        wrote=bool(unheld),
        apply_record=record if record.files else None,
    )


def _holds(
    updater: VerifiedParamsUpdater,
    qid: str,
    parameters: dict[str, Any],
    expected: frozenset[str],
) -> bool:
    """Whether every expected file already holds ``parameters``; a failed read says no."""
    try:
        return _file_names(updater.verify(qid, parameters)) == expected
    except Exception as error:
        logger.debug("Native parameters of qid=%s not verified: %s", qid, error_diagnostic(error))
        return False

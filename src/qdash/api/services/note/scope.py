"""Resolution of the operational scope (cooldown, time range, global) a note belongs to."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from qdash.common.utils.datetime import ensure_timezone, format_iso, now
from qdash.datamodel.note import NoteModel
from qdash.dbmodel.chip import ChipDocument
from qdash.dbmodel.cooldown import CooldownDocument

if TYPE_CHECKING:
    from qdash.dbmodel.chip_note import ChipNoteDocument
    from qdash.dbmodel.metric_note import MetricNoteDocument
    from qdash.dbmodel.target_note import TargetNoteDocument


@dataclass(frozen=True)
class MetricNoteScope:
    """Resolved operational scope for a dashboard metric note."""

    scope_type: str
    scope_key: str
    cooldown_id: str | None
    started_at: datetime | None
    ended_at: datetime | None
    source: str


GLOBAL_SCOPE = MetricNoteScope(
    scope_type="global",
    scope_key="global",
    cooldown_id=None,
    started_at=None,
    ended_at=None,
    source="legacy_global",
)

_RECENCY_FLOOR = datetime.min.replace(tzinfo=UTC)


def make_note(content: str, username: str) -> NoteModel:
    return NoteModel(content=content, updated_by=username, updated_at=now())


def is_note_set(note: NoteModel) -> bool:
    return bool(note.content) or note.updated_at is not None


def note_recency(note: NoteModel) -> datetime:
    """Rank notes by last-edit time, treating an unset timestamp as oldest."""
    return ensure_timezone(note.updated_at) or _RECENCY_FLOOR


def prefer_scoped_note(
    candidate: MetricNoteDocument | TargetNoteDocument,
    current: MetricNoteDocument | TargetNoteDocument,
    *,
    exact_scope_key: str,
) -> bool:
    """Return True when ``candidate`` should win over ``current``.

    A note whose scope key matches the requested scope exactly always wins;
    otherwise the most recently edited note is kept. This keeps the summary
    deterministic when several overlapping time-range notes exist for the
    same (target, metric).
    """
    candidate_exact = candidate.scope_key == exact_scope_key
    current_exact = current.scope_key == exact_scope_key
    if candidate_exact != current_exact:
        return candidate_exact
    return note_recency(candidate.note) > note_recency(current.note)


def scope_key(
    *,
    scope_type: str,
    cooldown_id: str | None,
    started_at: datetime | None,
    ended_at: datetime | None,
) -> str:
    if scope_type == "cooldown" and cooldown_id is not None and cooldown_id != "":
        return f"cooldown:{cooldown_id}"
    if scope_type == "time_range":
        return f"time_range:{format_iso(started_at) or ''}:{format_iso(ended_at) or ''}"
    return "global"


def scope_extra(scope: MetricNoteScope) -> dict[str, str]:
    """Event-log fields that record the scope a note was written in."""
    return {
        "scope_key": scope.scope_key,
        "scope_type": scope.scope_type,
        "cooldown_id": scope.cooldown_id or "",
    }


def scope_fields(scope: MetricNoteScope) -> dict[str, Any]:
    """Document fields that store a resolved scope."""
    return {
        "scope_type": scope.scope_type,
        "scope_key": scope.scope_key,
        "cooldown_id": scope.cooldown_id,
        "scope_started_at": scope.started_at,
        "scope_ended_at": scope.ended_at,
        "scope_source": scope.source,
    }


def apply_scope(
    doc: ChipNoteDocument | TargetNoteDocument | MetricNoteDocument, scope: MetricNoteScope
) -> None:
    for field, value in scope_fields(scope).items():
        setattr(doc, field, value)


def _current_cooldown(*, project_id: str, chip_id: str) -> CooldownDocument | None:
    chip = ChipDocument.find_one(
        ChipDocument.project_id == project_id,
        ChipDocument.chip_id == chip_id,
    ).run()
    if chip is None:
        return None
    cooldown_id = chip.current_cooldown_id
    if not isinstance(cooldown_id, str) or not cooldown_id:
        return None
    query = CooldownDocument.find_one(
        {"project_id": project_id, "cooldown_id": cooldown_id, "chip_ids": chip_id}
    )
    return cast("CooldownDocument | None", query.run())


def _cooldown_scope(cooldown: CooldownDocument, source: str) -> MetricNoteScope:
    return MetricNoteScope(
        scope_type="cooldown",
        scope_key=f"cooldown:{cooldown.cooldown_id}",
        cooldown_id=cooldown.cooldown_id,
        started_at=ensure_timezone(cooldown.started_at),
        ended_at=ensure_timezone(cooldown.ended_at),
        source=source,
    )


def _find_cooldown_for_range(
    *,
    project_id: str,
    chip_id: str,
    start_at: datetime,
    end_at: datetime | None,
) -> CooldownDocument | None:
    start_at = ensure_timezone(start_at) or start_at
    end_at = ensure_timezone(end_at)
    cooldowns = list(
        CooldownDocument.find(
            {
                "project_id": project_id,
                "chip_ids": chip_id,
            }
        ).run()
    )
    matches: list[CooldownDocument] = []
    for cooldown in cooldowns:
        cooldown_start = ensure_timezone(cooldown.started_at)
        cooldown_end = ensure_timezone(cooldown.ended_at)
        if cooldown_start is None or cooldown_start > start_at:
            continue
        if end_at is None:
            matches.append(cooldown)
            continue
        if cooldown_end is None or cooldown_end >= end_at:
            matches.append(cooldown)
    if len(matches) == 1:
        return matches[0]
    return None


def resolve_metric_note_scope(
    *,
    project_id: str,
    chip_id: str,
    cooldown_id: str | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
) -> MetricNoteScope:
    if cooldown_id is not None and cooldown_id != "":
        cooldown = CooldownDocument.find_one(
            {
                "project_id": project_id,
                "cooldown_id": cooldown_id,
                "chip_ids": chip_id,
            }
        ).run()
        if cooldown is not None:
            return _cooldown_scope(cooldown, "explicit_cooldown")
        return MetricNoteScope(
            scope_type="cooldown",
            scope_key=f"cooldown:{cooldown_id}",
            cooldown_id=cooldown_id,
            started_at=ensure_timezone(start_at),
            ended_at=ensure_timezone(end_at),
            source="explicit_cooldown",
        )

    normalized_start = ensure_timezone(start_at)
    normalized_end = ensure_timezone(end_at)
    if normalized_start is not None:
        cooldown = _find_cooldown_for_range(
            project_id=project_id,
            chip_id=chip_id,
            start_at=normalized_start,
            end_at=normalized_end,
        )
        if cooldown is not None:
            return _cooldown_scope(cooldown, "inferred_from_range")
        return MetricNoteScope(
            scope_type="time_range",
            scope_key=scope_key(
                scope_type="time_range",
                cooldown_id=None,
                started_at=normalized_start,
                ended_at=normalized_end,
            ),
            cooldown_id=None,
            started_at=normalized_start,
            ended_at=normalized_end,
            source="manual_time_range",
        )

    current = _current_cooldown(project_id=project_id, chip_id=chip_id)
    if current is not None:
        return _cooldown_scope(current, "current_cooldown")
    return GLOBAL_SCOPE


def resolve_target_note_scope(
    *,
    project_id: str,
    chip_id: str,
    cooldown_id: str | None,
    start_at: datetime | None,
    end_at: datetime | None,
) -> MetricNoteScope:
    """Scope of a summary note: the legacy global note when no scope is requested."""
    if cooldown_id is None and start_at is None and end_at is None:
        return GLOBAL_SCOPE
    return resolve_metric_note_scope(
        project_id=project_id,
        chip_id=chip_id,
        cooldown_id=cooldown_id,
        start_at=start_at,
        end_at=end_at,
    )

"""What a reanalysis reads, a stored result's raw figure or raw data, and how it returns one."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from fastapi import HTTPException

from qdash.api.lib.errors import AppError, OperationFailedError
from qdash.api.services.reanalysis.inline_figure import MARKED_FIGURE_ROLE, RAW_FIGURE_ROLE
from qdash.common.config.path_resolver import resolve_calib_data_path
from qdash.plugin_sdk.figures import FIGURE_ROLE_META_KEY
from qdash.repository.task_result_history import (
    MongoTaskResultHistoryRepository,
    TaskResultHistoryRecord,
)
from qdash.repository.types import SortDirection

if TYPE_CHECKING:
    from collections.abc import Mapping

    import plotly.graph_objs as go


@dataclass(frozen=True)
class ReanalysisSource:
    """What a reanalysis reads: a stored task result, or an inline figure (no ``task_id``)."""

    task_id: str | None
    task_name: str
    # Stored as ``{name: {"value": ..., "value_type": ...}}``; empty for an inline figure.
    run_parameters: Mapping[str, Any]
    # None when the analyzer reads the stored raw-data files instead of a figure.
    raw_figure: go.Figure | None
    # The backend the stored result was measured on; None for an inline figure or a result
    # recorded before backends were stored, which any installed backend may re-analyze.
    backend: str | None = None
    # Stored as ``{name: {"value": ..., "unit": ...}}``; empty for an inline figure.
    input_parameters: Mapping[str, Any] = field(default_factory=dict)
    output_parameters: Mapping[str, Any] = field(default_factory=dict)
    # Local paths of the stored raw-data files that exist on disk.
    raw_data_paths: tuple[str, ...] = ()


def load_source_doc(
    *,
    project_id: str,
    chip_id: str,
    qid: str,
    task_name: str,
    source_task_id: str | None,
) -> TaskResultHistoryRecord:
    """The named task result of the qubit, or its latest ``task_name`` result."""
    if source_task_id is not None and source_task_id != "":
        doc = MongoTaskResultHistoryRepository().find_by_task_id(
            project_id=project_id, task_id=source_task_id
        )
        if doc is None:
            raise HTTPException(
                status_code=404,
                detail=f"Task result {source_task_id!r} not found in project {project_id!r}.",
            )
        if doc.chip_id != chip_id or doc.qid != qid or doc.name != task_name:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Task result {source_task_id!r} does not match "
                    f"(chip_id={chip_id}, qid={qid}, name={task_name})."
                ),
            )
        return doc

    latest = MongoTaskResultHistoryRepository().find(
        {"project_id": project_id, "chip_id": chip_id, "name": task_name, "qid": qid},
        sort=[("end_at", SortDirection.DESCENDING)],
        limit=1,
    )
    if not latest:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No {task_name} result found for chip_id={chip_id}, qid={qid} "
                f"in project {project_id}."
            ),
        )
    return latest[0]


def load_raw_figure(doc: TaskResultHistoryRecord) -> go.Figure:
    """Load the raw (unmarked) Plotly figure of a spectroscopy task result.

    Spectroscopy tasks store the marked figure first and the raw figure second,
    so the raw figure is found by its ``raw`` filename suffix, then by its
    ``layout.meta`` figure role. A marked figure is never re-analyzed, even under a
    ``raw`` filename: when the raw figure cannot be identified or read, an HTTP
    error is raised.

    Records without role metadata predate the marked-first order and store the
    raw figure first, so their first figure is used when every figure is readable.
    """
    paths = [path for path in doc.json_figure_path or [] if path]
    if not paths:
        raise HTTPException(
            status_code=409,
            detail=f"Task result {doc.task_id!r} has no stored figure JSON; cannot re-analyze.",
        )

    for path in paths:
        if has_raw_filename(path):
            fig = read_figure(doc, path)
            # The figure's own role wins over its filename.
            if figure_role(fig) != MARKED_FIGURE_ROLE:
                return fig

    loaded = [try_read_figure(doc, path) for path in paths]
    figures = [item for item in loaded if not isinstance(item, HTTPException | AppError)]
    unreadable = [item for item in loaded if isinstance(item, HTTPException | AppError)]

    for fig in figures:
        if figure_role(fig) == RAW_FIGURE_ROLE:
            return fig

    # The raw figure may be the one that could not be read; never fall back
    # to another figure, which may be the marked one.
    if unreadable:
        raise unreadable[0]

    if any(figure_role(fig) is not None for fig in figures):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Task result {doc.task_id!r} has no raw figure (only marked or other "
                "labeled figures); cannot re-analyze."
            ),
        )
    return figures[0]


def existing_raw_data_paths(doc: TaskResultHistoryRecord) -> tuple[str, ...]:
    """Local paths of the task result's stored raw-data files that exist on disk."""
    resolved = (resolve_calib_data_path(path) for path in doc.raw_data_path if path)
    return tuple(str(path) for path in resolved if path.is_file())


def require_raw_data_paths(doc: TaskResultHistoryRecord) -> tuple[str, ...]:
    """Every stored raw-data file a raw-data analyzer reads; HTTP 409 or 410 otherwise.

    All recorded files must exist: a missing one may hold the requested qubit's data, and
    analyzing the files that remain could silently pick another qubit's. The details name
    no server path, since stored paths reveal the deployment layout.
    """
    recorded = [path for path in doc.raw_data_path if path]
    if not recorded:
        raise HTTPException(
            status_code=409,
            detail=f"Task result {doc.task_id!r} has no stored raw data; cannot re-analyze.",
        )
    resolved = [resolve_calib_data_path(path) for path in recorded]
    missing = sum(1 for path in resolved if not path.is_file())
    if missing:
        raise HTTPException(
            status_code=410,
            detail=(
                f"{missing} of the {len(resolved)} raw-data files of task {doc.task_id!r} "
                "are missing on disk."
            ),
        )
    return tuple(str(path) for path in resolved)


def has_raw_filename(path: str) -> bool:
    """Whether a figure filename carries the ``raw`` role suffix (``Task_qid_raw_1``)."""
    return RAW_FIGURE_ROLE in Path(path).stem.lower().split("_")


def figure_role(fig: go.Figure) -> str | None:
    """The figure's ``layout.meta`` role, lower case, or None."""
    meta = getattr(fig.layout, "meta", None)
    if isinstance(meta, dict):
        role: object = meta.get(FIGURE_ROLE_META_KEY)
        if isinstance(role, str):
            return role.strip().lower()
    return None


def try_read_figure(
    doc: TaskResultHistoryRecord, path: str
) -> go.Figure | HTTPException | AppError:
    """Read a figure, returning the HTTP or application error instead of raising it."""
    try:
        return read_figure(doc, path)
    except (HTTPException, AppError) as exc:
        return exc


def read_figure(doc: TaskResultHistoryRecord, path: str) -> go.Figure:
    """Read a stored figure JSON; HTTP 410 when the file is gone, 500 when it is unreadable.

    The parse error can quote file content, so the response carries only the code
    ``figure_parse_failed`` and an error ID; the cause stays in the server log under that ID.
    """
    import plotly.io as pio

    figure_path = resolve_calib_data_path(path)
    if not figure_path.exists():
        raise HTTPException(
            status_code=410,
            detail=f"Figure file {figure_path} for task {doc.task_id!r} is missing on disk.",
        )
    try:
        return cast("go.Figure", pio.from_json(figure_path.read_text(encoding="utf-8")))
    except Exception as exc:
        raise OperationFailedError(
            code="figure_parse_failed",
            message="Failed to parse figure JSON",
        ) from exc


def render_png(fig: go.Figure) -> bytes:
    """Render a figure to PNG bytes with Plotly's static image export (Kaleido)."""
    png = fig.to_image(format="png")
    if not isinstance(png, bytes) or not png:
        raise RuntimeError("Plotly returned no PNG data")
    return png


def figure_to_dict(fig: go.Figure) -> dict[str, Any]:
    """The figure as its JSON object."""
    result: dict[str, Any] = json.loads(fig.to_json())
    return result

"""Content-addressed storage of the figure bytes an evaluation was shown."""

from __future__ import annotations

import base64
import hashlib
import logging
from contextlib import suppress
from typing import TYPE_CHECKING

from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.evaluation_asset import EvaluationAssetDocument

if TYPE_CHECKING:
    from qdash.api.services.evaluation.models import EvaluationRecord

logger = logging.getLogger(__name__)

MAX_SNAPSHOT_BYTES = 10 * 1024 * 1024


def store_assets(project_id: str, record: EvaluationRecord) -> None:
    """Persist exact figure bytes once, addressed by the recorded SHA-256."""
    figures = list(record.get("figures") or [])
    for example in record.get("examples") or []:
        if isinstance(example, dict):
            figures.extend(example.get("figures") or [])
    for figure in figures:
        if not isinstance(figure, dict) or not isinstance(figure.get("data"), str):
            continue
        try:
            raw = base64.b64decode(figure["data"], validate=True)
        except (ValueError, TypeError):
            continue
        sha256 = str(figure.get("sha256") or "")
        if not raw or len(raw) > MAX_SNAPSHOT_BYTES:
            continue
        if hashlib.sha256(raw).hexdigest() != sha256:
            logger.warning("discarding evaluation figure with a mismatched SHA-256")
            continue
        existing = EvaluationAssetDocument.find_one(
            EvaluationAssetDocument.project_id == project_id,
            EvaluationAssetDocument.sha256 == sha256,
        ).run()
        if existing is None:
            # Another worker may persist the same content-addressed image first.
            with suppress(DuplicateKeyError):
                EvaluationAssetDocument(
                    project_id=project_id,
                    sha256=sha256,
                    mime_type=str(figure.get("mime_type") or "application/octet-stream"),
                    bytes=len(raw),
                    base64_data=figure["data"],
                ).insert()


def load_asset(project_id: str, sha256: str) -> EvaluationAssetDocument | None:
    """The stored figure of the project with this SHA-256, if any."""
    asset = EvaluationAssetDocument.find_one(
        EvaluationAssetDocument.project_id == project_id,
        EvaluationAssetDocument.sha256 == sha256,
    ).run()
    return asset if isinstance(asset, EvaluationAssetDocument) else None

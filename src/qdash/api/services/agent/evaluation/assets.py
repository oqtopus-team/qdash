"""Content-addressed storage of the figure bytes an evaluation was shown."""

from __future__ import annotations

import base64
import hashlib
import logging
from typing import TYPE_CHECKING

from qdash.repository.evaluation import EvaluationAssetRecord, MongoEvaluationRepository

if TYPE_CHECKING:
    from qdash.api.services.agent.evaluation.models import EvaluationRecord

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
        MongoEvaluationRepository().insert_asset_once(
            EvaluationAssetRecord(
                project_id=project_id,
                sha256=sha256,
                mime_type=str(figure.get("mime_type") or "application/octet-stream"),
                bytes=len(raw),
                base64_data=figure["data"],
            )
        )


def load_asset(project_id: str, sha256: str) -> EvaluationAssetRecord | None:
    """The stored figure of the project with this SHA-256, if any."""
    return MongoEvaluationRepository().find_asset(project_id, sha256)

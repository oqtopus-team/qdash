"""A digest of the state a preview showed, so an import can refuse a stale review."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from qdash.api.services.project_import.plan import chip_metadata

if TYPE_CHECKING:
    from qdash.api.schemas.project_import import ProjectImportRequest
    from qdash.api.services.project_import.plan import ImportPlan, ImportSnapshot
    from qdash.api.services.project_import.provenance import SourceEntities


def preview_token(
    *,
    destination_project_id: str,
    request: ProjectImportRequest,
    snapshot: ImportSnapshot,
    plan: ImportPlan,
    source_entities: SourceEntities,
) -> str:
    """SHA-256 over the selection and every value the plan was built from.

    Covers the source's identity (for an archive, its digest and deployment), the request, the
    selected target set, both chips' metadata, the full source and
    destination parameter of each planned item, its lineage, and the source version it
    links to. Any change between a preview and an import yields a different token, while
    changes to unselected targets do not.
    """
    lineage = {
        "|".join(key): {
            "source_project_id": ref.source_project_id,
            "source_chip_id": ref.source_chip_id,
            "fingerprint": ref.fingerprint,
            "import_id": ref.import_id,
            "source_kind": ref.source_kind,
            "source_namespace": ref.source_namespace,
        }
        for item in plan.items
        if (key := item.parameter_key) is not None and (ref := snapshot.lineage.get(key))
    }
    state = {
        "destination_project_id": destination_project_id,
        "source": {
            "source_kind": snapshot.source.source_kind,
            "source_namespace": snapshot.source.source_namespace,
            "archive_digest": snapshot.source.archive_digest,
        },
        "request": request.model_dump(mode="json"),
        "source_chip": chip_metadata(snapshot.source_chip),
        "destination_chip": (
            chip_metadata(snapshot.destination_chip)
            if snapshot.destination_chip is not None
            else None
        ),
        "items": [
            {
                "preview": item.preview.model_dump(mode="json"),
                "source": item.source_parameter,
                "destination": item.destination_parameter,
            }
            for item in plan.items
        ],
        "lineage": lineage,
        "source_entities": {"|".join(key): value for key, value in source_entities.items()},
    }
    encoded = json.dumps(state, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()

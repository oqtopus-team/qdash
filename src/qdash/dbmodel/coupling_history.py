from datetime import datetime
from typing import Annotated, Any, ClassVar, cast

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from qdash.common.utils.datetime import local_now
from qdash.datamodel.coupling import CouplingModel
from qdash.datamodel.system_info import SystemInfoModel
from qdash.dbmodel.daily_history import DAILY_KEY, SnapshotSource, upsert_newer_daily_snapshot
from qdash.dbmodel.lookups import current_cooldown_id, user_id_for_username
from qdash.dbmodel.odm import Document


class CouplingHistoryDocument(Document):
    """Data model for coupling history.

    Attributes
    ----------
        project_id (str): The owning project identifier.
        qid (str): The coupling ID. e.g. "0-1".
        chip_id (str): The chip ID. e.g. "chip1".
        data (dict): The data of the coupling.
        status (str): The status of the coupling.
        system_info (SystemInfo): The system information.
        recorded_date (str): The date when this history record was created (YYYYMMDD).

    """

    project_id: Annotated[str, Field(description="Owning project identifier")]
    user_id: Annotated[str | None, Field(default=None, description="Creator user ID")]
    username: Annotated[str, Field(description="Creator username snapshot")]
    qid: Annotated[str, Field(description="The coupling ID")]
    status: Annotated[str, Field(description="The status of the coupling")]
    chip_id: Annotated[str, Field(description="The chip ID")]
    data: Annotated[dict[str, Any], Field(description="The data of the coupling")]
    cooldown_id: Annotated[
        str,
        Field(
            default="",
            description=(
                "Cool-down cycle this snapshot belongs to (denormalized from chip.current_cooldown_id)."
            ),
        ),
    ]
    source_revision: Annotated[
        int | None,
        Field(
            default=None,
            description=(
                "The target's data_revision this snapshot was taken at; None for legacy records"
            ),
        ),
    ]
    source_document_id: Annotated[
        str | None,
        Field(
            default=None,
            description="ID of the target document this snapshot was taken from",
        ),
    ]
    source_created_at: Annotated[
        datetime | None,
        Field(
            default=None,
            description="Creation time of the target document this snapshot was taken from",
        ),
    ]
    system_info: Annotated[SystemInfoModel, Field(description="The system information")]
    recorded_date: Annotated[
        str,
        Field(
            default_factory=lambda: local_now().strftime("%Y%m%d"),
            description="The date when this history record was created",
        ),
    ]

    model_config = ConfigDict(
        from_attributes=True,
    )

    class Settings:
        """Settings for the document."""

        name = "coupling_history"
        indexes: ClassVar = [
            IndexModel(
                [
                    ("project_id", ASCENDING),
                    ("chip_id", ASCENDING),
                    ("qid", ASCENDING),
                    ("recorded_date", ASCENDING),
                ],
                unique=True,
            ),
            IndexModel(
                [("project_id", ASCENDING), ("chip_id", ASCENDING), ("recorded_date", DESCENDING)]
            ),
            IndexModel(
                [("project_id", ASCENDING), ("user_id", ASCENDING), ("recorded_date", DESCENDING)]
            ),
        ]

    @classmethod
    def _snapshot(
        cls, coupling: CouplingModel, source: SnapshotSource | None
    ) -> "CouplingHistoryDocument":
        """Today's snapshot of ``coupling``, not yet stored."""
        username = coupling.username
        if username is None:
            msg = "CouplingDocument.username is required to create history"
            raise ValueError(msg)
        return cls(
            project_id=coupling.project_id,
            user_id=coupling.user_id or user_id_for_username(username),
            username=username,
            qid=coupling.qid,
            status=coupling.status,
            chip_id=coupling.chip_id,
            data=coupling.data,
            cooldown_id=current_cooldown_id(
                project_id=coupling.project_id, chip_id=coupling.chip_id
            ),
            system_info=SystemInfoModel(),
            recorded_date=local_now().strftime("%Y%m%d"),
            source_revision=source.revision if source is not None else None,
            source_document_id=source.document_id if source is not None else None,
            source_created_at=source.created_at if source is not None else None,
        )

    @classmethod
    def create_history(cls, coupling: CouplingModel) -> "CouplingHistoryDocument":
        """Record today's history for a CouplingDocument with one atomic upsert.

        The first call of the day creates the record with fresh ``system_info``; later
        calls refresh its data and keep that ``system_info``. Concurrent first writers
        of the same qid never race on the unique daily key.
        """
        return cls._snapshot(coupling, None).upsert_by(DAILY_KEY, insert_only=("system_info",))

    @classmethod
    def create_history_at_revision(
        cls, coupling: CouplingModel, *, source: SnapshotSource
    ) -> "CouplingHistoryDocument | None":
        """Record today's history as taken from ``source``, unless a newer one is stored.

        Like :meth:`create_history`, but a snapshot whose source does not supersede the
        stored one's is skipped and None is returned, so snapshots recorded out of order,
        or by a document deleted and recreated the same day, never regress.
        """
        stored = upsert_newer_daily_snapshot(cls._snapshot(coupling, source), source)
        if stored is None:
            return None
        return cast("CouplingHistoryDocument", cls.model_validate(stored))

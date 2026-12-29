"""The leases on one backend parameter resource."""

from datetime import datetime
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.dbmodel.odm import Document


class SharedBackendApplyLease(BaseModel):
    """One of the shared leases on a resource."""

    token: str
    holder_id: str
    holder: str
    expires_at: datetime


class BackendApplyLeaseDocument(Document):
    """Who may run a multi-step export or Git transaction on one backend resource.

    One record per resource is kept forever, so ``fence`` keeps growing: every acquisition
    increments it. ``token`` and the fields after it are the exclusive lease; there is none
    while ``token`` is None or ``expires_at`` has passed. ``shared`` lists the shared leases,
    expired ones included until the next exclusive lease drops them.
    See ``qdash.repository.backend_apply_lease``.
    """

    resource_key: str
    fence: int
    token: str | None = None
    holder_id: str = ""
    holder: str = ""
    acquired_at: datetime | None = None
    expires_at: datetime | None = None
    shared: list[SharedBackendApplyLease] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """MongoDB collection settings."""

        name = "backend_apply_leases"
        indexes: ClassVar = [IndexModel([("resource_key", ASCENDING)], unique=True)]

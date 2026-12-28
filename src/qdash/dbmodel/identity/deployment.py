"""Identity of this QDash deployment."""

from datetime import datetime
from typing import Annotated, ClassVar, Literal

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel

from qdash.common.utils.datetime import now
from qdash.dbmodel.odm import Document


class DeploymentDocument(Document):
    """The single record that names this deployment's database.

    ``namespace`` is random and generated once. It qualifies project IDs that leave the
    deployment, such as in an exported calibration archive, because two deployments may use
    the same project ID for unrelated projects.
    """

    key: Annotated[Literal["deployment"], Field(default="deployment", description="Singleton key")]
    namespace: Annotated[str, Field(description="Opaque identifier of this deployment")]
    created_at: Annotated[datetime, Field(default_factory=now, description="Creation time")]

    model_config = ConfigDict(from_attributes=True)

    class Settings:
        """Mongo metadata."""

        name = "deployment"
        indexes: ClassVar = [IndexModel([("key", ASCENDING)], unique=True)]

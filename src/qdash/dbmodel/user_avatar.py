"""Document model for a user's chosen glyph avatar."""

from typing import ClassVar

from pydantic import ConfigDict
from pymongo import ASCENDING, IndexModel

from qdash.datamodel.user_avatar import UserAvatarModel
from qdash.dbmodel.odm import Document


class UserAvatarDocument(UserAvatarModel, Document):
    """Chosen avatar of one user; see :class:`UserAvatarModel` for the fields."""

    # Bunnet assigns Document.model_config without a ClassVar annotation, so ty reads it as
    # an instance attribute once a BaseModel subclass precedes Document in the bases.
    model_config = ConfigDict(from_attributes=True)  # ty: ignore[incompatible-attribute-override]

    class Settings:
        """Mongo collection metadata."""

        name = "user_avatar"
        indexes: ClassVar = [
            IndexModel(
                [("user_id", ASCENDING)],
                unique=True,
                name="user_avatar_user_id_unique_idx",
            ),
        ]

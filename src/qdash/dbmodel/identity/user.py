from typing import Annotated, Any, ClassVar

from pydantic import ConfigDict, Field
from pymongo import ASCENDING, IndexModel
from typing_extensions import override

from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import (
    USERNAME_PATTERN_DESCRIPTION,
    SystemRole,
    Username,
    generate_user_id,
)
from qdash.dbmodel.odm import Document


class UserDocument(Document):
    """Data model for a user.

    Attributes
    ----------
        user_id (str): The immutable internal user identifier.
        username (str): The login username.
        hashed_password (str): The hashed password.
        access_token (str): The API access token for authentication.
        display_name (Optional[str]): The display name of the user.
        organization (Optional[str]): The user's organization or affiliation.
        avatar_key (Optional[str]): The selected avatar preset key.
        disabled (bool): Whether the user is disabled.
        system_role (SystemRole): The system-level role (admin/user).
        can_create_projects (bool): Whether the user may create projects they own.
        default_project_id (str): The user's default project ID.
        system_info (SystemInfo): The system information.

    """

    user_id: Annotated[str, Field(default_factory=generate_user_id, description="Internal user ID")]
    username: Annotated[Username, Field(description=USERNAME_PATTERN_DESCRIPTION)]
    hashed_password: Annotated[str, Field(description="The hashed password")]
    access_token: Annotated[str, Field(description="The API access token for authentication")]
    display_name: Annotated[
        str | None, Field(default=None, description="The display name of the user")
    ]
    organization: Annotated[
        str | None, Field(default=None, description="The user's organization or affiliation")
    ]
    avatar_key: Annotated[
        str | None, Field(default=None, description="The selected avatar preset key")
    ]
    cloudflare_access_identity: str | None = Field(default=None, repr=False)
    agent_instructions: str | None = Field(
        default=None,
        # Legacy stored field name from the Copilot era, so saved instructions stay readable.
        alias="copilot_instructions",
        description="The user's own instructions for Agent chat, appended to its system prompt",
    )
    default_project_id: Annotated[
        str | None,
        Field(default=None, description="Project ID automatically provisioned for the user"),
    ]
    must_change_password: Annotated[
        bool,
        Field(default=False, description="Whether the user must change password on next login"),
    ]
    disabled: Annotated[bool, Field(default=False, description="Whether the user is disabled")]
    system_role: Annotated[
        SystemRole, Field(default=SystemRole.USER, description="System-level role (admin/user)")
    ]
    can_create_projects: Annotated[
        bool,
        Field(
            default=False,
            description=(
                "Whether an administrator allowed this user to create projects they own; "
                "system administrators can always create projects"
            ),
        ),
    ]
    system_info: Annotated[SystemInfoModel, Field(description="The system information")]

    model_config = ConfigDict(
        from_attributes=True,
        populate_by_name=True,
    )

    @override
    def to_bson(self, *, include_id: bool) -> dict[str, Any]:
        """The stored form, with the Cloudflare identity only when inserting a linked user.

        Updates of a stored user (``include_id=False``) never carry the identity: a document
        loaded before the user unlinked would restore the revoked access when saved. Only
        ``MongoUserRepository.link_cloudflare_identity`` and ``unlink_cloudflare_identity``
        change it.
        """
        row = super().to_bson(include_id=include_id)
        if not include_id or self.cloudflare_access_identity is None:
            row.pop("cloudflare_access_identity", None)
        return row

    class Settings:
        """Settings for the document."""

        name = "user"
        indexes: ClassVar = [
            IndexModel(
                [("user_id", ASCENDING)],
                unique=True,
                partialFilterExpression={"user_id": {"$type": "string"}},
                name="user_id_unique_idx",
            ),
            IndexModel(
                [("cloudflare_access_identity", ASCENDING)],
                unique=True,
                partialFilterExpression={"cloudflare_access_identity": {"$type": "string"}},
                name="cloudflare_access_identity_unique",
            ),
            IndexModel([("username", ASCENDING)], unique=True),
            IndexModel([("access_token", ASCENDING)], unique=True),
        ]

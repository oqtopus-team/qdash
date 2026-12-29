"""Explicitly bind a verified web identity to the authenticated QDash account."""

from qdash.api.lib.cloudflare_access import access_config, verified_identity
from qdash.api.lib.errors import ConflictError, PermissionDeniedError
from qdash.api.schemas.auth import McpAccessStatus, User
from qdash.repository.user import MongoUserRepository


class McpAccessService:
    def __init__(self, users: MongoUserRepository) -> None:
        self.users = users

    def status(self, user: User, assertion: str) -> McpAccessStatus:
        config = access_config()
        if not config:
            return McpAccessStatus()
        record = self.users.find_one({"user_id": user.user_id})
        link = record.cloudflare_access_identity if record else None
        result = McpAccessStatus(host=config.host, linked=bool(link))
        if assertion:
            try:
                identity = verified_identity(assertion, web=True)
            except PermissionDeniedError:
                return result
            result.email = identity.email
            result.confirmation_id = identity.confirmation_id
            result.matches = identity.key == link
        return result

    def link(self, user: User, assertion: str, *, expected_confirmation_id: str) -> McpAccessStatus:
        self._require_linkable(user.user_id)
        identity = verified_identity(assertion, web=True)
        if identity.confirmation_id != expected_confirmation_id:
            raise ConflictError(
                "Your Cloudflare sign-in changed. Reload the page and confirm the account to link."
            )
        if not self.users.link_cloudflare_identity(user.user_id, identity.key):
            # The account may have changed since the check above.
            self._require_linkable(user.user_id)
            raise ConflictError("This account or Access identity already has a different link.")
        return self.status(user, assertion)

    def _require_linkable(self, user_id: str) -> None:
        """Check the stored account: the authenticated user may come from the auth cache."""
        record = self.users.find_one({"user_id": user_id})
        if record is None or record.disabled:
            raise PermissionDeniedError("User account is disabled")
        if record.must_change_password:
            raise PermissionDeniedError("Change your temporary password before linking MCP.")

    def unlink(self, user: User) -> None:
        self.users.unlink_cloudflare_identity(user.user_id)

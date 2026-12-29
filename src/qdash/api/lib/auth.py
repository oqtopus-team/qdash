import logging
from typing import TYPE_CHECKING, Annotated

import bcrypt
from fastapi import Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.security.utils import get_authorization_scheme_param
from starlette.requests import HTTPConnection
from typing_extensions import override

from qdash.api.lib.auth_cache import cached_user
from qdash.api.lib.cloudflare_access import MCP_PREFIX, verified_identity
from qdash.api.schemas.auth import User, UserInDB
from qdash.datamodel.user import SystemRole
from qdash.repository.user import MongoUserRepository

if TYPE_CHECKING:
    from qdash.repository.user import UserDocument

logger = logging.getLogger(__name__)

BCRYPT_ROUNDS = 10
BCRYPT_MAX_PASSWORD_BYTES = 72


def reject_delegated_credentials(request: HTTPConnection) -> None:
    """Refuse a request carrying a delegated MCP credential, in its header or any cookie.

    The API reads no cookie itself, but the reverse proxy turns one into the Prefect check's
    bearer token.
    """
    _, credentials = get_authorization_scheme_param(request.headers.get("Authorization"))
    if any(value.startswith(MCP_PREFIX) for value in (credentials, *request.cookies.values())):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Use the QDash web application to manage your account",
        )


class _QDashBearer(HTTPBearer):
    """Keep every account route but ``GET /auth/me`` outside the delegated MCP tool surface."""

    @override
    async def __call__(self, request: HTTPConnection) -> HTTPAuthorizationCredentials | None:
        path = request.scope["path"].removeprefix(request.scope.get("root_path", ""))
        reads_own_user = path == "/auth/me" and request.scope.get("method") == "GET"
        if path.startswith("/auth/") and not reads_own_user:
            reject_delegated_credentials(request)
        return await super().__call__(request)


# Bearer Token authentication scheme
# Routes that depend on this scheme carry it as their OpenAPI security requirement; public
# routes such as /auth/login declare none.
bearer_scheme = _QDashBearer(
    scheme_name="BearerAuth",
    description="Bearer token authentication. Use the access_token from login response.",
    auto_error=False,
)


def username_header(x_username: str | None = Header(None, alias="X-Username")) -> str | None:
    """Extract username from X-Username header.

    Parameters
    ----------
    x_username : str | None
        Username from X-Username header (optional)

    Returns
    -------
    str | None
        Username or None if not provided

    """
    return x_username


def _password_bytes(password: str) -> bytes:
    password_bytes = password.encode("utf-8")
    if len(password_bytes) > BCRYPT_MAX_PASSWORD_BYTES:
        msg = "Password cannot be longer than 72 bytes"
        logger.error(msg)
        raise ValueError(msg)
    return password_bytes


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plain password against a hashed password."""
    if not plain_password or not hashed_password:
        return False
    try:
        return bool(
            bcrypt.checkpw(_password_bytes(plain_password), hashed_password.encode("utf-8"))
        )
    except Exception as e:
        logger.debug("Password verification failed: %s", e)
        return False


def get_password_hash(password: str) -> str:
    """Generate a hashed password using bcrypt."""
    if not password:
        msg = "Password cannot be empty"
        logger.error(msg)
        raise ValueError(msg)
    salt = bcrypt.gensalt(rounds=BCRYPT_ROUNDS, prefix=b"2b")
    return bcrypt.hashpw(_password_bytes(password), salt).decode("utf-8")


def _user_in_db(user: "UserDocument | None") -> UserInDB | None:
    logger.debug("Database lookup result: %s", user is not None)
    return UserInDB.model_validate(user, from_attributes=True) if user is not None else None


def get_user(username: str) -> UserInDB | None:
    """Retrieve a user from the database by username."""
    logger.debug("Looking up user in database: %s", username)
    return _user_in_db(MongoUserRepository().find_by_username(username))


def get_user_by_token(access_token: str) -> User | None:
    """Retrieve a user from the database by access token, without its credentials.

    The row is read as a ``UserDocument``, whose defaults fill fields that legacy rows
    lack, and copied into ``User`` once.
    """
    logger.debug("Looking up user by access token")
    user = MongoUserRepository().find_one({"access_token": access_token})
    return User.model_validate(user, from_attributes=True) if user is not None else None


def _load_user_for_token(access_token: str) -> User | None:
    user = get_user_by_token(access_token)
    if user is None or type(user) is User:
        return user
    # A subclass such as UserInDB carries credentials that must not travel with the request;
    # model_validate would return such an instance unchanged.
    return User.model_validate(user.model_dump(include=set(User.model_fields)))


def authenticate_user(username: str, password: str) -> UserInDB | None:
    """Authenticate a user by username and password."""
    logger.debug("Authenticating user: %s", username)
    user = get_user(username)
    if not user:
        logger.error("User not found: %s", username)
        return None
    if not verify_password(password, user.hashed_password):
        logger.error("Invalid password for user: %s", username)
        return None
    logger.debug("Authentication successful for user: %s", username)
    return user


def _authenticated_user(
    credentials: HTTPAuthorizationCredentials | None, *, missing_detail: str
) -> User:
    """Resolve an enabled user from Bearer token credentials, or raise 401/403."""
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=missing_detail,
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = credentials.credentials
    if token.startswith(MCP_PREFIX):
        # Recheck expiry, account status and revocation on every delegated request.
        identity = verified_identity(token.removeprefix(MCP_PREFIX), web=False)
        record = MongoUserRepository().find_one({"cloudflare_access_identity": identity.key})
        if record is None or record.must_change_password:
            raise HTTPException(
                status_code=403, detail="Link your account in Settings > Agent Integration"
            )
        user = User.model_validate(record, from_attributes=True)
    else:
        user = cached_user(token, lambda: _load_user_for_token(token))

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid access token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if user.disabled is True:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is disabled",
        )

    return user


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> User:
    """Get user from Bearer token.

    Raises
    ------
    HTTPException
        If token is not provided or invalid, or the user is disabled

    """
    return _authenticated_user(credentials, missing_detail="Authorization header is required")


def get_current_active_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> User:
    """Get the currently active user from Bearer token.

    Raises
    ------
    HTTPException
        If token is not provided or invalid, or the user is disabled

    """
    return _authenticated_user(
        credentials, missing_detail="Authorization header with Bearer token is required"
    )


def get_admin_user(
    user: User = Depends(get_current_user),
) -> User:
    """Get the current user and verify they have admin privileges.

    Parameters
    ----------
    user : User
        Current authenticated user

    Returns
    -------
    User
        User information (admin only)

    Raises
    ------
    HTTPException
        If user is not an admin

    """
    if user.system_role != SystemRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required",
        )
    return user


CurrentUserDep = Annotated[User, Depends(get_current_active_user)]
AdminUserDep = Annotated[User, Depends(get_admin_user)]
# ``bearer_scheme`` yields None for a missing header, but every route that takes this alias is
# mounted behind ``get_current_active_user``, which has already refused such a request.
BearerCredentialsDep = Annotated[HTTPAuthorizationCredentials, Depends(bearer_scheme)]

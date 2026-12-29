"""Authentication router for QDash API."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Header, HTTPException, Request, Response, status

from qdash.api.dependencies import get_auth_service
from qdash.api.dependencies.aliases import ProjectServiceDep
from qdash.api.dependencies.auth import get_mcp_access_service
from qdash.api.lib.auth import (
    AdminUserDep,
    CurrentUserDep,
    authenticate_user,
    reject_delegated_credentials,
)
from qdash.api.lib.prefect_access import is_prefect_read_request
from qdash.api.schemas.auth import (
    DefaultProjectUpdate,
    McpAccessLinkRequest,
    McpAccessStatus,
    PasswordChange,
    PasswordReset,
    PasswordResetResponse,
    TokenResponse,
    User,
    UserCreate,
    UserProfileUpdate,
    UserWithToken,
)
from qdash.api.schemas.success import SuccessResponse
from qdash.api.services.auth_service import AuthService
from qdash.api.services.mcp_access import McpAccessService
from qdash.datamodel.user import SystemRole

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/auth",
    responses={404: {"description": "Not found"}},
)


@router.post("/login", summary="Login user", operation_id="login")
def login(
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
) -> TokenResponse:
    """Authenticate user and return access token.

    Parameters
    ----------
    username : str
        User's username provided via form data
    password : str
        User's password provided via form data

    Returns
    -------
    TokenResponse
        Response containing access_token, token_type, and username

    Raises
    ------
    HTTPException
        401 if authentication fails due to incorrect username or password

    """
    logger.debug("Login attempt for user: %s", username)
    user = authenticate_user(username, password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    logger.debug("Login successful for user: %s", user.username)
    return TokenResponse(
        access_token=user.access_token,
        token_type="bearer",
        user_id=user.user_id,
        username=user.username,
        default_project_id=user.default_project_id,
        must_change_password=user.must_change_password,
    )


@router.post(
    "/register",
    summary="Register a new user (admin only)",
    operation_id="registerUser",
)
def register_user(
    user_data: UserCreate,
    current_user: CurrentUserDep,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> UserWithToken:
    """Register a new user account (admin only).

    Parameters
    ----------
    user_data : UserCreate
        User registration data including username, password, and optional display_name
    current_user : User
        Current authenticated admin user
    auth_service : AuthService
        The auth service instance

    Returns
    -------
    UserWithToken
        Newly created user information including access_token

    Raises
    ------
    HTTPException
        403 if the current user is not an admin
        400 if the username is already registered

    """
    if current_user.system_role != SystemRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only administrators can create new users",
        )

    user, _access_token, initial_password = auth_service.register_user(
        user_data, current_user.username
    )
    if user_data.create_default_project:
        auth_service.onboard_user(user)

    return UserWithToken(
        user_id=user.user_id,
        username=user.username,
        display_name=user.display_name,
        organization=user.organization,
        avatar_key=user.avatar_key,
        disabled=user.disabled,
        default_project_id=user.default_project_id,
        must_change_password=user.must_change_password,
        access_token=user.access_token,
        initial_password=initial_password,
    )


@router.get("/me", summary="Get current user", operation_id="getCurrentUser")
def get_current_user(current_user: CurrentUserDep) -> User:
    """Get current authenticated user information.

    Parameters
    ----------
    current_user : User
        Current authenticated user injected via dependency

    Returns
    -------
    User
        Current user's profile information

    """
    logger.debug("Reading user info for: %s", current_user.username)
    return current_user


@router.get(
    "/prefect-access",
    include_in_schema=False,
    status_code=status.HTTP_204_NO_CONTENT,
    # The bearer scheme refuses these already; Prefect must not depend on that path rule alone.
    dependencies=[Depends(reject_delegated_credentials)],
)
def check_prefect_access(
    current_user: CurrentUserDep,
    x_forwarded_method: Annotated[str | None, Header()] = None,
    x_forwarded_uri: Annotated[str | None, Header()] = None,
    x_forwarded_upgrade: Annotated[str | None, Header()] = None,
) -> Response:
    """Authorize a Prefect request forwarded by the reverse proxy.

    Signed-in users may perform read-only Prefect operations; every other operation
    requires a system administrator. Missing forwarded headers are denied for everyone.

    Parameters
    ----------
    current_user : User
        Current active user injected via dependency
    x_forwarded_method : str | None
        HTTP method of the original request
    x_forwarded_uri : str | None
        Raw URI of the original request
    x_forwarded_upgrade : str | None
        Upgrade header of the original request, if any

    Returns
    -------
    Response
        Empty 204 response when access is allowed

    Raises
    ------
    HTTPException
        403 if the headers are missing or the operation requires a system administrator

    """
    if (
        x_forwarded_method is None
        or x_forwarded_method == ""
        or x_forwarded_uri is None
        or x_forwarded_uri == ""
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Prefect request context is missing",
        )
    if current_user.system_role != SystemRole.ADMIN and not is_prefect_read_request(
        x_forwarded_method, x_forwarded_uri, x_forwarded_upgrade or ""
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Prefect operations that change state require a system administrator",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch(
    "/me",
    summary="Update current user profile",
    operation_id="updateCurrentUserProfile",
)
def update_current_user_profile(
    profile_data: UserProfileUpdate,
    current_user: CurrentUserDep,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> User:
    """Update the current user's editable profile fields."""
    user = auth_service.update_profile(current_user.username, profile_data)
    return User.model_validate(user, from_attributes=True)


@router.put(
    "/me/default-project",
    summary="Set the current user's default project",
    operation_id="setCurrentUserDefaultProject",
)
def set_current_user_default_project(
    request: DefaultProjectUpdate,
    current_user: CurrentUserDep,
    service: ProjectServiceDep,
) -> User:
    """Make a project the current user belongs to their default project.

    The default project is used when a request names no project with the ``X-Project-Id``
    header. Returns 403 when the user is not an active member of the project.
    """
    user = service.set_default_project(current_user, request.project_id)
    return User.model_validate(user, from_attributes=True)


@router.post("/logout", summary="Logout user", operation_id="logout")
def logout() -> SuccessResponse:
    """Logout the current user.

    Returns
    -------
    SuccessResponse
        Success message confirming logout

    """
    return SuccessResponse(message="Successfully logged out")


@router.post(
    "/change-password",
    summary="Change user password",
    operation_id="changePassword",
)
def change_password(
    password_data: PasswordChange,
    current_user: CurrentUserDep,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> SuccessResponse:
    """Change the current user's password.

    Parameters
    ----------
    password_data : PasswordChange
        Contains current_password and new_password
    current_user : User
        Current authenticated user injected via dependency
    auth_service : AuthService
        The auth service instance

    Returns
    -------
    SuccessResponse
        Success message confirming password change

    """
    return auth_service.change_password(current_user.username, password_data)


@router.post(
    "/reset-password",
    summary="Reset user password (admin only)",
    operation_id="resetPassword",
)
def reset_password(
    password_data: PasswordReset,
    admin: AdminUserDep,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> PasswordResetResponse:
    """Reset a user's password (admin only).

    Parameters
    ----------
    password_data : PasswordReset
        Contains the target username
    admin : User
        Current authenticated admin user
    auth_service : AuthService
        The auth service instance

    Returns
    -------
    PasswordResetResponse
        Generated temporary password, returned only in this response

    """
    return auth_service.reset_password(admin.username, password_data)


McpAccessDep = Annotated[McpAccessService, Depends(get_mcp_access_service)]


@router.get(
    "/me/mcp-access", operation_id="getMcpAccess", summary="Show MCP account linking status"
)
def get_mcp_access(
    request: Request, response: Response, current_user: CurrentUserDep, service: McpAccessDep
) -> McpAccessStatus:
    response.headers["Cache-Control"] = "no-store"
    return service.status(current_user, request.headers.get("cf-access-jwt-assertion", ""))


@router.put(
    "/me/mcp-access",
    operation_id="linkMcpAccess",
    summary="Link the signed-in Cloudflare user to QDash",
)
def link_mcp_access(
    body: McpAccessLinkRequest,
    request: Request,
    current_user: CurrentUserDep,
    service: McpAccessDep,
) -> McpAccessStatus:
    """Link the Cloudflare account the user reviewed to the current QDash user.

    Returns 409 when Cloudflare now signs in a different account than the reviewed one, or
    when the QDash user or the Cloudflare account already has another link.
    """
    return service.link(
        current_user,
        request.headers.get("cf-access-jwt-assertion", ""),
        expected_confirmation_id=body.expected_confirmation_id,
    )


@router.delete(
    "/me/mcp-access",
    operation_id="unlinkMcpAccess",
    status_code=204,
    summary="Revoke the current MCP identity link",
)
def unlink_mcp_access(current_user: CurrentUserDep, service: McpAccessDep) -> None:
    service.unlink(current_user)

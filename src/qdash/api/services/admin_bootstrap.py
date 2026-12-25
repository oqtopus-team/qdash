"""Creation of an initial administrator with the default project it owns.

The API startup (``qdash.api.lifespan``, the admin of ``QDASH_ADMIN_USERNAME``) and the first run
of a managed local instance (``qdash.runtime.bootstrap``, a generated admin) both create their
account here. The callers decide whether an admin is wanted and which login it gets. An account
that already exists is never changed.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from qdash.api.lib.auth import get_password_hash
from qdash.api.lib.errors import ConflictError
from qdash.api.services.project_service import ProjectService
from qdash.datamodel.system_info import SystemInfoModel
from qdash.datamodel.user import SystemRole, generate_user_id
from qdash.repository.project import MongoProjectRepository
from qdash.repository.user import MongoUserRepository, UserRecord

if TYPE_CHECKING:
    from qdash.repository.project import ProjectRecord


class AdminStatus(Enum):
    """What :func:`create_admin_with_project` found or did."""

    CREATED = "created"
    EXISTS = "exists"
    """A user with this name existed before the call."""
    CREATED_ELSEWHERE = "created_elsewhere"
    """Another process, such as a second API worker, inserted the user during the call."""


@dataclass(frozen=True)
class AdminBootstrapResult:
    """The outcome; ``user`` and ``project`` are set only when this call created them."""

    status: AdminStatus
    user: UserRecord | None = None
    project: ProjectRecord | None = None


def link_default_project(
    user: UserRecord, name: str, description: str | None = None
) -> ProjectRecord:
    """Make the project ``name`` that ``user`` owns its default project, creating it when missing.

    A project of that name the user already owns, left by a run interrupted after creating it,
    is reused and its owner membership restored, so a retry never creates a second one.
    """
    service = ProjectService()
    try:
        project = service.create_project(
            owner_username=user.username, name=name, description=description
        )
    except ConflictError:
        existing = MongoProjectRepository().find_one({"owner_user_id": user.user_id, "name": name})
        if existing is None:
            raise
        service.ensure_owner_membership(existing)
        project = existing
    service.set_user_default_project(user, project.project_id)
    return project


def create_admin_with_project(
    username: str,
    password: str,
    *,
    display_name: str,
    project_name: str,
    project_description: str | None = None,
) -> AdminBootstrapResult:
    """Create the system admin ``username`` and its default project unless the user exists.

    Safe to call from several processes at once: only the one whose insert succeeds creates
    the project.
    """
    users = MongoUserRepository()
    if users.find_by_username(username) is not None:
        return AdminBootstrapResult(AdminStatus.EXISTS)
    user = UserRecord(
        user_id=generate_user_id(),
        username=username,
        hashed_password=get_password_hash(password),
        access_token=secrets.token_urlsafe(32),
        display_name=display_name,
        system_role=SystemRole.ADMIN,
        system_info=SystemInfoModel(),
    )
    if not users.insert_if_absent(user):
        return AdminBootstrapResult(AdminStatus.CREATED_ELSEWHERE)
    project = link_default_project(user, project_name, project_description)
    return AdminBootstrapResult(AdminStatus.CREATED, user=user, project=project)

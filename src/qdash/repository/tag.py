"""MongoDB implementation of TagRepository.

This module provides the concrete MongoDB implementation for tag
data access operations.
"""

import logging

from qdash.dbmodel.workspace.tag import TagDocument
from qdash.repository.lookups import user_id_for_username

logger = logging.getLogger(__name__)


class MongoTagRepository:
    """MongoDB implementation of TagRepository.

    Example
    -------
        >>> repo = MongoTagRepository()
        >>> tags = repo.list_by_project("project-1")

    """

    def list_by_project(self, project_id: str) -> list[str]:
        """List all tag names for a project.

        Parameters
        ----------
        project_id : str
            The project identifier

        Returns
        -------
        list[str]
            List of tag names

        """
        tags = TagDocument.find({"project_id": project_id}).run()
        return [tag.name for tag in tags]

    def insert_tags(self, tags: list[str], username: str, project_id: str) -> None:
        """Insert tags if they don't exist.

        Parameters
        ----------
        tags : list[str]
            List of tag names to insert
        username : str
            The username
        project_id : str
            The project identifier

        """

        for tag in tags:
            doc = TagDocument.find_one(
                {"project_id": project_id, "name": tag, "username": username}
            ).run()
            if doc is None:
                doc = TagDocument(
                    project_id=project_id,
                    user_id=user_id_for_username(username),
                    username=username,
                    name=tag,
                )
                doc.save()

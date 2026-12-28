"""Persistence of this deployment's identity."""

from __future__ import annotations

import uuid

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from qdash.common.utils.datetime import now
from qdash.dbmodel.identity.deployment import DeploymentDocument

_KEY = {"key": "deployment"}


class MongoDeploymentRepository:
    """Read the deployment's namespace, creating it on first use."""

    def namespace(self) -> str:
        """The stable opaque namespace of this deployment.

        It lives in the database next to the projects it qualifies, so every API replica
        returns the same value and it survives restarts and upgrades.
        """
        collection = DeploymentDocument.get_collection()
        initial = {"namespace": uuid.uuid4().hex, "created_at": now()}
        try:
            stored = collection.find_one_and_update(
                _KEY,
                {"$setOnInsert": initial},
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            # Another replica inserted the record first; its namespace stands.
            stored = collection.find_one(_KEY)
        if stored is None:
            msg = "The deployment record disappeared while it was read"
            raise RuntimeError(msg)
        return str(stored["namespace"])

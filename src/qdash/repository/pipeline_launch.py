"""Repository for the origins callers report when they launch a pipeline."""

from typing import TypeAlias

from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.pipeline_launch import PipelineLaunchDocument

# The stored launch report this repository accepts. Services name it through this alias so
# they depend on the repository's contract, not on the persistence model.
PipelineLaunchRecord: TypeAlias = PipelineLaunchDocument


class MongoPipelineLaunchRepository:
    """Store the reported origin of a launched pipeline, once per flow run."""

    def insert_once(self, launch: PipelineLaunchDocument) -> bool:
        """Insert a launch report; False when one of its flow run is already stored."""
        try:
            launch.insert()
        except DuplicateKeyError:
            return False
        return True


__all__ = ["MongoPipelineLaunchRepository", "PipelineLaunchRecord"]

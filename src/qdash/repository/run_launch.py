"""Repository for the origins callers report when they launch a run."""

from collections.abc import Iterable, Sequence
from typing import Any, NotRequired, TypeAlias, TypedDict, cast

from pymongo.errors import DuplicateKeyError

from qdash.dbmodel.calibration.run_launch import RunLaunchDocument

# The stored launch report this repository accepts. Services name it through this alias so
# they depend on the repository's contract, not on the persistence model.
RunLaunchRecord: TypeAlias = RunLaunchDocument


class LaunchOriginRow(TypedDict):
    """A launch report projected to its flow run and the origin the caller reported."""

    chip_id: str
    flow_run_id: str
    reported_origin: NotRequired[dict[str, Any] | None]


class MongoRunLaunchRepository:
    """Store the reported origin of a launched run, once per flow run."""

    def insert_once(self, launch: RunLaunchDocument) -> bool:
        """Insert a launch report; False when one of its flow run is already stored."""
        try:
            launch.insert()
        except DuplicateKeyError:
            return False
        return True

    def list_origins(self, project_id: str, flow_run_ids: Sequence[str]) -> list[LaunchOriginRow]:
        """The project's launch reports of these flow runs, in one query."""
        return list(
            cast(
                "Iterable[LaunchOriginRow]",
                RunLaunchDocument.get_collection().find(
                    {"project_id": project_id, "flow_run_id": {"$in": list(flow_run_ids)}},
                    {"_id": 0, "chip_id": 1, "flow_run_id": 1, "reported_origin": 1},
                ),
            )
        )


__all__ = ["LaunchOriginRow", "MongoRunLaunchRepository", "RunLaunchRecord"]

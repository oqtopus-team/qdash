"""MongoDB repository for provenance activities (task executions)."""

from datetime import datetime

from qdash.dbmodel.odm import SortDirection
from qdash.dbmodel.provenance.provenance import ActivityDocument


class MongoActivityRepository:
    """MongoDB implementation for activity persistence.

    This repository handles activity (task execution) records for
    provenance tracking.
    """

    def create_activity(
        self,
        *,
        execution_id: str,
        task_id: str,
        task_name: str,
        project_id: str,
        task_type: str = "",
        qid: str = "",
        chip_id: str = "",
        started_at: datetime | None = None,
        ended_at: datetime | None = None,
        status: str = "",
    ) -> ActivityDocument:
        """Create an activity record.

        Parameters
        ----------
        execution_id : str
            Parent execution ID
        task_id : str
            Task identifier
        task_name : str
            Name of the task
        project_id : str
            Project identifier
        task_type : str
            Type of task
        qid : str
            Qubit or coupling identifier
        chip_id : str
            Chip identifier
        started_at : datetime | None
            Start time
        ended_at : datetime | None
            End time
        status : str
            Execution status

        Returns
        -------
        ActivityDocument
            Created activity

        """
        activity_id = ActivityDocument.generate_activity_id(execution_id, task_id)

        existing = ActivityDocument.find_one({"activity_id": activity_id}).run()
        if existing is not None:
            existing.task_name = task_name
            existing.task_type = task_type
            existing.qid = qid
            existing.chip_id = chip_id
            existing.started_at = started_at
            existing.ended_at = ended_at
            existing.status = status
            existing.save()
            return existing

        activity = ActivityDocument(
            activity_id=activity_id,
            execution_id=execution_id,
            task_id=task_id,
            task_name=task_name,
            task_type=task_type,
            qid=qid,
            project_id=project_id,
            chip_id=chip_id,
            started_at=started_at,
            ended_at=ended_at,
            status=status,
        )
        activity.insert()
        return activity

    def get_by_id(self, activity_id: str) -> ActivityDocument | None:
        """Get an activity by ID.

        Parameters
        ----------
        activity_id : str
            Activity identifier

        Returns
        -------
        ActivityDocument | None
            Activity or None

        """
        return ActivityDocument.find_one({"activity_id": activity_id}).run()

    def finish_activity(self, activity_id: str, *, status: str, ended_at: datetime) -> None:
        """Set an activity's final status and end time; an unknown ID is ignored."""
        activity = ActivityDocument.find_one({"activity_id": activity_id}).run()
        if activity is None:
            return
        activity.status = status
        activity.ended_at = ended_at
        activity.save()

    def get_in_project(self, project_id: str, activity_id: str) -> ActivityDocument | None:
        """Get an activity by ID within a project, or None if the project has no such activity."""
        return ActivityDocument.find_one(
            {"project_id": project_id, "activity_id": activity_id}
        ).run()

    def get_by_execution(
        self,
        project_id: str,
        execution_id: str,
    ) -> list[ActivityDocument]:
        """Get all activities for an execution.

        Parameters
        ----------
        project_id : str
            Project identifier
        execution_id : str
            Execution ID

        Returns
        -------
        list[ActivityDocument]
            List of activities

        """
        return list(
            ActivityDocument.find(
                {
                    "project_id": project_id,
                    "execution_id": execution_id,
                }
            )
            .sort([("started_at", SortDirection.ASCENDING)])
            .run()
        )

    def count(self, project_id: str) -> int:
        """Count activities for a project.

        Parameters
        ----------
        project_id : str
            Project identifier

        Returns
        -------
        int
            Number of activities

        """
        return ActivityDocument.find({"project_id": project_id}).count()

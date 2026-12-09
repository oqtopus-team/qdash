from qdash.workflow.calibtasks.active_protocols import generate_task_instances
from qdash.workflow.calibtasks.base import BaseTask
from qdash.workflow.calibtasks.extensions import load_custom_tasks
from qdash.workflow.calibtasks.fake import *  # noqa: F403
from qdash.workflow.calibtasks.fake import route_qubex_tasks_to_fake_backend
from qdash.workflow.calibtasks.qubex import *  # noqa: F403
from qdash.workflow.calibtasks.results import PostProcessResult, PreProcessResult, RunResult

# Custom tasks from CALIB_TASKS_EXTRA_PATHS load after the built-in ones so they can add or
# replace tasks, and before the fake backend borrows qubex classes so it borrows replacements.
load_custom_tasks()
route_qubex_tasks_to_fake_backend()

__all__ = [
    "BaseTask",
    "PostProcessResult",
    "PreProcessResult",
    "RunResult",
    "generate_task_instances",
    "load_custom_tasks",
]

"""Load the calibration tasks a project defines in MongoDB for one runtime of that project.

A project member registers a task through the API, which stores its source in the
``user_task`` collection and checks it statically. Every ``ExecutionRuntime`` calls
:func:`load_user_tasks` for its project and backend before it validates task names and keeps
the returned :class:`ProjectTasks`. The runtime hands ``ProjectTasks.classes`` to every lookup
of a task class (``qdash.workflow.calibtasks.instances.find_task_class`` and the functions built
on it), so a run resolves a project task like an installed one and keeps the normal
``TaskExecutor`` path: parameter resolution, artifacts, history, and provenance.

Project tasks never enter ``BaseTask.registry``, which keeps only installed tasks. Two runtimes
of different projects in one process therefore each resolve their own class, even when both
projects define a task of the same name.

Loading rules:

- The backend's installed tasks load first (``ensure_backend_tasks_loaded``). An installed task
  always wins: a project task whose name an installed task registers is skipped with a warning;
  the API refuses such names when a task is saved.
- Each call imports every enabled task again, each as its own module whose name is unique to the
  call and derived from the project, backend, task, revision, and a digest of the source. A task
  deleted and registered again under the same name and revision therefore never reuses the
  deleted implementation.
- While a source runs, ``BaseTask.registry`` is a copy of the installed tasks, so the classes the
  source defines register only there. The import must register its stored task name for the
  backend; that class is kept and every other registration is dropped with the copy. A source
  that raises an ``Exception`` or does not register its task is logged and skipped; the run then
  reports the task as unregistered if it uses it. Any other ``BaseException``, such as
  ``SystemExit``, is re-raised after the same cleanup.
- Each loaded module stays in ``sys.modules`` and its source in ``linecache`` (for tracebacks and
  ``inspect``) until :meth:`ProjectTasks.release`, which the runtime calls when it is collected.
  A task that fails to import leaves neither behind.
- Loading holds ``TASK_LOAD_LOCK``, like every other change to the registry.
"""

from __future__ import annotations

import hashlib
import importlib.abc
import importlib.machinery
import importlib.util
import itertools
import linecache
import logging
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Protocol

from typing_extensions import override

from qdash.plugin_sdk import BaseTask
from qdash.workflow.calibtasks.extensions import TASK_LOAD_LOCK
from qdash.workflow.calibtasks.loader import ensure_backend_tasks_loaded

if TYPE_CHECKING:
    from collections.abc import Sequence
    from types import CodeType

logger = logging.getLogger(__name__)

USER_TASK_MODULE_PREFIX: Final = "_qdash_user_task_"
USER_TASK_FILENAME_PREFIX: Final = "<user task "

# Makes every loaded module name unique in the process, so releasing one runtime's modules
# never removes the modules another runtime still uses.
_load_counter = itertools.count(1)


class StoredUserTask(Protocol):
    """A project task as stored: its name, revision, and source."""

    task_name: str
    revision: int
    source: str


class UserTaskSource(Protocol):
    """Reads the tasks a project registered; ``MongoUserTaskRepository`` implements it."""

    def find_tasks(
        self, *, project_id: str, backend: str | None = None, enabled_only: bool = False
    ) -> Sequence[StoredUserTask]: ...


@dataclass(eq=False)
class ProjectTasks:
    """The task classes one runtime loaded for its project, and the modules it owns."""

    project_id: str
    backend: str
    classes: dict[str, type[BaseTask]] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)
    # (module name, linecache filename) of each loaded module.
    owned: list[tuple[str, str]] = field(default_factory=list)

    @property
    def registered(self) -> list[str]:
        """The names of the tasks loaded, in load order."""
        return list(self.classes)

    def release(self) -> None:
        """Forget the loaded modules and their cached source; the classes stay usable."""
        with TASK_LOAD_LOCK:
            for module_name, filename in self.owned:
                _forget(module_name, filename)
            self.owned.clear()


class _StoredSourceLoader(importlib.abc.InspectLoader):
    """Loads a module from source text held in memory."""

    def __init__(self, source: str, filename: str) -> None:
        self._source = source
        self._filename = filename

    @override
    def get_source(self, fullname: str) -> str:
        return self._source

    @override
    def get_code(self, fullname: str) -> CodeType:
        return self.source_to_code(self._source, self._filename)


def source_digest(source: str) -> str:
    """The SHA-256 digest of a task source."""
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def user_task_module_name(
    project_id: str, backend: str, task_name: str, revision: int, source: str
) -> str:
    """The stem of the modules a stored task revision is imported as; each load adds a suffix."""
    key = f"{project_id}\0{backend}\0{task_name}\0{revision}\0{source_digest(source)}"
    return f"{USER_TASK_MODULE_PREFIX}{hashlib.sha256(key.encode('utf-8')).hexdigest()[:16]}"


def load_user_tasks(
    project_id: str, backend: str, *, source: UserTaskSource | None = None
) -> ProjectTasks:
    """Import the enabled tasks ``project_id`` defines for ``backend``.

    Parameters
    ----------
    project_id : str
        Project whose runs need the tasks.
    backend : str
        Backend the tasks run on.
    source : UserTaskSource | None
        Where the stored tasks are read; defaults to MongoDB.

    Returns
    -------
    ProjectTasks
        The task classes loaded, by name, and the tasks skipped or not imported. The caller
        owns the loaded modules and calls ``release`` when it no longer runs the tasks.

    """
    ensure_backend_tasks_loaded(backend)
    tasks = ProjectTasks(project_id=project_id, backend=backend)
    source = source or _default_source()
    if source is None:
        return tasks
    stored = list(source.find_tasks(project_id=project_id, backend=backend, enabled_only=True))
    with TASK_LOAD_LOCK:
        try:
            for task in sorted(stored, key=lambda item: item.task_name):
                _import_task(tasks, task)
        except BaseException:
            # The caller never receives these tasks, so nothing else would release them.
            tasks.release()
            raise
    if tasks.classes:
        logger.info(
            "Loaded %d task(s) of project %s for backend %s: %s",
            len(tasks.classes),
            project_id,
            backend,
            ", ".join(tasks.classes),
        )
    return tasks


def _default_source() -> UserTaskSource | None:
    """MongoDB, or None when no database is bound.

    Outside ``ENV=test`` ``initialize_repository`` binds every model or raises, so the
    collection is unbound only under ``ENV=test`` when a test installed no database; such a
    project has no stored tasks. Errors of a bound database still propagate from ``find_tasks``.
    """
    from qdash.repository.initialize import initialize_repository
    from qdash.repository.user_task import MongoUserTaskRepository

    initialize_repository()
    if not MongoUserTaskRepository.is_connected():
        logger.debug("No database is bound; loading no project tasks")
        return None
    return MongoUserTaskRepository()


def _forget(module_name: str, filename: str) -> None:
    sys.modules.pop(module_name, None)
    linecache.cache.pop(filename, None)


def _import_task(tasks: ProjectTasks, task: StoredUserTask) -> None:
    """Import one stored task and keep only its class; record why when it cannot be used."""
    name, backend, project_id = task.task_name, tasks.backend, tasks.project_id
    installed = BaseTask.registry.get(backend, {}).get(name)
    if installed is not None:
        reason = f"installed task {installed.__module__}.{installed.__qualname__} has this name"
        logger.warning("Skipping task %s of project %s: %s", name, project_id, reason)
        tasks.skipped[name] = reason
        return

    load_id = next(_load_counter)
    stem = user_task_module_name(project_id, backend, name, task.revision, task.source)
    module_name = f"{stem}_{load_id}"
    filename = (
        f"{USER_TASK_FILENAME_PREFIX}{project_id}/{backend}/{name} r{task.revision} "
        f"{source_digest(task.source)[:12]} #{load_id}>"
    )
    loader = _StoredSourceLoader(task.source, filename)
    spec = importlib.machinery.ModuleSpec(module_name, loader, origin=filename)
    # A location gives the module a __file__, so inspect and provenance can read the source.
    spec.has_location = True
    module = importlib.util.module_from_spec(spec)
    # Tracebacks and inspect read the stored source through linecache; mtime None keeps the
    # entry cached until the module is released.
    linecache.cache[filename] = (len(task.source), None, task.source.splitlines(True), filename)
    sys.modules[module_name] = module

    installed_registry = BaseTask.registry
    # The source's classes register in this copy only; the installed registry never sees them.
    scratch = {key: dict(classes) for key, classes in installed_registry.items()}
    BaseTask.registry = scratch
    task_class: type[BaseTask] | None = None
    try:
        loader.exec_module(module)
        task_class = scratch.get(backend, {}).get(name)
    except Exception as exc:
        logger.exception("Failed to import task %s of project %s", name, project_id)
        tasks.failed[name] = f"{type(exc).__name__}: {exc}"
    except BaseException:
        _forget(module_name, filename)
        raise
    finally:
        BaseTask.registry = installed_registry

    if task_class is None or task_class.__module__ != module_name:
        if name not in tasks.failed:
            reason = f"the source registers no task named {name!r} for backend {backend!r}"
            logger.error("Skipping task %s of project %s: %s", name, project_id, reason)
            tasks.failed[name] = reason
        _forget(module_name, filename)
        return
    tasks.classes[name] = task_class
    tasks.owned.append((module_name, filename))

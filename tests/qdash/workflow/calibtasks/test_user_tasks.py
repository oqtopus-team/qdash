"""Project tasks stored in MongoDB load for one runtime and never enter the installed registry."""

from __future__ import annotations

import gc
import inspect
import linecache
import sys
import textwrap
import threading
import types
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest
from pymongo.errors import ServerSelectionTimeoutError

from qdash.dbmodel.user_task import UserTaskDocument
from qdash.plugin_sdk import BaseTask
from qdash.repository.user_task import MongoUserTaskRepository
from qdash.workflow.calibtasks import ensure_backend_tasks_loaded, generate_task_instances
from qdash.workflow.calibtasks.instances import find_task_class, is_mux_task
from qdash.workflow.calibtasks.user_tasks import (
    USER_TASK_FILENAME_PREFIX,
    USER_TASK_MODULE_PREFIX,
    ProjectTasks,
    load_user_tasks,
)
from qdash.workflow.service._internal.runtime.execution_config import build_calib_config
from qdash.workflow.service._internal.runtime.runtime import (
    ExecutionRuntime,
    RuntimeRepositories,
)
from qdash.workflow.service._internal.settings import GitHubPolicy, RuntimeSettings

if TYPE_CHECKING:
    from collections.abc import Iterator

BACKEND = "labsim_user_tasks"
EMULATOR = "qubex_emulator"
RACE_EVENTS_MODULE = "_qdash_test_race_events"


def task_source(
    task_name: str, *, backend: str = BACKEND, marker: str = "a", body: str = ""
) -> str:
    return textwrap.dedent(
        f'''
        from qdash.plugin_sdk import BaseTask


        class {task_name}(BaseTask):
            """Project task."""

            name = "{task_name}"
            backend = "{backend}"
            task_type = "qubit"
            marker = "{marker}"

            def preprocess(self, backend, qid):
                return None

            def run(self, backend, qid):
                return None

            def postprocess(self, backend, execution_id, run_result, qid):
                return None
        '''
    ) + textwrap.dedent(body)


@dataclass
class StoredTask:
    task_name: str
    source: str
    revision: int = 1


@dataclass
class FakeSource:
    """Stored tasks per project; ``find_tasks`` returns those of one project."""

    tasks: dict[str, list[StoredTask]] = field(default_factory=dict)

    def find_tasks(
        self, *, project_id: str, backend: str | None = None, enabled_only: bool = False
    ) -> list[StoredTask]:
        return list(self.tasks.get(project_id, []))


def registry_snapshot() -> dict[str, dict[str, type[BaseTask]]]:
    return {backend: dict(tasks) for backend, tasks in BaseTask.registry.items()}


def residue() -> tuple[set[str], set[str]]:
    """Project task modules left in ``sys.modules`` and sources left in ``linecache``."""
    modules = {name for name in sys.modules if name.startswith(USER_TASK_MODULE_PREFIX)}
    sources = {name for name in linecache.cache if name.startswith(USER_TASK_FILENAME_PREFIX)}
    return modules, sources


def marker_of(task_class: type[BaseTask] | None) -> str:
    """The ``marker`` attribute the test sources set, telling their implementations apart."""
    assert task_class is not None
    marker = vars(task_class)["marker"]
    assert isinstance(marker, str)
    return marker


@pytest.fixture(autouse=True)
def clean_process() -> Iterator[None]:
    """Each test starts and must end without project task modules or cached sources."""
    ensure_backend_tasks_loaded(EMULATOR)
    gc.collect()
    assert residue() == (set(), set())
    before = registry_snapshot()
    yield
    gc.collect()
    leftover = residue()
    for name in leftover[0]:
        del sys.modules[name]
    for name in leftover[1]:
        del linecache.cache[name]
    assert registry_snapshot() == before
    assert leftover == (set(), set())


def test_loads_the_enabled_tasks_without_touching_the_registry() -> None:
    before = registry_snapshot()
    source = FakeSource({"p1": [StoredTask("LabProbe", task_source("LabProbe"))]})

    tasks = load_user_tasks("p1", BACKEND, source=source)

    assert tasks.registered == ["LabProbe"]
    task_class = tasks.classes["LabProbe"]
    assert task_class.__module__.startswith(USER_TASK_MODULE_PREFIX)
    assert "Project task." in inspect.getsource(task_class)
    assert registry_snapshot() == before
    assert find_task_class("LabProbe", BACKEND) is None
    instances = generate_task_instances(["LabProbe"], {"LabProbe": {}}, BACKEND, tasks.classes)
    assert type(instances["LabProbe"]) is task_class

    tasks.release()

    assert residue() == (set(), set())


def test_an_installed_task_keeps_its_name() -> None:
    installed_name = next(iter(BaseTask.registry[EMULATOR]))
    installed = BaseTask.registry[EMULATOR][installed_name]
    source = FakeSource(
        {"p1": [StoredTask(installed_name, task_source(installed_name, backend=EMULATOR))]}
    )

    tasks = load_user_tasks("p1", EMULATOR, source=source)

    assert installed_name in tasks.skipped
    assert tasks.classes == {}
    assert find_task_class(installed_name, EMULATOR, tasks.classes) is installed


def test_a_source_that_fails_to_import_leaves_nothing_behind() -> None:
    broken = task_source("Broken", body="raise RuntimeError('missing driver')\n")
    source = FakeSource({"p1": [StoredTask("Broken", broken)]})

    tasks = load_user_tasks("p1", BACKEND, source=source)

    assert tasks.failed == {"Broken": "RuntimeError: missing driver"}
    assert residue() == (set(), set())


def test_a_base_exception_propagates_after_cleanup() -> None:
    aborted = task_source("Aborted", body="raise SystemExit('import aborted')\n")
    source = FakeSource({"p1": [StoredTask("Aborted", aborted)]})
    before = registry_snapshot()

    with pytest.raises(SystemExit, match="import aborted"):
        load_user_tasks("p1", BACKEND, source=source)

    assert registry_snapshot() == before
    assert residue() == (set(), set())


def test_a_base_exception_releases_the_tasks_loaded_before_it() -> None:
    aborted = task_source("ZAborted", body="raise SystemExit('import aborted')\n")
    source = FakeSource(
        {"p1": [StoredTask("ZAborted", aborted), StoredTask("AValid", task_source("AValid"))]}
    )
    before = registry_snapshot()

    with pytest.raises(SystemExit, match="import aborted"):
        load_user_tasks("p1", BACKEND, source=source)

    assert registry_snapshot() == before
    assert residue() == (set(), set())


class RaceEvents(types.ModuleType):
    """Lets a task source pause its import until the test resumes it."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.defined = threading.Event()
        self.resume = threading.Event()


def test_a_concurrent_lookup_never_sees_a_task_while_it_imports() -> None:
    # The source reaches these events through a module the test installs for it.
    events = RaceEvents(RACE_EVENTS_MODULE)
    pausing = f"""
import {RACE_EVENTS_MODULE} as _events

_events.defined.set()
_events.resume.wait(10)
"""
    source = FakeSource({"p1": [StoredTask("RaceProbe", task_source("RaceProbe", body=pausing))]})
    loaded: list[ProjectTasks] = []
    found: list[type[BaseTask] | None] = []
    importer = threading.Thread(
        target=lambda: loaded.append(load_user_tasks("p1", BACKEND, source=source))
    )
    lookup = threading.Thread(
        target=lambda: found.append(find_task_class("RaceProbe", BACKEND, {}))
    )
    sys.modules[RACE_EVENTS_MODULE] = events
    try:
        importer.start()
        assert events.defined.wait(10)
        lookup.start()
        # The lookup waits for the import, which holds the load lock while RaceProbe is defined.
        lookup.join(0.2)
        assert lookup.is_alive()
    finally:
        events.resume.set()
        importer.join(10)
        lookup.join(10)
        del sys.modules[RACE_EVENTS_MODULE]

    assert found == [None]
    assert loaded[0].registered == ["RaceProbe"]
    loaded[0].release()


def test_a_source_keeps_only_its_stored_task() -> None:
    installed_name = next(iter(BaseTask.registry[EMULATOR]))
    before = registry_snapshot()
    # Besides its own task, the source would replace an installed task and add another.
    extra = f"""

class Replacement(LabProbe):
    name = "{installed_name}"
    backend = "{EMULATOR}"


class Sneaky(LabProbe):
    name = "Sneaky"
"""
    source = FakeSource({"p1": [StoredTask("LabProbe", task_source("LabProbe", body=extra))]})

    tasks = load_user_tasks("p1", BACKEND, source=source)

    assert tasks.registered == ["LabProbe"]
    assert registry_snapshot() == before
    tasks.release()


def test_a_source_without_its_task_is_reported() -> None:
    source = FakeSource({"p1": [StoredTask("Expected", task_source("Other"))]})

    tasks = load_user_tasks("p1", BACKEND, source=source)

    assert "registers no task named 'Expected'" in tasks.failed["Expected"]
    assert residue() == (set(), set())


def test_a_recreated_task_at_the_same_revision_runs_its_new_source() -> None:
    first = load_user_tasks(
        "p1", BACKEND, source=FakeSource({"p1": [StoredTask("Probe", task_source("Probe"))]})
    )
    first.release()
    # Deleted, then registered again with other source: revision 1 again.
    second = load_user_tasks(
        "p1",
        BACKEND,
        source=FakeSource({"p1": [StoredTask("Probe", task_source("Probe", marker="b"))]}),
    )

    assert first.classes["Probe"].__module__ != second.classes["Probe"].__module__
    instance = generate_task_instances(["Probe"], {"Probe": {}}, BACKEND, second.classes)["Probe"]
    assert marker_of(type(instance)) == "b"
    second.release()


def test_releasing_one_load_keeps_the_sources_of_the_others() -> None:
    original = load_user_tasks(
        "p1", BACKEND, source=FakeSource({"p1": [StoredTask("Probe", task_source("Probe"))]})
    )
    revised = load_user_tasks(
        "p1",
        BACKEND,
        source=FakeSource({"p1": [StoredTask("Probe", task_source("Probe", marker="b"), 2)]}),
    )
    switched = load_user_tasks(
        "p2",
        BACKEND,
        source=FakeSource({"p2": [StoredTask("Probe", task_source("Probe", marker="c"))]}),
    )

    original.release()

    _, sources = residue()
    assert len(sources) == 2
    assert not any(
        name.startswith(f"{USER_TASK_FILENAME_PREFIX}p1/") and " r1 " in name for name in sources
    )
    revised.release()
    assert all(f"{USER_TASK_FILENAME_PREFIX}p2/" in name for name in residue()[1])
    switched.release()
    assert residue() == (set(), set())


def _settings(**overrides: Any) -> RuntimeSettings:
    values: dict[str, Any] = {
        "username": "test_user",
        "chip_id": "chip_1",
        "project_id": "p1",
        "backend_name": EMULATOR,
        "github": GitHubPolicy.disabled(),
    }
    values.update(overrides)
    return RuntimeSettings(**values)


def _runtime(project_id: str, source: FakeSource, **overrides: Any) -> ExecutionRuntime:
    return ExecutionRuntime(
        _settings(project_id=project_id, **overrides),
        repositories=RuntimeRepositories(user_tasks=source),
    )


def test_overlapping_runtimes_each_resolve_their_own_project_task() -> None:
    source = FakeSource(
        {
            "p1": [StoredTask("Probe", task_source("Probe", backend=EMULATOR, marker="a"))],
            "p2": [StoredTask("Probe", task_source("Probe", backend=EMULATOR, marker="b"))],
        }
    )
    before = registry_snapshot()
    defaults = {"Probe": {"run": {}, "input": {}}}

    first = _runtime("p1", source, task_defaults=defaults)
    second = _runtime("p2", source, task_defaults=defaults)

    for runtime, marker in ((first, "a"), (second, "b"), (first, "a"), (second, "b")):
        classes = runtime.project_task_classes
        assert marker_of(find_task_class("Probe", EMULATOR, classes)) == marker
        config = build_calib_config(
            runtime.settings,
            qids=["0"],
            execution_id="20240101-001",
            note={},
            worker=False,
            connect_backend=False,
            mux_mapping=None,
            configuration_mode=None,
            project_tasks=classes,
        )
        instance = generate_task_instances(
            ["Probe"], {"Probe": {}}, EMULATOR, config.project_tasks
        )["Probe"]
        assert marker_of(type(instance)) == marker
        assert not is_mux_task("Probe", EMULATOR, classes)
    assert registry_snapshot() == before
    assert find_task_class("Probe", EMULATOR) is None

    del first, second, runtime


def test_a_runtime_of_another_project_rejects_the_task() -> None:
    source = FakeSource({"p1": [StoredTask("LabProbe", task_source("LabProbe", backend=EMULATOR))]})
    owner = _runtime("p1", source)

    with pytest.raises(ValueError, match="LabProbe"):
        _runtime("p2", source, task_defaults={"LabProbe": {"run": {}, "input": {}}})

    assert "LabProbe" in owner.project_task_classes
    del owner


def test_a_collected_runtime_releases_its_task_modules() -> None:
    source = FakeSource({"p1": [StoredTask("LabProbe", task_source("LabProbe", backend=EMULATOR))]})
    runtime = _runtime("p1", source)
    assert residue() != (set(), set())

    del runtime
    gc.collect()

    assert residue() == (set(), set())


def test_a_runtime_reads_enabled_tasks_from_mongodb(init_db: Any) -> None:
    common = {"backend": EMULATOR, "created_by": "alice", "updated_by": "alice"}
    UserTaskDocument(
        project_id="p1",
        task_name="StoredProbe",
        class_name="StoredProbe",
        source=task_source("StoredProbe", backend=EMULATOR),
        **common,
    ).insert()
    UserTaskDocument(
        project_id="p1",
        task_name="DisabledProbe",
        class_name="DisabledProbe",
        source=task_source("DisabledProbe", backend=EMULATOR),
        enabled=False,
        **common,
    ).insert()

    runtime = ExecutionRuntime(_settings())

    assert list(runtime.project_task_classes) == ["StoredProbe"]
    del runtime


def _refuse_reads(_self: object, **_kwargs: object) -> list[StoredTask]:
    raise AssertionError("an unbound database must not be read")


def test_a_runtime_without_a_database_loads_no_project_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Plugin suites build runtimes with no database and without the root conftest.
    monkeypatch.setattr(UserTaskDocument, "_collection", None)
    monkeypatch.setattr(MongoUserTaskRepository, "find_tasks", _refuse_reads)

    runtime = ExecutionRuntime(_settings())

    assert dict(runtime.project_task_classes) == {}
    del runtime


def test_errors_of_a_bound_database_propagate(
    init_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(_self: object, **_kwargs: object) -> list[StoredTask]:
        raise ServerSelectionTimeoutError("database unavailable")

    monkeypatch.setattr(MongoUserTaskRepository, "find_tasks", unavailable)

    with pytest.raises(ServerSelectionTimeoutError, match="database unavailable"):
        ExecutionRuntime(_settings())

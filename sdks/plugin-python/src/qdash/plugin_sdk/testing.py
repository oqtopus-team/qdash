"""Conformance checks a plugin's own test suite runs against its spec, backends, and tasks.

Each ``assert_*`` helper raises ``AssertionError`` with a message that names the broken
contract, so it works under pytest, unittest, or a plain script, and needs nothing beyond
this package. :func:`run_plugin_conformance` runs every check that applies to a
``PluginSpec`` in one call::

    from qdash.plugin_sdk.testing import isolated_task_registry, run_plugin_conformance

    from my_lab.backend import MyBackend
    from my_lab.plugin import PLUGIN


    def test_plugin_conforms() -> None:
        with isolated_task_registry("my_lab"):
            run_plugin_conformance(
                PLUGIN,
                entry_point="my_lab.plugin:PLUGIN",
                backend_factories={"my_backend": lambda: MyBackend({})},
            )

The checks mirror what QDash does when it loads and runs a plugin; they do not replace the
plugin's own unit tests of its measurement and fitting logic.
"""

from __future__ import annotations

import dataclasses
import importlib
import inspect
import sys
import tempfile
from collections.abc import Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from qdash.plugin_sdk._testing_isolation import forbidden_imports
from qdash.plugin_sdk._testing_raw_data import (
    check_batch_raw_data,
    check_raw_data_items,
    check_required_raw_data,
)
from qdash.plugin_sdk._testing_resources import check as _check
from qdash.plugin_sdk._testing_resources import (
    check_knowledge_path,
    check_metrics_file,
    knowledge_root,
    resolve_reference,
    task_catalog_names,
    topology_ids,
)
from qdash.plugin_sdk._testing_resources import fail as _fail
from qdash.plugin_sdk._testing_threads import assert_backend_thread_safe
from qdash.plugin_sdk.backend import BaseBackend
from qdash.plugin_sdk.capabilities import BeforeTaskRunHook, CalibrationNoteCapability
from qdash.plugin_sdk.compatibility import PLUGIN_SDK_API_VERSION, is_sdk_api_compatible
from qdash.plugin_sdk.figures import PNG_SIGNATURE, FigureArtifact, figure_image_problem
from qdash.plugin_sdk.manifest import BackendCapability, BackendManifest
from qdash.plugin_sdk.module_state import is_within
from qdash.plugin_sdk.parameters import OutputParameterModel, TaskTypes
from qdash.plugin_sdk.plugin import KnowledgeSpec, PluginSpec
from qdash.plugin_sdk.results import PostProcessResult, RunResult
from qdash.plugin_sdk.task import BaseTask
from qdash.plugin_sdk.task_discovery import find_module_tasks, import_task_submodules

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence
    from types import ModuleType

__all__ = [
    "DEFAULT_FORBIDDEN_IMPORTS",
    "ConformanceReport",
    "IdleSchedulingContext",
    "assert_backend_conforms",
    "assert_backend_thread_safe",
    "assert_knowledge_conforms",
    "assert_manifest_conforms",
    "assert_plugin_entry_point_isolation",
    "assert_task_catalog_conforms",
    "assert_task_conforms",
    "assert_valid_plugin_spec",
    "isolated_task_registry",
    "run_plugin_conformance",
]

DEFAULT_FORBIDDEN_IMPORTS: Final[tuple[str, ...]] = (
    "qdash.agent",
    "qdash.api",
    "qdash.common",
    "qdash.datamodel",
    "qdash.dbmodel",
    "qdash.repository",
    "qdash.workflow",
    "fastapi",
    "matplotlib",
    "plotly",
    "prefect",
    "pymongo",
)
"""Packages a plugin's entry point module must not import: QDash server internals and the
server's heavy dependencies. QDash imports every installed plugin's spec in the API and the
worker, so anything the spec module imports is paid for by every QDash process."""

_TASK_TYPES: Final = frozenset(
    {TaskTypes.QUBIT, TaskTypes.COUPLING, TaskTypes.GLOBAL, TaskTypes.SYSTEM, TaskTypes.MUX}
)


def _check_sdk_api_version(owner: str, version: str | None) -> None:
    if version is None:
        return
    try:
        compatible = is_sdk_api_compatible(version)
    except ValueError as err:
        _fail(f"{owner} sdk_api_version {version!r} is malformed: {err}")
    _check(
        compatible,
        f"{owner} requires qdash-plugin-sdk API {version}, but the installed SDK provides "
        f"API {PLUGIN_SDK_API_VERSION}; QDash would refuse to load it",
    )


def _revalidate(owner: str, spec: object) -> None:
    """Run a frozen spec's constructor checks again on its current field values."""
    try:
        dataclasses.replace(spec)  # ty: ignore[invalid-argument-type]
    except (TypeError, ValueError) as err:
        _fail(f"{owner} is invalid: {err}")


def _import_task_module(owner: str, module_name: str) -> None:
    try:
        importlib.import_module(module_name)
    except Exception as err:
        _fail(f"{owner} task module {module_name!r} cannot be imported: {err!r}")


def assert_valid_plugin_spec(plugin: PluginSpec, *, check_references: bool = False) -> None:
    """Assert that ``plugin`` is a ``PluginSpec`` QDash would load.

    The spec's constructor checks run again, on the spec and every spec it nests. The spec's
    ``sdk_api_version``, and the override of any backend manifest that sets one, must be a
    contract the installed SDK honors.

    Args:
        plugin: The plugin's spec.
        check_references: Also import every ``"<module>:<attribute>"`` target and task module
            the spec names and check that the attribute exists, check each knowledge set with
            :func:`assert_knowledge_conforms`, and resolve each declared task catalog with
            :func:`assert_task_catalog_conforms`. Importing them may pull in the plugin's
            hardware libraries.

    Raises:
        AssertionError: The spec is malformed, incompatible, or, with ``check_references``,
            names a target that cannot be imported or data QDash cannot read.
    """
    _check(
        isinstance(plugin, PluginSpec),
        f"Expected a PluginSpec, got {type(plugin).__name__}",
    )
    owner = f"Plugin {plugin.id!r}"
    _revalidate(owner, plugin)
    _check_sdk_api_version(owner, plugin.sdk_api_version)
    for backend in plugin.backends:
        _revalidate(f"{owner} backend {backend.name!r}", backend)
        if backend.manifest is not None:
            _check_sdk_api_version(
                f"{owner} backend {backend.name!r} manifest", backend.manifest.sdk_api_version
            )
    nested: tuple[tuple[str, Sequence[object]], ...] = (
        ("tasks for backend", plugin.tasks),
        ("target planner", plugin.target_planners),
        ("scheduling policy", plugin.scheduling_policies),
        ("hook", plugin.hooks),
        ("before-hook", plugin.before_hooks),
        ("route", plugin.routes),
        ("agent tool", plugin.agent_tools),
        ("exporter", plugin.exporters),
        ("knowledge set", plugin.knowledge),
    )
    for kind, specs in nested:
        for spec in specs:
            label = getattr(spec, "name", None) or getattr(spec, "backend", "")
            _revalidate(f"{owner} {kind} {label!r}", spec)
    if check_references:
        _check_references(owner, plugin)


def _check_references(owner: str, plugin: PluginSpec) -> None:
    references: list[tuple[str, str]] = [
        (f"{owner} backend {backend.name!r} adapter", backend.adapter)
        for backend in plugin.backends
    ]
    for kind, specs in (
        ("target planner", plugin.target_planners),
        ("scheduling policy", plugin.scheduling_policies),
        ("hook", plugin.hooks),
        ("before-hook", plugin.before_hooks),
        ("route", plugin.routes),
        ("agent tool", plugin.agent_tools),
        ("exporter", plugin.exporters),
    ):
        references.extend((f"{owner} {kind} {spec.name!r} target", spec.target) for spec in specs)
    if plugin.config_schema is not None:
        references.append((f"{owner} config schema", plugin.config_schema))
    for label, reference in references:
        resolve_reference(label, reference)
    for backend in plugin.backends:
        for module in backend.task_modules:
            _import_task_module(f"{owner} backend {backend.name!r}", module)
    for tasks in plugin.tasks:
        for module in tasks.modules:
            _import_task_module(f"{owner} tasks for backend {tasks.backend!r}", module)
    for knowledge in plugin.knowledge:
        assert_knowledge_conforms(knowledge)
    for backend_name, catalog in _declared_catalogs(plugin).items():
        assert_task_catalog_conforms(catalog, backend=backend_name)


def _declared_catalogs(plugin: PluginSpec) -> dict[str, str]:
    """Return the declared task catalog of each backend the plugin describes with one."""
    catalogs = {
        backend.name: backend.task_catalog
        for backend in plugin.backends
        if backend.task_catalog is not None
    }
    catalogs.update(
        {tasks.backend: tasks.catalog for tasks in plugin.tasks if tasks.catalog is not None}
    )
    return catalogs


def assert_knowledge_conforms(knowledge: KnowledgeSpec) -> Path | None:
    """Assert that QDash can read the task knowledge ``knowledge`` names, and return its path.

    The root is resolved as QDash resolves it: a dotted package path names the package's
    directory, found without running the package, and a ``"<module>:<attribute>"`` reference
    is imported and, when callable, called. A resolver may return ``None`` for no knowledge.
    Otherwise the path must be a ``task-knowledge.json`` file or a directory holding one, or
    ``<TaskName>/task.md`` (or ``<category>/<TaskName>/task.md``) task directories.

    Returns:
        The resolved path, or ``None`` when the resolver returned ``None``.

    Raises:
        AssertionError: The spec is malformed, its root cannot be resolved, or the path holds
            no knowledge QDash can read.
    """
    _check(
        isinstance(knowledge, KnowledgeSpec),
        f"Expected a KnowledgeSpec, got {type(knowledge).__name__}",
    )
    owner = f"Knowledge {knowledge.name!r}"
    _revalidate(owner, knowledge)
    root = knowledge_root(owner, knowledge)
    if root is not None:
        check_knowledge_path(owner, root)
    return root


def assert_task_catalog_conforms(target: str, *, backend: str) -> tuple[str, ...]:
    """Assert that a declared task catalog lists ``backend``'s tasks as the QDash API reads them.

    ``target`` is the ``BackendSpec.task_catalog`` or ``TaskSpec.catalog`` reference. It is
    imported and, when it is a callable other than a class, called; the value must be a
    ``task_catalog.json`` path (relative to the module's directory), a ``version: 1`` catalog
    document listing ``backend``, or a sequence of ``TaskCatalogEntry`` records, task classes,
    or task mappings. Every task must validate as a catalog entry with a ``file_path``.

    Returns:
        The names of the tasks the catalog lists for ``backend``, in catalog order.

    Raises:
        AssertionError: The catalog cannot be resolved or is malformed.
    """
    return task_catalog_names(f"Task catalog {target!r} of backend {backend!r}", target, backend)


def assert_plugin_entry_point_isolation(
    entry_point: str, *, extra_forbidden_prefixes: Sequence[str] = ()
) -> ModuleType:
    """Assert that importing a plugin's entry point module stays light, and return the module.

    The module is imported in a fresh interpreter that sees the caller's ``sys.path``, so a
    package on ``sys.path`` works without being installed and modules the calling process
    already imported cannot hide an eager import. The import must not load
    :data:`DEFAULT_FORBIDDEN_IMPORTS` or ``extra_forbidden_prefixes``, such as the plugin's
    own hardware library. The module is then imported in this process and returned.

    Args:
        entry_point: The ``qdash.plugins`` entry point value, ``"<module>:<attribute>"``, or
            a module name. With an attribute, it must be a valid ``PluginSpec``.
        extra_forbidden_prefixes: More packages the import must not load, such as
            ``("qubex", "numpy")``.

    Raises:
        AssertionError: The import fails, loads a forbidden package, or the attribute is
            missing or not a valid ``PluginSpec``.
    """
    module_name, _, attribute = entry_point.partition(":")
    forbidden = (*DEFAULT_FORBIDDEN_IMPORTS, *extra_forbidden_prefixes)
    loaded = forbidden_imports(module_name, forbidden)
    if loaded:
        roots = sorted(
            {
                name
                for name in loaded
                if not any(name != other and is_within(name, other) for other in loaded)
            }
        )
        details = "\n".join(f"    {name} (first imported at {loaded[name]})" for name in roots)
        _fail(
            f"Importing {module_name!r} loads packages a plugin entry point must not import. "
            "QDash imports every plugin's spec in the API and the worker; import heavy or "
            "server modules only in the adapter, task, and hook modules the spec names:\n" + details
        )
    module = importlib.import_module(module_name)
    if attribute:
        _check(
            hasattr(module, attribute),
            f"Entry point {entry_point!r}: module {module_name!r} has no {attribute!r}",
        )
        assert_valid_plugin_spec(getattr(module, attribute))
    return module


def assert_manifest_conforms(
    manifest: BackendManifest, *, expected_name: str | None = None
) -> None:
    """Assert that ``manifest`` is a ``BackendManifest`` the QDash API would accept.

    Every resolver the manifest sets is called: the bundled task catalog must be an existing
    file, the flow templates directory must hold a ``templates.json``, and the configuration
    tree root must be a path or ``None``. A topologies directory, unless its resolver returns
    ``None``, must exist and hold at least one ``*.yaml`` or ``*.yml`` file, each a readable,
    non-empty file that resolves inside the directory, as QDash skips one that resolves
    outside it, such as through a symlink, or not at all. A metrics file, unless its resolver
    returns ``None``, must be a readable, non-empty file; its YAML is not parsed here.

    Raises:
        AssertionError: The manifest is malformed, incompatible, names another backend, or a
            resolver returns something QDash cannot use.
    """
    _check(
        isinstance(manifest, BackendManifest),
        f"Expected a BackendManifest, got {type(manifest).__name__}",
    )
    owner = f"Backend manifest {manifest.name!r}"
    _revalidate(owner, manifest)
    _check(isinstance(manifest.name, str) and manifest.name, "Backend manifest name is empty")
    if expected_name is not None:
        _check(
            manifest.name == expected_name,
            f"{owner} is expected to describe backend {expected_name!r}",
        )
    _check_sdk_api_version(owner, manifest.sdk_api_version)
    catalog = manifest.resolve_bundled_task_catalog()
    if manifest.bundled_task_catalog_resolver is not None:
        _check(
            isinstance(catalog, Path) and catalog.is_file(),
            f"{owner} bundled_task_catalog_resolver returned {catalog!r}, not an existing file",
        )
    templates = manifest.resolve_flow_templates_dir()
    if templates is not None:
        _check(
            isinstance(templates, Path) and (templates / "templates.json").is_file(),
            f"{owner} flow_templates_dir_resolver returned {templates!r}, which holds no "
            "templates.json",
        )
    root = manifest.config_tree_base()
    _check(
        root is None or isinstance(root, Path),
        f"{owner} config tree root_resolver returned {root!r}, not a Path or None",
    )
    if manifest.topologies_dir_resolver is not None:
        try:
            topologies = manifest.resolve_topologies_dir()
        except Exception as err:
            _fail(f"{owner} topologies_dir_resolver raised {err!r}")
        if topologies is not None:
            topology_ids(owner, topologies)
    if manifest.metrics_path_resolver is not None:
        try:
            metrics = manifest.resolve_metrics_path()
        except Exception as err:
            _fail(f"{owner} metrics_path_resolver raised {err!r}")
        if metrics is not None:
            check_metrics_file(owner, metrics)


def assert_backend_conforms(
    backend: BaseBackend, *, expected_name: str | None = None, check_notes: bool = True
) -> None:
    """Assert that ``backend`` honors the ``BaseBackend`` lifecycle QDash drives.

    The backend is connected, queried, and disconnected: ``version()`` must answer while
    connected, and ``disconnect()`` must be safe to call again on a released backend.
    ``get_capabilities()`` must return a tuple of ``BackendCapability`` that
    ``has_capability()`` reports as a ``bool``, and keep every capability the class declares
    in ``capabilities`` (an override that rebuilds the tuple by hand must not drop one). How
    the backend exposes its session is its own API, so the plugin's tests cover it.

    Args:
        backend: A backend built the way the plugin's adapter builds it.
        expected_name: The backend name the plugin's ``BackendSpec`` declares.
        check_notes: Also call ``update_note()`` of the backend's
            ``CalibrationNoteCapability``, when it offers one, with a temporary calibration
            directory, as QDash does after each task.

    Raises:
        AssertionError: The backend breaks the contract.
    """
    _check(
        isinstance(backend, BaseBackend),
        f"Expected a BaseBackend, got {type(backend).__name__}",
    )
    cls_name = type(backend).__name__
    _check(
        isinstance(backend.name, str) and backend.name and backend.name != BaseBackend.name,
        f"{cls_name} must set a class attribute 'name', such as 'my_lab'",
    )
    owner = f"Backend {backend.name!r} ({cls_name})"
    if expected_name is not None:
        _check(
            backend.name == expected_name,
            f"{owner} is registered as backend {expected_name!r}; QDash matches tasks and "
            "results by name, so the two must agree",
        )
    _check_sdk_api_version(owner, backend.sdk_api_version)
    _check_backend_capabilities(backend, owner)
    try:
        _check_connected_backend(backend, owner, check_notes=check_notes)
    except BaseException:
        # Release a backend that a failed check left connected; the check's error wins.
        with suppress(Exception):
            backend.disconnect()
        raise
    for attempt in ("disconnect()", "a second disconnect()"):
        try:
            backend.disconnect()
        except Exception as err:
            _fail(f"{owner} {attempt} raised {err!r}")


def _check_backend_capabilities(backend: BaseBackend, owner: str) -> None:
    capabilities = backend.get_capabilities()
    _check(
        isinstance(capabilities, tuple)
        and all(isinstance(capability, BackendCapability) for capability in capabilities),
        f"{owner} get_capabilities() must return a tuple of BackendCapability, got "
        f"{capabilities!r}",
    )
    for capability_type in (BackendCapability, *(type(c) for c in capabilities)):
        found = backend.has_capability(capability_type)
        _check(
            isinstance(found, bool),
            f"{owner} has_capability({capability_type.__name__}) must return a bool, got "
            f"{type(found).__name__}",
        )
    for capability in capabilities:
        _check(
            backend.has_capability(type(capability)),
            f"{owner} get_capabilities() lists {type(capability).__name__}, but "
            "has_capability() denies it",
        )
    declared = type(backend).capabilities
    for capability in declared:
        _check(
            any(isinstance(found, type(capability)) for found in capabilities),
            f"{owner} declares {type(capability).__name__} in its class capabilities, but "
            "get_capabilities() leaves it out; start the override from *self.capabilities",
        )


def _check_default_planner(manifest: BackendManifest, backend: BaseBackend) -> None:
    """Check the planner ``manifest`` declares, if any, against the one ``backend`` returns."""
    declared = manifest.default_two_qubit_planner
    if declared is None:
        return
    planner = backend.default_target_planner("two_qubit")
    actual = "identity" if planner is None else planner.name
    _check(
        declared == actual,
        f"Backend manifest {manifest.name!r} declares default_two_qubit_planner {declared!r}, "
        f"but its default_target_planner('two_qubit') is {actual!r}",
    )


def _check_connected_backend(backend: BaseBackend, owner: str, *, check_notes: bool) -> None:
    try:
        backend.connect()
    except Exception as err:
        _fail(f"{owner} connect() raised {err!r}")
    version = backend.version()
    _check(
        isinstance(version, str) and version,
        f"{owner} version() must return a non-empty string",
    )
    notes = backend.get_capability(CalibrationNoteCapability) if check_notes else None
    if notes is not None:
        with tempfile.TemporaryDirectory(prefix="qdash-conformance-") as calib_dir:
            note_args = ("conformance", "conformance-chip", calib_dir, "execution", "manager")
            try:
                # QDash always passes the task, so a signature without it must fail here.
                notes.update_note(*note_args, project_id=None, qid="0", task=None)
            except Exception as err:
                _fail(f"{owner} update_note() raised {err!r}")


def _check_task_class(task_cls: type[BaseTask]) -> None:
    _check(
        inspect.isclass(task_cls) and issubclass(task_cls, BaseTask),
        f"Expected a BaseTask subclass, got {task_cls!r}",
    )
    owner = f"Task {task_cls.__name__}"
    _check(isinstance(task_cls.name, str) and task_cls.name, f"{owner} must set 'name'")
    _check(isinstance(task_cls.backend, str) and task_cls.backend, f"{owner} must set 'backend'")
    task_type = getattr(task_cls, "task_type", None)
    _check(
        task_type in _TASK_TYPES,
        f"{owner} task_type {task_type!r} is not one of {sorted(_TASK_TYPES)}",
    )
    abstract = sorted(getattr(task_cls, "__abstractmethods__", ()))
    _check(not abstract, f"{owner} leaves abstract methods unimplemented: {', '.join(abstract)}")


def _check_task_parameters(task: BaseTask) -> None:
    owner = f"Task {type(task).__name__}"
    declared = (
        ("input_parameters", task.input_parameters, type(task).input_spec),
        ("run_parameters", task.run_parameters, type(task).run_spec),
        ("output_parameters", task.output_parameters, type(task).output_spec),
    )
    for attribute, models, spec in declared:
        _check(
            set(models) == set(spec),
            f"{owner} {attribute} {sorted(models)} do not match its declarations {sorted(spec)}",
        )


def _figure_problem(figure: object) -> str | None:
    """Return why QDash cannot save ``figure``, or ``None`` when it can.

    The cases follow the order in which QDash's figure saver dispatches on a figure's type.
    """
    if isinstance(figure, FigureArtifact):
        # The constructor validates the payload; check the image again in case it was
        # replaced afterwards, since QDash writes it under its format's extension.
        if figure.image_bytes is not None and figure.png_bytes is not None:
            return "is a FigureArtifact with both png_bytes and image_bytes"
        if figure.image_bytes is not None or figure.image_format is not None:
            problem = figure_image_problem(figure.image_bytes, figure.image_format)
            return None if problem is None else f"is a FigureArtifact that {problem}"
        return None
    if isinstance(figure, bytes | bytearray):
        return None if bytes(figure).startswith(PNG_SIGNATURE) else "is bytes but not PNG data"
    if isinstance(figure, Mapping):
        return None
    if callable(getattr(figure, "write_json", None)) and callable(
        getattr(figure, "write_image", None)
    ):
        return None
    if callable(getattr(figure, "savefig", None)):
        return None
    return (
        f"is a {type(figure).__name__}, which QDash cannot save; return a Plotly figure, a "
        "FigureArtifact, a Plotly JSON mapping, PNG bytes, or an object with savefig()"
    )


def _check_figures(owner: str, figures: Sequence[object]) -> None:
    for index, figure in enumerate(figures):
        problem = _figure_problem(figure)
        _check(problem is None, f"{owner} figure {index} {problem}")


def assert_task_conforms(
    task_cls: type[BaseTask],
    *,
    backend: BaseBackend | None = None,
    qid: str = "0",
    run_execution: bool = True,
    run_batch: bool = True,
    require_raw_data: bool = False,
) -> PostProcessResult | None:
    """Assert that ``task_cls`` is a task QDash can list, build, and run.

    The class must set ``name``, ``backend``, and a known ``task_type``, and implement every
    abstract method. A new instance must hold one parameter model per declaration.

    With a connected ``backend`` and ``run_execution``, the task runs through the steps the
    QDash task runner calls for one qid: ``resolve_inputs``, ``resolve_run_parameters``,
    ``prepare_run``, the ``before_task_run`` of the backend's ``BeforeTaskRunHook``, ``run``,
    ``extract_raw_data``, and ``postprocess``. ``resolve_inputs`` must return ``None`` and
    every other step its result type, the result must carry no
    ``validation_error``, and every figure must be one QDash can save: a Plotly figure, a
    ``FigureArtifact`` (PNG, SVG, WebP, or JPEG image and/or Plotly JSON), a Plotly JSON
    mapping, PNG ``bytes``, or an object with ``savefig()``.

    Raw data from ``extract_raw_data`` and in ``PostProcessResult.raw_data`` must be a list
    whose items QDash can save as files: a ``RawDataArtifact`` such as ``RawDataFile`` or
    ``PreFitRawData`` with a safe ``extension``, a ``NetCDFArtifact``, or a numeric array.
    Each item is written to a temporary file and must leave a non-empty regular file; only a
    NetCDF write that fails because netCDF4 is missing skips the check. With
    ``require_raw_data``, ``extract_raw_data`` must return at least one item, as a
    measurement task that saves its data before postprocessing does. With ``run_batch``, a
    task that supports batch runs also runs its ``batch_runner`` once on ``[qid]``, and the
    batch raw data extraction (the runner's ``extract_raw_data`` or, when it returns
    ``None``, the task's) must map that qid to raw data under the same rules. The batch
    result is then postprocessed for that qid as the task runner does, by the runner's
    ``postprocess`` or, when it returns ``None``, by the task's ``postprocess``, and must
    pass the same checks as the single-qid result.

    Returns:
        The ``PostProcessResult`` when the task ran, otherwise ``None``.

    Raises:
        AssertionError: The task breaks the contract or its run fails.
    """
    _check_task_class(task_cls)
    owner = f"Task {task_cls.name!r} ({task_cls.__name__})"
    task = task_cls()
    _check_task_parameters(task)
    if backend is None or not run_execution:
        return None
    _check(
        backend.accepts_task(task),
        f"{owner} runs on backend {task_cls.backend!r}, whose results backend "
        f"{backend.name!r} does not persist",
    )
    resolved = task.resolve_inputs(backend, qid)
    _check(
        resolved is None,
        f"{owner} resolve_inputs() returned {type(resolved).__name__}; it must return None "
        "and leave the resolved inputs in input_parameters",
    )
    task.resolve_run_parameters(backend, qid)
    task.prepare_run(backend, qid)
    run_hook = backend.get_capability(BeforeTaskRunHook)
    if run_hook is not None:
        run_hook.before_task_run(task_cls.name, qid)
    run_result = task.run(backend, qid)
    _check(
        isinstance(run_result, RunResult),
        f"{owner} run() returned {type(run_result).__name__}, not a RunResult",
    )
    raw_data = check_raw_data_items(
        owner, "extract_raw_data()", task.extract_raw_data(backend, qid, run_result)
    )
    if require_raw_data:
        check_required_raw_data(owner, "extract_raw_data()", raw_data)
    post = task.postprocess(backend, qid, run_result)
    _check_postprocess_result(owner, "postprocess()", post, qid)
    if run_batch and task_cls.supports_batch_run():
        _check_batch_run(task_cls, backend, qid, owner, require_raw_data=require_raw_data)
    return post


def _check_postprocess_result(owner: str, source: str, post: object, qid: str) -> None:
    """Check one ``PostProcessResult`` as QDash saves it for ``qid``."""
    _check(
        isinstance(post, PostProcessResult),
        f"{owner} {source} returned {type(post).__name__}, not a PostProcessResult",
    )
    if not isinstance(post, PostProcessResult):
        return
    for name, value in post.output_parameters.items():
        _check(
            isinstance(value, OutputParameterModel),
            f"{owner} output {name!r} is {type(value).__name__}, not an OutputParameterModel",
        )
    _check(
        post.validation_error is None,
        f"{owner} rejected its result on qid {qid!r}: {post.validation_error}",
    )
    _check_figures(owner, post.figures)
    check_raw_data_items(owner, "PostProcessResult.raw_data", post.raw_data)


def _check_batch_run(
    task_cls: type[BaseTask],
    backend: BaseBackend,
    qid: str,
    owner: str,
    *,
    require_raw_data: bool,
) -> None:
    """Run the task's ``batch_runner`` on ``[qid]`` as the task runner does and check its results.

    Raw data comes from the runner's ``extract_raw_data`` or, when it returns ``None``,
    from the task's. The qid is then postprocessed as the task runner does: by the runner's
    ``postprocess``, or by the task's ``postprocess`` when the runner returns ``None``.
    """
    task = task_cls()
    runner = task.batch_runner
    _check(runner is not None, f"{owner} supports batch runs but its batch_runner is None")
    if runner is None:
        return
    runner.resolve_inputs(backend, qid)
    task.resolve_run_parameters(backend, qid)
    runner.record_run_parameters(qid)
    runner.prepare_mux_participants({})
    run_result = runner.run(backend, [qid])
    _check(
        isinstance(run_result, RunResult),
        f"{owner} batch_runner.run() returned {type(run_result).__name__}, not a RunResult",
    )
    extracted = runner.extract_raw_data(backend, [qid], run_result)
    source = "batch_runner.extract_raw_data()"
    if extracted is None:
        extracted = {qid: task.extract_raw_data(backend, qid, run_result)}
        source = "extract_raw_data() after a batch run"
    check_batch_raw_data(owner, extracted, [qid], require=require_raw_data, source=source)
    post = runner.postprocess(backend, qid, run_result)
    source = "batch_runner.postprocess()"
    if post is None:
        post = task.postprocess(backend, qid, run_result)
        source = "postprocess() after a batch run"
    _check_postprocess_result(owner, source, post, qid)


@dataclass(frozen=True)
class IdleSchedulingContext:
    """A :class:`~qdash.plugin_sdk.SchedulingContext` of an idle backend, to test a policy offline.

    Nothing runs, so every op may start; ``blocked`` names the ones that may not::

        from qdash.plugin_sdk import SchedulingOp
        from qdash.plugin_sdk.testing import IdleSchedulingContext

        ready = (SchedulingOp("a", priority=1), SchedulingOp("b", priority=2))
        assert [op.op_id for op in MyPolicy().select(ready, IdleSchedulingContext())] == ["b", "a"]
    """

    now: float = 0.0
    in_flight: int = 0
    max_batches: int | None = None
    max_batch_size: int = 1
    running_modes: frozenset[str] = frozenset()
    last_mode: str | None = None
    blocked: frozenset[str] = frozenset()

    def may_start(self, op_id: str) -> bool:
        return op_id not in self.blocked

    def can_admit(self, op_ids: Sequence[str]) -> bool:
        return 0 < len(op_ids) <= self.max_batch_size and self.blocked.isdisjoint(op_ids)


@dataclass(frozen=True)
class ConformanceReport:
    """What :func:`run_plugin_conformance` checked.

    Attributes:
        plugin_id: The plugin's ``id``.
        entry_point_checked: Whether the entry point's import isolation was checked.
        manifests: Names of the backends whose manifest was checked.
        backends: Names of the backends built and driven through their lifecycle.
        tasks: ``(backend, task name)`` of each task checked and run.
        knowledge: Names of the knowledge sets whose root was checked.
        catalog_tasks: ``(backend, task name)`` of each task a declared task catalog lists.
    """

    plugin_id: str
    entry_point_checked: bool
    manifests: tuple[str, ...]
    backends: tuple[str, ...]
    tasks: tuple[tuple[str, str], ...]
    knowledge: tuple[str, ...] = ()
    catalog_tasks: tuple[tuple[str, str], ...] = ()


def _task_modules_by_backend(plugin: PluginSpec) -> dict[str, tuple[str, ...]]:
    modules = {backend.name: backend.task_modules for backend in plugin.backends}
    for tasks in plugin.tasks:
        modules[tasks.backend] = tasks.modules
    return modules


def _plugin_tasks(backend_name: str, modules: Sequence[str]) -> list[type[BaseTask]]:
    """Return the tasks for ``backend_name`` that ``modules`` contribute, by name.

    The tasks are those the QDash worker loads: a later module replaces a task of an earlier one.
    """
    found: dict[str, type[BaseTask]] = {}
    failed = import_task_submodules(modules, modules)
    for module in modules:
        others = [other for other in modules if other != module]
        try:
            tasks = find_module_tasks(
                module, backend_name, other_sources=others, failed_modules=failed
            )
        except ValueError as err:
            _fail(str(err))
        found.update({task.name: task for task in tasks if task.backend == backend_name})
    return [found[name] for name in sorted(found)]


def run_plugin_conformance(
    plugin: PluginSpec,
    *,
    entry_point: str | None = None,
    backend_factories: Mapping[str, Callable[[], BaseBackend]] | None = None,
    sample_qid: str = "0",
    extra_forbidden_prefixes: Sequence[str] = (),
    check_references: bool = False,
    check_notes: bool = True,
    check_worker_threads: bool = True,
    require_raw_data: bool = False,
) -> ConformanceReport:
    """Run every conformance check that applies to ``plugin``.

    1. :func:`assert_valid_plugin_spec`.
    2. With ``entry_point``, :func:`assert_plugin_entry_point_isolation`; the entry point
       must resolve to ``plugin`` itself.
    3. :func:`assert_manifest_conforms` for each backend that publishes a manifest.
    4. :func:`assert_knowledge_conforms` for each knowledge set, and
       :func:`assert_task_catalog_conforms` for each declared task catalog.
    5. For each backend in ``backend_factories``: :func:`assert_backend_conforms` on a
       freshly built backend, and with ``check_worker_threads``
       :func:`assert_backend_thread_safe` on backends built and connected concurrently on
       worker threads, as a run that measures MUXes in parallel drives them. Then its task modules are
       imported and each task they define is checked and run once on ``sample_qid`` with
       :func:`assert_task_conforms`, on the connected backend. A ``default_two_qubit_planner``
       its manifest declares must be the planner the backend returns. When a declared catalog
       describes the backend's tasks, it must list exactly those tasks. A factory may also
       name a backend the plugin adds tasks to through a ``TaskSpec``. With
       ``require_raw_data``, every task run must return raw data from ``extract_raw_data``.

    The tasks a module contributes are found as the QDash worker finds them. Wrap the call in
    :func:`isolated_task_registry` to forget the imported task modules afterwards.

    Raises:
        AssertionError: A check fails.
    """
    assert_valid_plugin_spec(plugin, check_references=check_references)
    if entry_point is not None:
        module = assert_plugin_entry_point_isolation(
            entry_point, extra_forbidden_prefixes=extra_forbidden_prefixes
        )
        _, _, attribute = entry_point.partition(":")
        published = [getattr(module, attribute)] if attribute else list(vars(module).values())
        _check(
            any(value is plugin or value == plugin for value in published),
            f"Entry point {entry_point!r} does not publish plugin {plugin.id!r}",
        )
    manifests = []
    for backend_spec in plugin.backends:
        if backend_spec.manifest is not None:
            assert_manifest_conforms(backend_spec.manifest, expected_name=backend_spec.name)
            manifests.append(backend_spec.name)
    knowledge = []
    for knowledge_spec in plugin.knowledge:
        assert_knowledge_conforms(knowledge_spec)
        knowledge.append(knowledge_spec.name)
    catalogs = {
        name: assert_task_catalog_conforms(target, backend=name)
        for name, target in _declared_catalogs(plugin).items()
    }
    task_modules = _task_modules_by_backend(plugin)
    checked_backends: list[str] = []
    checked_tasks: list[tuple[str, str]] = []
    for name, factory in (backend_factories or {}).items():
        _check(
            name in task_modules,
            f"Plugin {plugin.id!r} has no backend or tasks for backend {name!r}; it declares "
            f"{sorted(task_modules)}",
        )
        backend = factory()
        assert_backend_conforms(backend, expected_name=name, check_notes=check_notes)
        for backend_spec in plugin.backends:
            if backend_spec.name == name and backend_spec.manifest is not None:
                _check_default_planner(backend_spec.manifest, backend)
        if check_worker_threads:
            assert_backend_thread_safe(factory, expected_name=name)
        checked_backends.append(name)
        modules = task_modules[name]
        for module in modules:
            _import_task_module(f"Plugin {plugin.id!r} backend {name!r}", module)
        tasks = _plugin_tasks(name, modules)
        _check(
            not modules or tasks,
            f"Plugin {plugin.id!r} task modules {list(modules)} define no task for backend "
            f"{name!r}; set each task's 'backend' to {name!r}",
        )
        if name in catalogs:
            _check_catalog_lists(plugin.id, name, catalogs[name], tasks)
        backend.connect()
        try:
            for task_cls in tasks:
                assert_task_conforms(
                    task_cls, backend=backend, qid=sample_qid, require_raw_data=require_raw_data
                )
                checked_tasks.append((name, task_cls.name))
        finally:
            backend.disconnect()
    return ConformanceReport(
        plugin_id=plugin.id,
        entry_point_checked=entry_point is not None,
        manifests=tuple(manifests),
        backends=tuple(checked_backends),
        tasks=tuple(checked_tasks),
        knowledge=tuple(knowledge),
        catalog_tasks=tuple((name, task) for name, listed in catalogs.items() for task in listed),
    )


def _check_catalog_lists(
    plugin_id: str, backend: str, listed: Sequence[str], tasks: Sequence[type[BaseTask]]
) -> None:
    """Assert that a declared catalog lists exactly the tasks the task modules define."""
    owner = f"Plugin {plugin_id!r} task catalog of backend {backend!r}"
    defined = {task_cls.name for task_cls in tasks}
    unlisted = sorted(defined - set(listed))
    _check(
        not unlisted,
        f"{owner} leaves out {unlisted}; the QDash task catalog lists only the tasks it names",
    )
    unknown = sorted(set(listed) - defined)
    _check(
        not unknown,
        f"{owner} lists {unknown}, which no task module defines; the worker cannot run them",
    )


@contextmanager
def isolated_task_registry(*packages: str) -> Generator[None]:
    """Forget the modules of ``packages`` first imported inside the block on exit.

    A later block then imports them again and defines their task classes anew, so tests stay
    independent of their order.

    A forgotten submodule is also detached from its parent package when the parent stays
    imported, so ``from my_lab import tasks`` in a later block imports it again instead of
    returning the forgotten module.

    Args:
        packages: Packages, such as ``"my_lab"`` or ``"my_lab.tasks"``, whose modules first
            imported inside the block are removed from ``sys.modules`` on exit.
    """
    before = set(sys.modules)
    try:
        yield
    finally:
        added = [
            name
            for name in sys.modules
            if name not in before and any(is_within(name, package) for package in packages)
        ]
        forgotten = {name: sys.modules.pop(name) for name in added}
        for name, module in forgotten.items():
            parent_name, _, child = name.rpartition(".")
            parent = sys.modules.get(parent_name) if parent_name else None
            if parent is not None and getattr(parent, child, None) is module:
                delattr(parent, child)

"""The conformance kit in ``qdash.plugin_sdk.testing`` accepts a conforming plugin and names
each contract a broken one violates."""

from __future__ import annotations

import dataclasses
import importlib
import sys
import textwrap
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BackendCapability,
    BackendManifest,
    BackendSpec,
    BaseBackend,
    BaseTask,
    CalibrationNoteCapability,
    ConfigTreeSpec,
    FigureArtifact,
    KnowledgeSpec,
    OutputParameterSpec,
    PluginSpec,
    PostProcessResult,
    RunResult,
    TaskSpec,
)
from qdash.plugin_sdk.testing import (
    ConformanceReport,
    assert_backend_conforms,
    assert_manifest_conforms,
    assert_plugin_entry_point_isolation,
    assert_task_conforms,
    assert_valid_plugin_spec,
    isolated_task_registry,
    run_plugin_conformance,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

KIT_LAB_FILES = {
    "__init__.py": "",
    "plugin.py": """
        from qdash.plugin_sdk import BackendSpec, PluginSpec

        PLUGIN = PluginSpec(
            id="kit-lab",
            name="Kit lab",
            version="0.1.0",
            sdk_api_version="1.0.0",
            backends=(
                BackendSpec(
                    name="kit_lab",
                    adapter="kit_lab.backend:KitBackend",
                    task_modules=("kit_lab.tasks",),
                ),
            ),
        )
    """,
    "backend.py": """
        from qdash.plugin_sdk import BaseBackend


        class KitBackend(BaseBackend):
            name = "kit_lab"

            def __init__(self):
                self.instance = None

            def connect(self):
                self.instance = object()

            def disconnect(self):
                self.instance = None

            @property
            def is_connected(self):
                return self.instance is not None

            def version(self):
                return "kit 1"

            def get_instance(self):
                return self.instance
    """,
    "tasks.py": """
        from qdash.plugin_sdk import (
            BaseTask, OutputParameterSpec, PostProcessResult, RunResult,
        )


        class KitTask(BaseTask):
            name = "KitTask"
            backend = "kit_lab"
            task_type = "qubit"
            output_spec = {"t1": OutputParameterSpec(unit="μs")}

            def run(self, backend, qid):
                return RunResult(raw_result=[1.0])

            def postprocess(self, backend, qid, run_result):
                self.output_parameters["t1"].value = run_result.raw_result[0]
                return PostProcessResult(output_parameters=self.output_parameters)
    """,
}


CATALOG_LAB_FILES = {
    "__init__.py": "",
    "plugin.py": """
        from qdash.plugin_sdk import BackendSpec, KnowledgeSpec, PluginSpec

        PLUGIN = PluginSpec(
            id="catalog-lab",
            name="Catalog lab",
            version="0.1.0",
            sdk_api_version="1.0.0",
            backends=(
                BackendSpec(
                    name="catalog_lab",
                    adapter="catalog_lab.backend:CatalogBackend",
                    task_modules=("catalog_lab.tasks",),
                    task_catalog="catalog_lab.catalog:catalog",
                ),
            ),
            knowledge=(KnowledgeSpec(name="catalog-lab-tasks", root="catalog_lab.knowledge"),),
        )
    """,
    "backend.py": KIT_LAB_FILES["backend.py"]
    .replace("kit_lab", "catalog_lab")
    .replace("Kit", "Catalog"),
    "tasks.py": """
        from qdash.plugin_sdk import (
            BaseTask, FigureArtifact, OutputParameterSpec, PostProcessResult,
            RunResult,
        )


        class CheckCatalog(BaseTask):
            name = "CheckCatalog"
            backend = "catalog_lab"
            task_type = "qubit"
            output_spec = {"t1": OutputParameterSpec(unit="μs")}

            def run(self, backend, qid):
                return RunResult(raw_result=None)

            def postprocess(self, backend, qid, run_result):
                self.output_parameters["t1"].value = 1.0
                figure = FigureArtifact(plotly_json={"data": [], "layout": {}})
                return PostProcessResult(output_parameters=self.output_parameters, figures=[figure])


        def generate(name):
            # Built at run time, as a plugin that generates one task per protocol does.
            def postprocess(self, backend, qid, run_result):
                self.output_parameters["t2"].value = 2.0
                return PostProcessResult(output_parameters=self.output_parameters)

            # ABCMeta would otherwise record its own module as the class's module.
            attributes = {
                "__module__": __name__,
                "name": name,
                "output_spec": {"t2": OutputParameterSpec()},
                "postprocess": postprocess,
            }
            return type(name, (CheckCatalog,), attributes)


        Generated = generate("Generated")
    """,
    "catalog.py": """
        from qdash.plugin_sdk import TaskCatalogEntry


        def catalog():
            from catalog_lab import tasks

            return [tasks.CheckCatalog, tasks.Generated]


        PARTIAL = [TaskCatalogEntry(name="CheckCatalog", class_name="CheckCatalog")]
        EXTRA = [*PARTIAL, {"name": "Ghost", "class_name": "Ghost", "file_path": ""}]
        EXTRA.append({"name": "Generated", "class_name": "Generated", "file_path": ""})
    """,
    "knowledge/CheckCatalog/task.md": """
        # CheckCatalog

        Measures T1.

        ## Expected plot

        An exponential decay.
    """,
}


def write_package(root: Path, name: str, files: dict[str, str]) -> None:
    package = root / name
    for filename, source in files.items():
        path = package / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(source), encoding="utf-8")


@pytest.fixture
def kit_lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    write_package(tmp_path, "kit_lab", KIT_LAB_FILES)
    monkeypatch.syspath_prepend(str(tmp_path))
    with isolated_task_registry("kit_lab"):
        yield tmp_path


def kit_lab_attr(module: str, attribute: str) -> Any:
    return getattr(importlib.import_module(f"kit_lab.{module}"), attribute)


@pytest.fixture
def catalog_lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    write_package(tmp_path, "catalog_lab", CATALOG_LAB_FILES)
    monkeypatch.syspath_prepend(str(tmp_path))
    with isolated_task_registry("catalog_lab"):
        yield tmp_path


def catalog_lab_attr(module: str, attribute: str) -> Any:
    return getattr(importlib.import_module(f"catalog_lab.{module}"), attribute)


def _spec(**overrides: Any) -> PluginSpec:
    fields: dict[str, Any] = {
        "id": "my-lab",
        "name": "My Lab",
        "version": "0.1.0",
        "sdk_api_version": "1.0.0",
    }
    fields.update(overrides)
    return PluginSpec(**fields)


@dataclasses.dataclass(frozen=True)
class _RecordingNotes(CalibrationNoteCapability):
    notes: list[str]

    @override
    def update_note(self, *args: Any, **kwargs: Any) -> None:
        self.notes.append("update")


class GoodBackend(BaseBackend):
    name = "good"

    def __init__(self) -> None:
        self.instance: object | None = None
        self.notes: list[str] = []

    @override
    def connect(self) -> None:
        self.instance = object()

    @override
    def disconnect(self) -> None:
        self.instance = None

    @property
    def is_connected(self) -> bool:
        return self.instance is not None

    @override
    def version(self) -> str:
        return "good 1"

    def get_instance(self) -> object:
        return self.instance

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        return (_RecordingNotes(self.notes),)


class _GoodTaskBase(BaseTask):
    backend = "good"
    task_type = "qubit"
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {"t1": OutputParameterSpec()}

    @override
    def resolve_inputs(self, backend: BaseBackend, qid: str) -> None:
        pass

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        return RunResult(raw_result=2.0)

    @override
    def postprocess(
        self, backend: BaseBackend, qid: str, run_result: RunResult
    ) -> PostProcessResult:
        self.output_parameters["t1"].value = run_result.raw_result
        return PostProcessResult(output_parameters=self.output_parameters)


def connected(backend: BaseBackend) -> BaseBackend:
    backend.connect()
    return backend


def test_valid_spec_passes() -> None:
    assert_valid_plugin_spec(
        _spec(backends=(BackendSpec(name="my_lab", adapter="my_lab.backend:Backend"),))
    )


def test_spec_check_rejects_another_type() -> None:
    with pytest.raises(AssertionError, match="Expected a PluginSpec, got dict"):
        assert_valid_plugin_spec({"id": "my-lab"})  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize("version", ["2.0.0", "1.99.0"])
def test_spec_check_rejects_an_sdk_api_version_the_installed_sdk_cannot_honor(
    version: str,
) -> None:
    with pytest.raises(AssertionError, match=f"requires qdash-plugin-sdk API {version}"):
        assert_valid_plugin_spec(_spec(sdk_api_version=version))


def test_spec_check_rejects_an_incompatible_manifest() -> None:
    manifest = BackendManifest(name="my_lab", sdk_api_version="2.0.0")
    spec = _spec(backends=(BackendSpec(name="my_lab", adapter="a.b:C", manifest=manifest),))

    with pytest.raises(AssertionError, match="backend 'my_lab' manifest requires"):
        assert_valid_plugin_spec(spec)


def test_spec_check_reruns_the_constructor_checks() -> None:
    backend = BackendSpec(name="my_lab", adapter="my_lab.backend:Backend")
    spec = _spec(backends=(backend,))
    # A spec changed after construction skips __post_init__; the kit catches it.
    object.__setattr__(spec, "backends", (backend, backend))

    with pytest.raises(AssertionError, match="contributes backend 'my_lab' more than once"):
        assert_valid_plugin_spec(spec)


def test_spec_check_reruns_the_knowledge_constructor_checks() -> None:
    knowledge = KnowledgeSpec(name="lab-tasks", root="my_lab.knowledge")
    object.__setattr__(knowledge, "priority", "high")

    with pytest.raises(AssertionError, match=r"knowledge set 'lab-tasks' is invalid: .*priority"):
        assert_valid_plugin_spec(_spec(knowledge=(knowledge,)))


def test_reference_check_imports_every_target(kit_lab: Path) -> None:
    PLUGIN = kit_lab_attr("plugin", "PLUGIN")

    assert_valid_plugin_spec(PLUGIN, check_references=True)
    broken = dataclasses.replace(
        PLUGIN, backends=(BackendSpec(name="kit_lab", adapter="kit_lab.backend:Missing"),)
    )
    with pytest.raises(AssertionError, match="names a missing attribute 'Missing'"):
        assert_valid_plugin_spec(broken, check_references=True)
    unknown = dataclasses.replace(PLUGIN, tasks=(TaskSpec(backend="qubex", modules=("nope",)),))
    with pytest.raises(AssertionError, match="task module 'nope' cannot be imported"):
        assert_valid_plugin_spec(unknown, check_references=True)


def test_isolation_returns_the_entry_point_module(kit_lab: Path) -> None:
    module = assert_plugin_entry_point_isolation("kit_lab.plugin:PLUGIN")

    assert module is sys.modules["kit_lab.plugin"]


def test_isolation_names_where_a_forbidden_package_was_imported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_package(tmp_path, "heavy_sdk", {"__init__.py": ""})
    write_package(tmp_path, "leaky", {"__init__.py": "", "plugin.py": "import heavy_sdk\n"})
    monkeypatch.syspath_prepend(str(tmp_path))
    with isolated_task_registry("leaky", "heavy_sdk"):
        assert_plugin_entry_point_isolation("leaky.plugin")

    with pytest.raises(AssertionError) as excinfo:
        assert_plugin_entry_point_isolation("leaky.plugin", extra_forbidden_prefixes=("heavy_sdk",))

    message = str(excinfo.value)
    assert "heavy_sdk (first imported at" in message
    assert f"{tmp_path / 'leaky' / 'plugin.py'}:1" in message


def test_isolation_forbids_server_packages_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A stand-in for Prefect, visible only to the probe's fresh interpreter, which fails first.
    write_package(tmp_path, "prefect", {"__init__.py": "", "flows.py": ""})
    write_package(tmp_path, "eager", {"__init__.py": "", "plugin.py": "import prefect.flows\n"})
    monkeypatch.syspath_prepend(str(tmp_path))

    with pytest.raises(AssertionError, match=r"(?s)must not import.*    prefect \(first"):
        assert_plugin_entry_point_isolation("eager.plugin")


def test_isolation_reports_an_import_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_package(tmp_path, "broken", {"__init__.py": "", "plugin.py": "import not_there\n"})
    monkeypatch.syspath_prepend(str(tmp_path))

    with pytest.raises(AssertionError, match=r"(?s)fresh interpreter failed.*not_there"):
        assert_plugin_entry_point_isolation("broken.plugin")


def test_isolation_checks_the_published_attribute(kit_lab: Path) -> None:
    with pytest.raises(AssertionError, match="has no 'SPEC'"):
        assert_plugin_entry_point_isolation("kit_lab.plugin:SPEC")
    with pytest.raises(AssertionError, match="Expected a PluginSpec, got type"):
        assert_plugin_entry_point_isolation("kit_lab.plugin:BackendSpec")


def test_conforming_backend_passes_and_is_left_disconnected() -> None:
    backend = GoodBackend()

    assert_backend_conforms(backend, expected_name="good")

    assert backend.notes == ["update"]
    assert not backend.is_connected


class FailingConnectBackend(GoodBackend):
    @override
    def connect(self) -> None:
        raise OSError("controller unreachable")


class FailingDisconnectBackend(GoodBackend):
    @override
    def disconnect(self) -> None:
        raise RuntimeError("cleanup failed")


class SingleDisconnectBackend(GoodBackend):
    @override
    def disconnect(self) -> None:
        if self.instance is None:
            raise RuntimeError("already released")
        super().disconnect()


@dataclasses.dataclass(frozen=True)
class _TasklessNotes(CalibrationNoteCapability):
    """Written for an SDK whose ``update_note`` took no ``task``."""

    @override
    def update_note(  # ty: ignore[incompatible-method-override]
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str | None = None,
        qid: str | None = None,
    ) -> None:
        pass


class TasklessNotesBackend(GoodBackend):
    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        return (_TasklessNotes(),)


class UnnamedBackend(GoodBackend):
    name = "base"


class FutureBackend(GoodBackend):
    sdk_api_version = "1.99.0"


@pytest.mark.parametrize(
    ("backend", "message"),
    [
        (FailingConnectBackend(), r"connect\(\) raised OSError\('controller unreachable'\)"),
        (FailingDisconnectBackend(), r" disconnect\(\) raised RuntimeError\('cleanup failed'\)"),
        (SingleDisconnectBackend(), r"a second disconnect\(\) raised RuntimeError"),
        (TasklessNotesBackend(), r"update_note\(\) raised TypeError.*task"),
        (UnnamedBackend(), "must set a class attribute 'name'"),
        (FutureBackend(), "requires qdash-plugin-sdk API 1.99.0"),
    ],
)
def test_backend_check_names_the_broken_contract(backend: BaseBackend, message: str) -> None:
    with pytest.raises(AssertionError, match=message):
        assert_backend_conforms(backend)


class SilentBackend(GoodBackend):
    def __init__(self) -> None:
        super().__init__()
        self.disconnects = 0

    @override
    def version(self) -> str:
        return ""

    @override
    def disconnect(self) -> None:
        self.disconnects += 1
        super().disconnect()


def test_failed_backend_check_disconnects_the_backend() -> None:
    backend = SilentBackend()

    with pytest.raises(AssertionError, match=r"version\(\) must return a non-empty string"):
        assert_backend_conforms(backend)

    assert backend.disconnects == 1
    assert not backend.is_connected


class BrokenDisconnectBackend(SilentBackend):
    @override
    def disconnect(self) -> None:
        raise RuntimeError("cleanup failed")


def test_failed_cleanup_does_not_mask_the_check_failure() -> None:
    with pytest.raises(AssertionError, match="non-empty string"):
        assert_backend_conforms(BrokenDisconnectBackend())


def test_backend_check_compares_the_declared_name() -> None:
    with pytest.raises(AssertionError, match="is registered as backend 'other'"):
        assert_backend_conforms(GoodBackend(), expected_name="other")


def test_conforming_task_runs_its_lifecycle() -> None:
    class GoodTask(_GoodTaskBase):
        name = "GoodTask"

    assert assert_task_conforms(GoodTask) is None
    post = assert_task_conforms(GoodTask, backend=connected(GoodBackend()))

    assert post is not None
    assert post.output_parameters["t1"].value == 2.0


def test_task_check_rejects_an_unknown_task_type() -> None:
    class OddTask(_GoodTaskBase):
        name = "OddTask"
        task_type = "qubits"

    with pytest.raises(AssertionError, match="task_type 'qubits' is not one of"):
        assert_task_conforms(OddTask)


def test_task_check_rejects_a_wrong_postprocess_result() -> None:
    class WrongResultTask(_GoodTaskBase):
        name = "WrongResultTask"

        @override
        def postprocess(  # ty: ignore[incompatible-method-override]
            self, backend: BaseBackend, qid: str, run_result: RunResult
        ) -> dict[str, float]:
            return {"t1": 1.0}

    with pytest.raises(AssertionError, match="postprocess\\(\\) returned dict"):
        assert_task_conforms(WrongResultTask, backend=connected(GoodBackend()))


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8


class PlotlyLike:
    def write_json(self, path: str) -> None: ...

    def write_image(self, path: str) -> None: ...


class SavefigLike:
    def savefig(self, path: str, **kwargs: Any) -> None: ...


def run_with_figures(figures: list[object]) -> PostProcessResult | None:
    class FigureTask(_GoodTaskBase):
        name = "FigureTask"

        @override
        def postprocess(
            self, backend: BaseBackend, qid: str, run_result: RunResult
        ) -> PostProcessResult:
            return PostProcessResult(output_parameters={}, figures=figures)

    return assert_task_conforms(FigureTask, backend=connected(GoodBackend()))


@pytest.mark.parametrize(
    "figure",
    [
        pytest.param(PlotlyLike(), id="plotly"),
        pytest.param(FigureArtifact(png_bytes=PNG), id="figure-artifact-png"),
        pytest.param(
            FigureArtifact(plotly_json={"data": [], "layout": {}}, role="raw"),
            id="figure-artifact-plotly-json",
        ),
        pytest.param(
            FigureArtifact.from_svg('<svg xmlns="http://www.w3.org/2000/svg"/>', role="raw"),
            id="figure-artifact-svg",
        ),
        pytest.param(
            FigureArtifact.from_image(b"RIFF\x00\x00\x00\x00WEBPVP8 ", "webp"),
            id="figure-artifact-webp",
        ),
        pytest.param(
            FigureArtifact.from_image(b"\xff\xd8\xff\xe0jfif", "jpeg"),
            id="figure-artifact-jpeg",
        ),
        pytest.param(FigureArtifact.from_image(PNG, "png"), id="figure-artifact-png-image"),
        pytest.param({"data": [], "layout": {}}, id="plotly-json-mapping"),
        pytest.param(PNG, id="png-bytes"),
        pytest.param(bytearray(PNG), id="png-bytearray"),
        pytest.param(SavefigLike(), id="savefig"),
    ],
)
def test_task_check_accepts_every_figure_qdash_saves(figure: object) -> None:
    post = run_with_figures([figure])

    assert post is not None
    assert post.figures == [figure]


@pytest.mark.parametrize(
    ("figure", "message"),
    [
        pytest.param(1, "figure 0 is a int, which QDash cannot save", id="int"),
        pytest.param("fig.png", "figure 0 is a str", id="str"),
        pytest.param(None, "figure 0 is a NoneType", id="none"),
        pytest.param(object(), "figure 0 is a object", id="object"),
        pytest.param(b"GIF89a", "figure 0 is bytes but not PNG data", id="non-png-bytes"),
        pytest.param(PlotlyLike.write_json, "figure 0 is a function", id="half-plotly"),
    ],
)
def test_task_check_rejects_figures_qdash_cannot_save(figure: object, message: str) -> None:
    with pytest.raises(AssertionError, match=message):
        run_with_figures([figure])


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        pytest.param(
            "image_bytes",
            b"GIF89a",
            "figure 0 is a FigureArtifact that has image data that is not SVG",
            id="bytes",
        ),
        pytest.param("image_format", "gif", "unsupported image format 'gif'", id="format"),
        pytest.param("png_bytes", PNG, "both png_bytes and image_bytes", id="both"),
    ],
)
def test_task_check_rejects_a_figure_artifact_changed_after_construction(
    field: str, value: object, message: str
) -> None:
    artifact = FigureArtifact.from_svg("<svg/>")
    object.__setattr__(artifact, field, value)

    with pytest.raises(AssertionError, match=message):
        run_with_figures([artifact])


@dataclasses.dataclass(frozen=True)
class ArtifactLike:
    png_bytes: bytes | None = None
    plotly_json: dict[str, Any] | None = None


def test_task_check_rejects_an_object_only_shaped_like_a_figure_artifact() -> None:
    # QDash dispatches on the FigureArtifact type, so a look-alike is not saved.
    with pytest.raises(AssertionError, match="figure 1 is a ArtifactLike, which QDash cannot"):
        run_with_figures([PNG, ArtifactLike(png_bytes=PNG)])


def test_task_check_reports_a_rejected_result() -> None:
    class RejectingTask(_GoodTaskBase):
        name = "RejectingTask"

        @override
        def postprocess(
            self, backend: BaseBackend, qid: str, run_result: RunResult
        ) -> PostProcessResult:
            return PostProcessResult(output_parameters={}, validation_error="no signal")

    with pytest.raises(AssertionError, match="rejected its result on qid '3': no signal"):
        assert_task_conforms(RejectingTask, backend=connected(GoodBackend()), qid="3")


def test_task_check_rejects_a_backend_that_does_not_persist_the_task() -> None:
    class ForeignTask(_GoodTaskBase):
        name = "ForeignTask"
        backend = "elsewhere"

    with pytest.raises(AssertionError, match="whose results backend 'good' does not persist"):
        assert_task_conforms(ForeignTask, backend=connected(GoodBackend()))


def test_manifest_check(tmp_path: Path) -> None:
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "templates.json").write_text("[]", encoding="utf-8")
    assert_manifest_conforms(
        BackendManifest(
            name="my_lab",
            sdk_api_version="1.0.0",
            flow_templates_dir_resolver=lambda: templates,
            capabilities=(ConfigTreeSpec(root_resolver=lambda: tmp_path),),
        ),
        expected_name="my_lab",
    )

    with pytest.raises(AssertionError, match="expected to describe backend 'other'"):
        assert_manifest_conforms(BackendManifest(name="my_lab"), expected_name="other")
    with pytest.raises(AssertionError, match=r"requires qdash-plugin-sdk API 2\.0\.0"):
        assert_manifest_conforms(BackendManifest(name="my_lab", sdk_api_version="2.0.0"))
    with pytest.raises(AssertionError, match=r"holds no templates\.json"):
        assert_manifest_conforms(
            BackendManifest(name="my_lab", flow_templates_dir_resolver=lambda: tmp_path)
        )
    with pytest.raises(AssertionError, match="not an existing file"):
        assert_manifest_conforms(
            BackendManifest(
                name="my_lab",
                bundled_task_module="my_lab.tasks",
                bundled_task_catalog_resolver=lambda: tmp_path / "missing.json",
            )
        )


def test_run_plugin_conformance_reports_what_it_checked(kit_lab: Path) -> None:
    KitBackend = kit_lab_attr("backend", "KitBackend")
    PLUGIN = kit_lab_attr("plugin", "PLUGIN")

    report = run_plugin_conformance(
        PLUGIN,
        entry_point="kit_lab.plugin:PLUGIN",
        backend_factories={"kit_lab": KitBackend},
        check_references=True,
    )

    assert report == ConformanceReport(
        plugin_id="kit-lab",
        entry_point_checked=True,
        manifests=(),
        backends=("kit_lab",),
        tasks=(("kit_lab", "KitTask"),),
    )


def test_conformance_report_defaults_the_fields_added_later() -> None:
    report = ConformanceReport("my-lab", False, (), (), ())

    assert (report.knowledge, report.catalog_tasks) == ((), ())


def test_run_plugin_conformance_checks_generated_tasks_catalogs_and_knowledge(
    catalog_lab: Path,
) -> None:
    report = run_plugin_conformance(
        catalog_lab_attr("plugin", "PLUGIN"),
        entry_point="catalog_lab.plugin:PLUGIN",
        backend_factories={"catalog_lab": catalog_lab_attr("backend", "CatalogBackend")},
        check_references=True,
    )

    assert report == ConformanceReport(
        plugin_id="catalog-lab",
        entry_point_checked=True,
        manifests=(),
        backends=("catalog_lab",),
        tasks=(("catalog_lab", "CheckCatalog"), ("catalog_lab", "Generated")),
        knowledge=("catalog-lab-tasks",),
        catalog_tasks=(("catalog_lab", "CheckCatalog"), ("catalog_lab", "Generated")),
    )


@pytest.mark.parametrize(
    ("catalog", "message"),
    [
        ("PARTIAL", r"leaves out \['Generated'\]; the QDash task catalog lists only"),
        ("EXTRA", r"lists \['Ghost'\], which no task module defines"),
    ],
)
def test_run_plugin_conformance_requires_the_catalog_to_list_the_defined_tasks(
    catalog_lab: Path, catalog: str, message: str
) -> None:
    plugin = catalog_lab_attr("plugin", "PLUGIN")
    [backend] = plugin.backends
    spec = dataclasses.replace(
        plugin,
        backends=(dataclasses.replace(backend, task_catalog=f"catalog_lab.catalog:{catalog}"),),
    )

    with pytest.raises(AssertionError, match=message):
        run_plugin_conformance(
            spec, backend_factories={"catalog_lab": catalog_lab_attr("backend", "CatalogBackend")}
        )


def test_run_plugin_conformance_checks_the_planner_the_manifest_declares(kit_lab: Path) -> None:
    plugin = kit_lab_attr("plugin", "PLUGIN")
    [backend] = plugin.backends

    def check(declared: str) -> ConformanceReport:
        manifest = BackendManifest(name="kit_lab", default_two_qubit_planner=declared)
        spec = dataclasses.replace(
            plugin, backends=(dataclasses.replace(backend, manifest=manifest),)
        )
        return run_plugin_conformance(
            spec, backend_factories={"kit_lab": kit_lab_attr("backend", "KitBackend")}
        )

    with pytest.raises(AssertionError, match=r"declares .* 'lab-cr', but .* is 'identity'"):
        check("lab-cr")
    assert check("identity").manifests == ("kit_lab",)


def test_run_plugin_conformance_rejects_an_unknown_factory(kit_lab: Path) -> None:
    PLUGIN = kit_lab_attr("plugin", "PLUGIN")

    with pytest.raises(AssertionError, match="has no backend or tasks for backend 'other'"):
        run_plugin_conformance(PLUGIN, backend_factories={"other": GoodBackend})


def test_run_plugin_conformance_rejects_task_modules_without_tasks(kit_lab: Path) -> None:
    KitBackend = kit_lab_attr("backend", "KitBackend")

    spec = _spec(
        backends=(
            BackendSpec(
                name="kit_lab",
                adapter="kit_lab.backend:KitBackend",
                task_modules=("kit_lab.backend",),
            ),
        )
    )

    with pytest.raises(AssertionError, match="define no task for backend 'kit_lab'"):
        run_plugin_conformance(spec, backend_factories={"kit_lab": KitBackend})


def test_run_plugin_conformance_checks_the_entry_point_publishes_the_spec(kit_lab: Path) -> None:
    with pytest.raises(AssertionError, match="does not publish plugin 'my-lab'"):
        run_plugin_conformance(_spec(), entry_point="kit_lab.plugin:PLUGIN")


def test_run_plugin_conformance_rejects_two_tasks_with_one_name(kit_lab: Path) -> None:
    path = kit_lab / "kit_lab" / "tasks.py"
    source = path.read_text(encoding="utf-8")
    path.write_text(source + "\n\n" + source.replace("KitTask(", "OtherKitTask("), encoding="utf-8")
    plugin = kit_lab_attr("plugin", "PLUGIN")
    KitBackend = kit_lab_attr("backend", "KitBackend")

    with pytest.raises(AssertionError, match=r"defines task 'KitTask' .* more than once"):
        run_plugin_conformance(plugin, backend_factories={"kit_lab": KitBackend})


def test_isolated_task_registry_forgets_modules(kit_lab: Path) -> None:
    with isolated_task_registry("kit_lab.tasks"):
        importlib.import_module("kit_lab.tasks")

    assert "kit_lab.tasks" not in sys.modules


def import_tasks_then_fail() -> None:
    with isolated_task_registry("kit_lab.tasks"):
        importlib.import_module("kit_lab.tasks")
        raise RuntimeError("boom")


def test_isolated_task_registry_reimports_a_submodule_of_a_kept_package(kit_lab: Path) -> None:
    package = importlib.import_module("kit_lab")
    modules = []
    for _ in range(2):
        with isolated_task_registry("kit_lab.tasks"):
            from kit_lab import tasks  # ty: ignore[import-not-found]

            modules.append(tasks)
        assert not hasattr(package, "tasks")

    with pytest.raises(RuntimeError, match="boom"):
        import_tasks_then_fail()
    assert not hasattr(package, "tasks")

    with isolated_task_registry("kit_lab.tasks"):
        from kit_lab import tasks  # ty: ignore[import-not-found]

        assert tasks is not modules[0]
    assert modules[0] is not modules[1]

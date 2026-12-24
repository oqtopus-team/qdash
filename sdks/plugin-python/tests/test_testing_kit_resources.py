"""The conformance kit checks the data a plugin ships: task knowledge, declared task catalogs,
and topology templates, as QDash reads them."""

from __future__ import annotations

import json
import os
import sys
import textwrap
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, NoReturn

import pytest
from typing_extensions import override

from qdash.plugin_sdk import (
    BackendManifest,
    BackendSpec,
    BaseBackend,
    BaseTask,
    KnowledgeSpec,
    OutputParameterSpec,
    PluginSpec,
    PostProcessResult,
    PreProcessResult,
    RunResult,
    TaskCatalogEntry,
    TaskSpec,
    build_plugin_task_catalog,
)
from qdash.plugin_sdk.testing import (
    assert_knowledge_conforms,
    assert_manifest_conforms,
    assert_task_catalog_conforms,
    assert_valid_plugin_spec,
    isolated_task_registry,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

TASK_MD = """\
# CheckLab

Measures something.

## Expected plot

A dip.
"""

TOPOLOGY = """\
id: {id}
name: Two qubits
grid_size: 2
num_qubits: 2
qubits:
  0: {{row: 0, col: 0}}
  1: {{row: 0, col: 1}}
couplings: [[0, 1]]
muxes: {{0: [0, 1]}}
"""


@pytest.fixture
def lab_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """``lab_data``: a package with a Markdown knowledge tree and the module ``lab_data.refs``."""
    package = tmp_path / "lab_data"
    task_dir = package / "knowledge" / "one_qubit" / "CheckLab"
    task_dir.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (task_dir / "task.md").write_text(TASK_MD, encoding="utf-8")
    (package / "empty").mkdir()
    (package / "catalog.json").write_text(
        json.dumps(
            {
                "version": 1,
                "backends": {"lab": [{"name": "CheckLab", "class_name": "C", "file_path": ""}]},
            }
        ),
        encoding="utf-8",
    )
    (package / "refs.py").write_text(
        textwrap.dedent(
            """
            from pathlib import Path

            HERE = Path(__file__).parent
            KNOWLEDGE = HERE / "knowledge"
            MISSING = HERE / "missing"
            EMPTY = HERE / "empty"
            NUMBER = 3
            CATALOG_FILE = "catalog.json"
            MISSING_FILE = "missing.json"


            def knowledge():
                return KNOWLEDGE


            def nothing():
                return None


            def broken():
                raise RuntimeError("no knowledge here")
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    with isolated_task_registry("lab_data"):
        yield package


def explode() -> NoReturn:
    raise RuntimeError("boom")


def knowledge(root: str) -> KnowledgeSpec:
    return KnowledgeSpec(name="lab-tasks", root=root)


@pytest.mark.usefixtures("lab_data")
@pytest.mark.parametrize(
    "root", ["lab_data.knowledge", "lab_data.refs:KNOWLEDGE", "lab_data.refs:knowledge"]
)
def test_knowledge_check_resolves_a_package_path_or_a_reference(root: str) -> None:
    resolved = assert_knowledge_conforms(knowledge(root))

    assert resolved is not None
    assert resolved.name == "knowledge"


def test_knowledge_check_accepts_a_task_directory_without_a_category(tmp_path: Path) -> None:
    (tmp_path / "CheckLab").mkdir()
    (tmp_path / "CheckLab" / "index.md").write_text(TASK_MD, encoding="utf-8")
    module = type(sys)("flat_knowledge")
    module.__dict__.update(ROOT=tmp_path)
    sys.modules["flat_knowledge"] = module
    try:
        assert assert_knowledge_conforms(knowledge("flat_knowledge:ROOT")) == tmp_path
    finally:
        del sys.modules["flat_knowledge"]


def test_knowledge_check_accepts_a_task_knowledge_json(lab_data: Path) -> None:
    (lab_data / "empty" / "task-knowledge.json").write_text("{}", encoding="utf-8")

    assert assert_knowledge_conforms(knowledge("lab_data.refs:EMPTY")) == lab_data / "empty"


@pytest.mark.usefixtures("lab_data")
def test_knowledge_check_accepts_a_resolver_that_returns_none() -> None:
    assert assert_knowledge_conforms(knowledge("lab_data.refs:nothing")) is None


@pytest.mark.usefixtures("lab_data")
@pytest.mark.parametrize(
    ("root", "message"),
    [
        pytest.param("lab_data.refs:MISSING", r"root .*missing does not exist", id="missing-dir"),
        pytest.param(
            "lab_data.refs:EMPTY",
            "holds neither task-knowledge.json nor a <TaskName>/task.md",
            id="empty-dir",
        ),
        pytest.param("lab_data.nowhere", "root package 'lab_data.nowhere' cannot be found"),
        pytest.param("lab_data.refs", "is a module, not a package directory", id="module"),
        pytest.param("lab_data.refs:NUMBER", "gave int, not a path", id="not-a-path"),
        pytest.param("lab_data.refs:broken", "raised RuntimeError", id="resolver-raises"),
        pytest.param("lab_data.refs:Gone", "names a missing attribute 'Gone'", id="no-attr"),
    ],
)
def test_knowledge_check_names_why_qdash_cannot_read_the_root(root: str, message: str) -> None:
    with pytest.raises(AssertionError, match=message):
        assert_knowledge_conforms(knowledge(root))


def test_knowledge_check_rejects_a_malformed_json_file(lab_data: Path) -> None:
    (lab_data / "empty" / "task-knowledge.json").write_text("{", encoding="utf-8")

    with pytest.raises(AssertionError, match="is not readable UTF-8 JSON"):
        assert_knowledge_conforms(knowledge("lab_data.refs:EMPTY"))


def test_knowledge_check_accepts_a_versioned_task_knowledge_json(lab_data: Path) -> None:
    document = {"schema_version": 1, "tasks": {"CheckLab": {"name": "CheckLab", "extra": 1}}}
    (lab_data / "empty" / "task-knowledge.json").write_text(json.dumps(document), "utf-8")

    assert assert_knowledge_conforms(knowledge("lab_data.refs:EMPTY")) == lab_data / "empty"


@pytest.mark.usefixtures("lab_data")
@pytest.mark.parametrize(
    ("document", "message"),
    [
        pytest.param([], "must contain a JSON object, not list", id="list"),
        pytest.param(
            {"schema_version": 2, "tasks": {}}, "unsupported schema_version 2", id="version"
        ),
        pytest.param({"tasks": {}}, "unsupported schema_version None", id="no-version"),
        pytest.param({"schema_version": 1, "tasks": []}, "tasks must be a JSON object", id="tasks"),
        pytest.param({"CheckLab": []}, "entry 'CheckLab' must be a JSON object", id="entry"),
        pytest.param({"CheckLab": {}}, "entry 'CheckLab' needs a non-empty string 'name'"),
        pytest.param({"CheckLab": {"name": 3}}, "needs a non-empty string 'name'", id="name"),
    ],
)
def test_knowledge_check_rejects_a_task_knowledge_json_qdash_rejects(
    lab_data: Path, document: object, message: str
) -> None:
    (lab_data / "empty" / "task-knowledge.json").write_text(json.dumps(document), "utf-8")

    with pytest.raises(AssertionError, match=message):
        assert_knowledge_conforms(knowledge("lab_data.refs:EMPTY"))


def test_knowledge_check_reads_a_title_after_frontmatter(lab_data: Path) -> None:
    task_md = "---\ntype: qdash.calibration-task\nname: CheckLab\n---\n" + TASK_MD
    (lab_data / "knowledge" / "one_qubit" / "CheckLab" / "task.md").write_text(task_md, "utf-8")

    assert assert_knowledge_conforms(knowledge("lab_data.knowledge")) is not None


@pytest.mark.parametrize(
    ("content", "message"),
    [
        pytest.param(b"not a title\n", r"task Broken \(task\.md\) has no '# <TaskName>' title"),
        pytest.param(b"", "has no '# <TaskName>' title", id="empty"),
        pytest.param(b"#Broken\n\nText.\n", "has no '# <TaskName>' title", id="no-space"),
        pytest.param(b"#  \n\nText.\n", "has no '# <TaskName>' title", id="blank-title"),
        pytest.param(
            b"---\nname: Broken\n# Broken\n", "frontmatter without a closing", id="unclosed"
        ),
        pytest.param(b"# Broken\n\xff\xfe\n", "is not readable UTF-8 text", id="not-utf8"),
    ],
)
def test_knowledge_check_rejects_a_task_qdash_would_skip(
    lab_data: Path, content: bytes, message: str
) -> None:
    broken = lab_data / "knowledge" / "one_qubit" / "Broken"
    broken.mkdir()
    (broken / "task.md").write_bytes(content)

    with pytest.raises(AssertionError, match=message):
        assert_knowledge_conforms(knowledge("lab_data.knowledge"))


def test_knowledge_check_skips_the_directories_qdash_skips(lab_data: Path) -> None:
    for skipped in ("tests", ".drafts", "__pycache__"):
        broken = lab_data / "knowledge" / skipped / "Broken"
        broken.mkdir(parents=True)
        (broken / "task.md").write_text("not a title\n", encoding="utf-8")

    assert assert_knowledge_conforms(knowledge("lab_data.knowledge")) is not None


def _spec(**overrides: Any) -> PluginSpec:
    fields: dict[str, Any] = {
        "id": "my-lab",
        "name": "My Lab",
        "version": "0.1.0",
        "sdk_api_version": "1.0.0",
    }
    fields.update(overrides)
    return PluginSpec(**fields)


@pytest.mark.usefixtures("lab_data")
def test_reference_check_covers_knowledge_roots() -> None:
    assert_valid_plugin_spec(
        _spec(knowledge=(knowledge("lab_data.knowledge"),)), check_references=True
    )
    missing = _spec(knowledge=(knowledge("lab_data.refs:MISSING"),))

    # The root is resolved only when references are checked.
    assert_valid_plugin_spec(missing)
    with pytest.raises(AssertionError, match=r"Knowledge 'lab-tasks' root .* does not exist"):
        assert_valid_plugin_spec(missing, check_references=True)


# Only the catalog checks use the task, so it does not stay in BaseTask.registry.
with isolated_task_registry():

    class LabTask(BaseTask):
        name = "CheckLab"
        backend = "lab"
        task_type = "qubit"
        output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {"t1": OutputParameterSpec()}

        @override
        def preprocess(self, backend: BaseBackend, qid: str) -> PreProcessResult:
            return PreProcessResult()

        @override
        def run(self, backend: BaseBackend, qid: str) -> RunResult:
            return RunResult(raw_result=None)

        @override
        def postprocess(
            self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
        ) -> PostProcessResult:
            return PostProcessResult(output_parameters={})

        @override
        def batch_run(self, backend: BaseBackend, qids: list[str]) -> RunResult:
            raise NotImplementedError


@pytest.fixture
def catalogs(lab_data: Path) -> Iterator[Any]:
    """The module ``lab_catalogs``, whose attributes tests set to the catalog forms."""
    module = type(sys)("lab_catalogs")
    module.__file__ = str(lab_data / "refs.py")
    sys.modules["lab_catalogs"] = module
    try:
        yield module
    finally:
        del sys.modules["lab_catalogs"]


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("catalog.json", id="relative-path"),
        pytest.param(None, id="absolute-path"),
        pytest.param(build_plugin_task_catalog("lab", [LabTask]), id="document"),
        pytest.param([LabTask], id="task-classes"),
        pytest.param([TaskCatalogEntry(name="CheckLab", class_name="LabTask")], id="entries"),
        pytest.param(
            [{"name": "CheckLab", "class_name": "LabTask", "file_path": "", "extra": 1}],
            id="mappings-with-ignored-keys",
        ),
        pytest.param(lambda: [LabTask], id="callable"),
    ],
)
def test_catalog_check_resolves_every_catalog_form(
    catalogs: Any, lab_data: Path, value: object
) -> None:
    catalogs.CATALOG = lab_data / "catalog.json" if value is None else value

    assert assert_task_catalog_conforms("lab_catalogs:CATALOG", backend="lab") == ("CheckLab",)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        pytest.param("missing.json", "missing.json is not readable UTF-8 JSON", id="no-file"),
        pytest.param({"version": 2, "backends": {}}, "version 2 is not 1", id="version"),
        pytest.param({"version": 1, "backends": []}, "backends must map names", id="shape"),
        pytest.param(
            {"version": 1, "backends": {"other": []}},
            "does not list backend 'lab'",
            id="other-backend",
        ),
        pytest.param([{"name": "CheckLab", "class_name": "C"}], "lacks 'file_path'", id="path"),
        pytest.param(
            [{"name": "", "class_name": "C", "file_path": ""}], "is malformed", id="invalid"
        ),
        pytest.param([3], "catalog task is int, not a task object", id="not-a-task"),
        pytest.param(3, "catalog is int, not a path, catalog document", id="not-a-catalog"),
        pytest.param(explode, "raised RuntimeError", id="callable-raises"),
    ],
)
def test_catalog_check_names_why_the_api_would_skip_the_catalog(
    catalogs: Any, value: object, message: str
) -> None:
    catalogs.CATALOG = value

    with pytest.raises(AssertionError, match=message):
        assert_task_catalog_conforms("lab_catalogs:CATALOG", backend="lab")


def test_catalog_check_rejects_a_relative_path_without_a_module_file(catalogs: Any) -> None:
    del catalogs.__file__
    catalogs.CATALOG = "catalog.json"

    with pytest.raises(AssertionError, match="has no module directory to resolve against"):
        assert_task_catalog_conforms("lab_catalogs:CATALOG", backend="lab")


def test_reference_check_resolves_declared_task_catalogs(catalogs: Any) -> None:
    catalogs.GOOD = [LabTask]
    catalogs.BROKEN = {"version": 1, "backends": {}}
    backend = BackendSpec(
        name="lab", adapter="lab_data.refs:HERE", task_catalog="lab_catalogs:GOOD"
    )
    tasks = TaskSpec(backend="qubex", modules=("lab_data.refs",), catalog="lab_catalogs:BROKEN")

    assert_valid_plugin_spec(_spec(backends=(backend,)), check_references=True)
    with pytest.raises(AssertionError, match=r"backend 'qubex'.* does not list backend 'qubex'"):
        assert_valid_plugin_spec(_spec(backends=(backend,), tasks=(tasks,)), check_references=True)


def topologies_manifest(resolver: Any) -> BackendManifest:
    return BackendManifest(name="my_lab", topologies_dir_resolver=resolver)


def write_topology(directory: Path, topology_id: str, suffix: str = ".yaml") -> Path:
    path = directory / f"{topology_id}{suffix}"
    path.write_text(TOPOLOGY.format(id=topology_id), encoding="utf-8")
    return path


def test_manifest_check_accepts_a_topologies_directory(tmp_path: Path) -> None:
    write_topology(tmp_path, "lab-2q")
    write_topology(tmp_path, "lab-2q-alt", ".yml")
    (tmp_path / "README.md").write_text("not a topology", encoding="utf-8")

    assert_manifest_conforms(topologies_manifest(lambda: tmp_path))
    assert_manifest_conforms(topologies_manifest(lambda: None))


def test_manifest_check_accepts_a_symlink_inside_the_directory(tmp_path: Path) -> None:
    source = write_topology(tmp_path, "lab-2q")
    (tmp_path / "alias.yaml").symlink_to(source)

    assert_manifest_conforms(topologies_manifest(lambda: tmp_path))


@pytest.fixture
def topologies(tmp_path: Path) -> Path:
    directory = tmp_path / "topologies"
    directory.mkdir()
    write_topology(directory, "lab-2q")
    return directory


def test_manifest_check_rejects_a_topology_that_escapes_the_directory(
    tmp_path: Path, topologies: Path
) -> None:
    outside = write_topology(tmp_path, "outside")
    (topologies / "escape.yaml").symlink_to(outside)

    with pytest.raises(AssertionError, match=r"topology escape\.yaml resolves to .*, outside"):
        assert_manifest_conforms(topologies_manifest(lambda: topologies))


def test_manifest_check_rejects_a_dangling_topology_link(topologies: Path) -> None:
    (topologies / "dangling.yaml").symlink_to(topologies / "gone.yaml")

    with pytest.raises(AssertionError, match=r"topology dangling\.yaml cannot be resolved"):
        assert_manifest_conforms(topologies_manifest(lambda: topologies))


def test_manifest_check_rejects_a_topology_symlink_loop(topologies: Path) -> None:
    (topologies / "a.yaml").symlink_to(topologies / "b.yaml")
    (topologies / "b.yaml").symlink_to(topologies / "a.yaml")

    with pytest.raises(AssertionError, match=r"topology a\.yaml cannot be resolved"):
        assert_manifest_conforms(topologies_manifest(lambda: topologies))


def test_manifest_check_rejects_an_empty_or_unreadable_topology(topologies: Path) -> None:
    (topologies / "empty.yaml").write_text("  \n", encoding="utf-8")
    with pytest.raises(AssertionError, match=r"topology empty\.yaml is empty"):
        assert_manifest_conforms(topologies_manifest(lambda: topologies))

    (topologies / "empty.yaml").write_bytes(b"\xff\xfe")
    with pytest.raises(AssertionError, match=r"topology empty\.yaml is not readable UTF-8"):
        assert_manifest_conforms(topologies_manifest(lambda: topologies))


def test_manifest_check_rejects_a_topology_directory_entry(topologies: Path) -> None:
    (topologies / "nested.yaml").mkdir()

    with pytest.raises(AssertionError, match=r"topology nested\.yaml is not a file"):
        assert_manifest_conforms(topologies_manifest(lambda: topologies))


@pytest.mark.parametrize(
    ("resolver", "message"),
    [
        pytest.param(
            lambda: Path(os.devnull) / "missing", "not an existing directory", id="missing"
        ),
        pytest.param(lambda: "topologies", "returned 'topologies', not an existing", id="str"),
        pytest.param(explode, "topologies_dir_resolver raised RuntimeError", id="raises"),
    ],
)
def test_manifest_check_names_a_topologies_resolver_qdash_cannot_use(
    resolver: Any, message: str
) -> None:
    with pytest.raises(AssertionError, match=message):
        assert_manifest_conforms(topologies_manifest(resolver))


def test_manifest_check_rejects_a_topologies_directory_without_topologies(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match=r"holds no \*\.yaml or \*\.yml topology"):
        assert_manifest_conforms(topologies_manifest(lambda: tmp_path))

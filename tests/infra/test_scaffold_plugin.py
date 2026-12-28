"""`scripts/scaffold_plugin.py` generates a plugin that passes its own tests, Ruff, and ty.

The generated package is checked the way a plugin author would check it: its tests (the SDK
conformance kit among them) run in a fresh pytest process with only its `src/` added, and Ruff
and ty run with the configuration the scaffold writes into its `pyproject.toml`.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

import pytest

if TYPE_CHECKING:
    from types import ModuleType

pytestmark = pytest.mark.xdist_group("scaffold_plugin")

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts/scaffold_plugin.py"
BIN_DIR = Path(sys.executable).parent
# Variables the calling test run sets that must not leak into the generated plugin's run.
_INHERITED_PREFIXES = ("PYTEST_", "COV_CORE_", "COVERAGE_")


def _load_scaffold() -> ModuleType:
    name = "_qdash_scaffold_plugin"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    if spec is None or spec.loader is None:
        msg = f"cannot load {SCRIPT}"
        raise ImportError(msg)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


scaffold = _load_scaffold()


def _tool(name: str) -> str:
    path = BIN_DIR / name
    found = str(path) if path.is_file() else shutil.which(name)
    if found is None:
        pytest.fail(f"{name} is not installed next to {sys.executable} or on PATH")
    return found


def _run(command: list[str], cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if not k.startswith(_INHERITED_PREFIXES)}
    return subprocess.run(  # noqa: S603 - fixed tools on a generated tree
        command,
        cwd=cwd,
        env={**clean, "PYTHONDONTWRITEBYTECODE": "1", **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )


# The starter plugin is the scaffold's unedited output, so the two never drift apart.
EXAMPLE = REPO_ROOT / "examples/minimal-backend-plugin"
EXAMPLE_ARGS = ("--name", "minimal-lab")
REGENERATE_EXAMPLE = (
    "rm -rf examples/minimal-backend-plugin && uv run python scripts/scaffold_plugin.py "
    f"{' '.join(EXAMPLE_ARGS)} --output examples/minimal-backend-plugin --force"
)
# Files a local run of the example's tests, Ruff, or an editable install leaves behind.
_LOCAL_ARTIFACTS = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".venv", "build"})


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


# Ruff's layout of the generated code must not depend on how long the names are, so every
# check runs on the shortest names, typical ones, and the longest the scaffold accepts, with
# and without the calibration note.
LONGEST_SLUG = "q" * 32
LONGEST = ["--name", LONGEST_SLUG, "--backend-name", "b" * 32, "--vendor", "V" * 40]
NOTE = "--with-calibration-note"
NAME_CASES = [
    pytest.param(["--name", "scaffold-lab"], id="standard"),
    pytest.param(["--name", "a"], id="short"),
    pytest.param(["--name", "quantum-control-laboratory"], id="long"),
    pytest.param(LONGEST, id="longest"),
    pytest.param(["--name", "scaffold-lab", NOTE], id="standard-note"),
    pytest.param(["--name", "a", NOTE], id="short-note"),
    pytest.param([*LONGEST, NOTE], id="longest-note"),
]
# The generated suite's size; the calibration note adds one test.
GENERATED_TESTS = 11


class Generated(NamedTuple):
    path: Path
    with_calibration_note: bool


@pytest.fixture(scope="module", params=NAME_CASES)
def any_generated(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Generated:
    """Generate a plugin through the command line, as `mise run scaffold-plugin` does."""
    argv = [str(arg) for arg in request.param]
    output = tmp_path_factory.mktemp("scaffold") / "plugin"
    result = _run([sys.executable, str(SCRIPT), *argv, "--output", str(output)], cwd=REPO_ROOT)
    assert result.returncode == 0, result.stderr
    assert "Generated qdash-" in result.stdout
    return Generated(output, NOTE in argv)


@pytest.fixture(scope="module")
def generated(tmp_path_factory: pytest.TempPathFactory) -> Path:
    output = tmp_path_factory.mktemp("scaffold") / "qdash-scaffold-lab"
    assert scaffold.main(["--name", "scaffold-lab", "--output", str(output)]) == 0
    return output


def test_names_derive_from_the_slug() -> None:
    names = scaffold.plugin_names("qdash-my-lab")

    assert names.slug == "my-lab"
    assert names.distribution == "qdash-my-lab"
    assert names.package == "qdash_my_lab"
    assert names.plugin_id == "my-lab"
    assert names.backend_name == "my_lab"
    assert names.class_prefix == "MyLab"
    assert names.vendor == "My Lab"
    assert scaffold.plugin_names("my-lab") == names


def test_backend_name_and_vendor_can_be_set() -> None:
    names = scaffold.plugin_names("acme-q2", vendor="Acme Q2 (Rev. B)", backend_name="acme")

    assert (names.backend_name, names.vendor, names.class_prefix) == (
        "acme",
        "Acme Q2 (Rev. B)",
        "AcmeQ2",
    )


@pytest.mark.parametrize(
    "name",
    [
        "",
        "My-Lab",
        "my_lab",
        "1lab",
        "my--lab",
        "my-lab-",
        "../lab",
        "a/b",
        "class",
        "qdash-1x",
        LONGEST_SLUG + "q",
    ],
)
def test_invalid_names_are_refused(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "out"

    assert scaffold.main(["--name", name, "--output", str(output)]) == 2

    assert "Invalid plugin name" in capsys.readouterr().err
    assert not output.exists()


@pytest.mark.parametrize(
    ("option", "value", "message"),
    [
        ("--backend-name", "My-Lab", "Invalid backend name"),
        ("--backend-name", "class", "Invalid backend name"),
        ("--backend-name", "b" * 33, "Invalid backend name"),
        ("--vendor", "V" * 41, "Invalid vendor"),
        ("--vendor", 'Lab "X"', "Invalid vendor"),
    ],
)
def test_invalid_options_are_refused(
    option: str, value: str, message: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["--name", "my-lab", "--output", str(tmp_path / "out"), option, value]

    assert scaffold.main(argv) == 2
    assert message in capsys.readouterr().err


def test_a_non_empty_output_needs_force(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    output = tmp_path / "out"
    output.mkdir()
    (output / "keep.txt").write_text("mine\n")
    argv = ["--name", "my-lab", "--output", str(output)]

    assert scaffold.main(argv) == 2
    assert "not empty" in capsys.readouterr().err
    assert [path.name for path in output.iterdir()] == ["keep.txt"]

    assert scaffold.main([*argv, "--force"]) == 0
    assert (output / "src/qdash_my_lab/plugin.py").is_file()
    assert (output / "keep.txt").read_text() == "mine\n"


def test_an_output_file_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    output = tmp_path / "out"
    output.write_text("")

    assert scaffold.main(["--name", "my-lab", "--output", str(output)]) == 2
    assert "not a directory" in capsys.readouterr().err


def test_output_is_deterministic(tmp_path: Path) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    scaffold.scaffold_plugin("my-lab", first)
    scaffold.scaffold_plugin("my-lab", second)

    assert _snapshot(first) == _snapshot(second)


def test_the_example_plugin_is_the_unedited_scaffold_output() -> None:
    expected = {
        path: content.encode("utf-8")
        for path, content in scaffold.render_files(scaffold.plugin_names("minimal-lab")).items()
    }
    actual = {
        path.relative_to(EXAMPLE).as_posix(): path.read_bytes()
        for path in sorted(EXAMPLE.rglob("*"))
        if path.is_file()
        and not any(
            part in _LOCAL_ARTIFACTS or part.endswith(".egg-info")
            for part in path.relative_to(EXAMPLE).parts
        )
    }

    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    changed = sorted(path for path in set(expected) & set(actual) if expected[path] != actual[path])
    assert not (missing or extra or changed), (
        "examples/minimal-backend-plugin/ must be the unedited output of "
        f"scripts/scaffold_plugin.py; change the templates instead and regenerate it with:\n"
        f"  {REGENERATE_EXAMPLE}\n"
        f"missing: {missing}\nextra: {extra}\nchanged: {changed}"
    )


def test_layout_and_entry_point(generated: Path) -> None:
    files = set(_snapshot(generated))
    package = "src/qdash_scaffold_lab"

    assert files == {
        "README.md",
        "pyproject.toml",
        f"{package}/__init__.py",
        f"{package}/manifest.py",
        f"{package}/plugin.py",
        f"{package}/backend/__init__.py",
        f"{package}/backend/adapter.py",
        f"{package}/backend/config.py",
        f"{package}/backend/experiment.py",
        f"{package}/backend/mock.py",
        f"{package}/backend/runtime.py",
        f"{package}/backend/session.py",
        f"{package}/tasks/__init__.py",
        f"{package}/tasks/base.py",
        f"{package}/tasks/params.py",
        f"{package}/tasks/registry.py",
        f"{package}/tasks/one_qubit_coarse/__init__.py",
        f"{package}/tasks/one_qubit_coarse/check_t1.py",
        f"{package}/templates/scaffold_lab_calibration.py",
        f"{package}/templates/templates.json",
        "tests/test_plugin_conformance.py",
    }
    pyproject = (generated / "pyproject.toml").read_text()
    assert 'scaffold-lab = "qdash_scaffold_lab.plugin:PLUGIN"' in pyproject
    assert "\nworker = []\n" in pyproject
    plugin = (generated / package / "plugin.py").read_text()
    assert 'REQUIRED_SDK_API_VERSION: Final[str] = "1.3.0"' in plugin
    # The spec names the backend package, as every backend that ships with QDash does.
    assert 'adapter="qdash_scaffold_lab.backend:ScaffoldLabBackend"' in plugin
    backend_init = (generated / package / "backend/__init__.py").read_text()
    assert '"ScaffoldLabBackend"' in backend_init
    assert '"ScaffoldLabConfig"' in backend_init
    manifest = (generated / package / "manifest.py").read_text()
    assert "flow_templates_dir_resolver=flow_templates_dir" in manifest
    base = (generated / package / "tasks/base.py").read_text()
    # The base task keeps the SDK's default resolve_inputs and saves PreFitRawData.
    assert "def resolve_inputs" not in base
    assert "PreFitRawData(" in base
    check_t1 = (generated / package / "tasks/one_qubit_coarse/check_t1.py").read_text()
    assert "RawDataFile" not in check_t1
    assert "from qdash_scaffold_lab.tasks import params" in check_t1
    # Each task validates and builds its experiment request in `build_request`, and its own
    # explicit `run` runs that request through the session's one generic `run`.
    assert "def t1_experiment(" in check_t1
    build_request = (
        "    def build_request(\n"
        "        self,\n"
        "        config: ScaffoldLabConfig,\n"
        "        qid: str,\n"
        "    ) -> ExperimentRequest:\n"
    )
    assert build_request in check_t1
    assert build_request in base
    assert "    def run(self, backend: BaseBackend, qid: str) -> RunResult:" in check_t1
    assert "self.session(backend).run(request)" in check_t1
    assert "@abstractmethod" in base
    assert "    def run(" not in base
    session = (generated / package / "backend/session.py").read_text()
    assert "    def run(self, request: ExperimentRequest) -> ExperimentResult:" in session
    assert "measure_" not in session
    for path in files:
        source = (generated / path).read_text()
        assert "Acquisition" not in source, path
        assert "validate_run" not in source, path
    # The backend owns its parameter vocabulary; the SDK ships no parameter catalog.
    params = (generated / package / "tasks/params.py").read_text()
    assert 'qubit_frequency = ParameterDef(\n    name="qubit_frequency"' in params
    assert "from qdash.plugin_sdk import ParameterDef, Unit\n" in params


def test_runtime_names_the_worker_extra(generated: Path) -> None:
    runtime = (generated / "src/qdash_scaffold_lab/backend/runtime.py").read_text()

    assert "MISSING_VENDOR_SDK_MESSAGE" in runtime
    assert "`pip install 'qdash-scaffold-lab[worker]'`" in runtime
    assert "def build_runtime_runner(" in runtime


def test_importing_the_backend_does_not_load_the_runtime(generated: Path) -> None:
    probe = (
        "import sys, qdash_scaffold_lab.backend, qdash_scaffold_lab.tasks; "
        "assert 'qdash_scaffold_lab.backend.runtime' not in sys.modules"
    )
    result = _run([sys.executable, "-c", probe], cwd=generated, PYTHONPATH=str(generated / "src"))

    assert result.returncode == 0, result.stderr


def test_flow_templates_follow_the_backend_name() -> None:
    names = scaffold.plugin_names("my-lab", backend_name="acme")
    files = scaffold.render_files(names)

    [entry] = json.loads(files["src/qdash_my_lab/templates/templates.json"])
    assert entry["backend"] == "acme"
    assert entry["filename"] == "acme_calibration.py"
    assert entry["function_name"] == "acme_calibration"
    template = files["src/qdash_my_lab/templates/acme_calibration.py"]
    assert "def acme_calibration(" in template
    assert 'backend_name: str | None = "acme",' in template


def test_calibration_note_is_opt_in() -> None:
    names = scaffold.plugin_names("my-lab")
    default = scaffold.render_files(names)
    with_note = scaffold.render_files(names, with_calibration_note=True)

    assert set(default) == set(with_note)
    changed = {path for path in default if default[path] != with_note[path]}
    assert changed == {
        "README.md",
        "src/qdash_my_lab/backend/adapter.py",
        "src/qdash_my_lab/tasks/one_qubit_coarse/check_t1.py",
        "tests/test_plugin_conformance.py",
    }
    for path in changed:
        assert "{{" not in with_note[path]
        assert "{{" not in default[path]
    adapter = "src/qdash_my_lab/backend/adapter.py"
    assert "CalibrationNoteCapability" not in default[adapter]
    assert "def record_note(" not in default[adapter]
    assert "class MyLabCalibrationNotes(CalibrationNoteCapability):" in with_note[adapter]
    tests = "tests/test_plugin_conformance.py"
    assert "test_the_calibration_note_is_saved_per_execution" not in default[tests]
    assert "test_the_calibration_note_is_saved_per_execution" in with_note[tests]


def test_the_cli_writes_the_calibration_note(tmp_path: Path) -> None:
    output = tmp_path / "out"

    assert scaffold.main(["--name", "my-lab", "--output", str(output), NOTE]) == 0
    adapter = (output / "src/qdash_my_lab/backend/adapter.py").read_text()
    assert "CalibrationNoteCapability" in adapter


def test_every_template_renders_without_leftover_tokens() -> None:
    names = scaffold.plugin_names("my-lab")
    templates = [path for path in scaffold.TEMPLATE_DIR.rglob("*") if path.is_file()]

    assert templates
    assert all(path.name.endswith(".tmpl") for path in templates)
    for with_note in (False, True):
        for path, content in scaffold.render_files(names, with_calibration_note=with_note).items():
            assert "{{" not in path
            assert "{{" not in content, path


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ({"note": True}, "a\nin\nz\n"),
        ({"note": False}, "a\nout\nz\n"),
    ],
)
def test_sections_keep_lines_by_flag(flags: dict[str, bool], expected: str) -> None:
    text = "a\n{{#note}}\nin\n{{/note}}\n{{^note}}\nout\n{{/note}}\nz\n"

    assert scaffold.render_sections(text, flags) == expected


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("{{#other}}\n{{/other}}\n", "Unknown template flag"),
        ("{{#note}}\n", "Unclosed template section"),
        ("{{/note}}\n", "Unbalanced template section"),
    ],
)
def test_malformed_sections_are_refused(text: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        scaffold.render_sections(text, {"note": True})


def test_generated_tests_pass(any_generated: Generated) -> None:
    result = _run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-W", "error", "tests"],
        cwd=any_generated.path,
        PYTHONPATH=str(any_generated.path / "src"),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    expected = GENERATED_TESTS + int(any_generated.with_calibration_note)
    assert f"{expected} passed" in result.stdout


def test_generated_code_passes_ruff(any_generated: Generated) -> None:
    ruff = _tool("ruff")
    check = _run([ruff, "check", "--no-cache", "."], cwd=any_generated.path)
    assert check.returncode == 0, check.stdout + check.stderr
    formatted = _run([ruff, "format", "--check", "--no-cache", "."], cwd=any_generated.path)
    assert formatted.returncode == 0, formatted.stdout + formatted.stderr


def test_generated_code_passes_ty(any_generated: Generated) -> None:
    result = _run(
        [_tool("ty"), "check", "--python", sys.executable, "src", "tests"],
        cwd=any_generated.path,
    )

    assert result.returncode == 0, result.stdout + result.stderr

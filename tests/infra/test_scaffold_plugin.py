"""`scripts/scaffold_plugin.py` generates a plugin that passes its own tests, Ruff, and ty.

The generated package is checked the way a plugin author would check it: its tests (the SDK
conformance kit among them) run in a fresh pytest process with only its `src/` added, and Ruff
and ty run with the configuration the scaffold writes into its `pyproject.toml`.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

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


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


# Ruff's layout of the generated code must not depend on how long the names are, so every
# check runs on the shortest names, typical ones, and the longest the scaffold accepts.
LONGEST_SLUG = "q" * 32
NAME_CASES = [
    pytest.param(["--name", "scaffold-lab"], id="standard"),
    pytest.param(["--name", "a"], id="short"),
    pytest.param(["--name", "quantum-control-laboratory"], id="long"),
    pytest.param(
        ["--name", LONGEST_SLUG, "--backend-name", "b" * 32, "--vendor", "V" * 40],
        id="longest",
    ),
]


@pytest.fixture(scope="module", params=NAME_CASES)
def any_generated(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Generate a plugin through the command line, as `task scaffold-plugin` does."""
    argv = [str(arg) for arg in request.param]
    output = tmp_path_factory.mktemp("scaffold") / "plugin"
    result = _run([sys.executable, str(SCRIPT), *argv, "--output", str(output)], cwd=REPO_ROOT)
    assert result.returncode == 0, result.stderr
    assert "Generated qdash-" in result.stdout
    return output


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


def test_layout_and_entry_point(generated: Path) -> None:
    files = set(_snapshot(generated))
    package = "src/qdash_scaffold_lab"

    assert files == {
        "README.md",
        "pyproject.toml",
        f"{package}/__init__.py",
        f"{package}/plugin.py",
        f"{package}/backend/__init__.py",
        f"{package}/backend/adapter.py",
        f"{package}/backend/config.py",
        f"{package}/backend/session.py",
        f"{package}/tasks/__init__.py",
        f"{package}/tasks/base.py",
        f"{package}/tasks/registry.py",
        f"{package}/tasks/one_qubit_coarse/__init__.py",
        f"{package}/tasks/one_qubit_coarse/check_t1.py",
        "tests/test_plugin_conformance.py",
    }
    pyproject = (generated / "pyproject.toml").read_text()
    assert 'scaffold-lab = "qdash_scaffold_lab.plugin:PLUGIN"' in pyproject
    plugin = (generated / package / "plugin.py").read_text()
    assert 'REQUIRED_SDK_API_VERSION: Final[str] = "1.3.0"' in plugin
    # The base task keeps the SDK's default preprocess.
    assert "def preprocess" not in (generated / package / "tasks/base.py").read_text()


def test_generated_tests_pass(any_generated: Path) -> None:
    result = _run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
        cwd=any_generated,
        PYTHONPATH=str(any_generated / "src"),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "7 passed" in result.stdout


def test_generated_code_passes_ruff(any_generated: Path) -> None:
    ruff = _tool("ruff")
    check = _run([ruff, "check", "--no-cache", "."], cwd=any_generated)
    assert check.returncode == 0, check.stdout + check.stderr
    formatted = _run([ruff, "format", "--check", "--no-cache", "."], cwd=any_generated)
    assert formatted.returncode == 0, formatted.stdout + formatted.stderr


def test_generated_code_passes_ty(any_generated: Path) -> None:
    result = _run(
        [_tool("ty"), "check", "--python", sys.executable, "src", "tests"], cwd=any_generated
    )

    assert result.returncode == 0, result.stdout + result.stderr

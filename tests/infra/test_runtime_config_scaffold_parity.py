"""Check that a scaffolded instance home stays in step with ``config/`` and the override loaders.

``qdash server init`` and ``mise run lab`` create the directories of
``init_cli.SCAFFOLD_OVERRIDE_SUBDIRS`` in ``<home>/config.d``. These tests fail when a directory is
added to or renamed in ``config/`` without a decision about scaffolding it, when a loader no
longer reads a scaffolded directory, when the ``.env`` template names a variable QDash
deprecated or does not know, and when ``.env.example`` and the template list different variables
without a reason here.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pytest
import yaml

from qdash.cli import init as init_cli
from qdash.cli.config import run_validate
from qdash.common.config.agent_profile import AGENT_CONFIG_DIRNAME, LEGACY_AGENT_CONFIG_DIRNAME
from qdash.common.config.loader import PLUGIN_OVERRIDE_DIR, ConfigLoader
from qdash.common.config.topology import (
    TOPOLOGIES_DIR,
    clear_topology_cache,
    list_topologies,
    load_topology,
)
from qdash.common.env_registry import ENV_VARS, legacy_env_names
from qdash.runtime.child_env import is_provider_env
from qdash.runtime.config_view import ConfigOptions

if TYPE_CHECKING:
    from collections.abc import Iterator

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"

NOT_SCAFFOLDED = {
    "caddy": "the reverse proxy of the containers, never read from the override layer",
    "qubex-config": "the untracked Qubex tree, at data/plugins/qubex in an instance home",
}
"""Top-level directories of ``config/`` without a scaffolded one, and why."""

OVERRIDE_ONLY = {PLUGIN_OVERRIDE_DIR}
"""Scaffolded directories that exist only in the override layer."""

_COMPOSE_DATA = "a host directory Compose mounts; an instance keeps its data in its home"
_GENERATED_LOGIN = "the first qdash server start generates the login; init writes no password"
_COMPOSE_SERVICE = "configures a container the native runtime does not run"
_MORE_ENDPOINTS = "another suffix of the OPENAI_COMPATIBLE_*_CHAT pair the template explains"
EXAMPLE_ONLY_ENVS = {
    "QDASH_ADMIN_USERNAME": _GENERATED_LOGIN,
    "QDASH_ADMIN_PASSWORD": _GENERATED_LOGIN,
    "MONGO_INITDB_ROOT_USERNAME": _GENERATED_LOGIN,
    "MONGO_INITDB_ROOT_PASSWORD": _GENERATED_LOGIN,
    "MONGO_VERSION": "the image tag of the mongo container",
    "QDASH_VERSION": "the image tag of the qdash-* containers",
    "POSTGRES_USER": _COMPOSE_SERVICE,
    "POSTGRES_PASSWORD": _COMPOSE_SERVICE,
    "POSTGRES_DB": _COMPOSE_SERVICE,
    "TUNNEL_TOKEN": _COMPOSE_SERVICE,
    # Only the Compose Agent Runtime serves project paths behind Cloudflare Access.
    "QDASH_CF_ISSUER": _COMPOSE_SERVICE,
    "QDASH_CF_WEB_AUD": _COMPOSE_SERVICE,
    "QDASH_CF_MCP_AUD": _COMPOSE_SERVICE,
    "MONGO_DATA_PATH": _COMPOSE_DATA,
    "POSTGRES_DATA_PATH": _COMPOSE_DATA,
    "CALIB_DATA_PATH": _COMPOSE_DATA,
    "QDASH_CONFIG_OVERRIDE_DIR": "init scaffolds config.d in the home, the default",
    "OPENAI_COMPATIBLE_BASE_URL_EVALUATION": _MORE_ENDPOINTS,
    "OPENAI_COMPATIBLE_API_KEY_EVALUATION": _MORE_ENDPOINTS,
    "OPENAI_COMPATIBLE_BASE_URL_DEEPSEEK": _MORE_ENDPOINTS,
    "OPENAI_COMPATIBLE_API_KEY_DEEPSEEK": _MORE_ENDPOINTS,
}
"""Variables of ``.env.example`` the ``.env`` template of ``init`` leaves out, and why."""

TEMPLATE_ONLY_ENVS = {
    "PI_AGENT_RUNTIME_URL": "compose.yaml points the API at its agent-runtime service",
    "AGENT_RUNTIME_TOKEN_FILE": "compose.yaml shares the token in a volume",
}
"""Variables of the template that ``.env.example`` leaves out, and why."""

SELECTION_ENVS = (
    "QDASH_CONFIG_DIR",
    "QDASH_CONFIG_OVERRIDE_DIR",
    "AGENT_CONFIG_PATH",
    "COPILOT_CONFIG_PATH",
    "QDASH_AGENT_PROFILE",
    "QDASH_COPILOT_PROFILE",
    "CHAT_CONFIG_PATH",
    "EVALUATION_CONFIG_PATH",
)


def _clear_caches() -> None:
    ConfigLoader.clear_cache()
    clear_topology_cache()


@pytest.fixture(autouse=True)
def _isolated_config(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in SELECTION_ENVS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("QDASH_CONFIG_DIR", str(CONFIG_DIR))
    _clear_caches()
    yield
    _clear_caches()


def _unscaffolded(config_dir: Path) -> list[str]:
    """The directories of ``config_dir`` that neither the scaffold nor the allowlist covers.

    A category scaffolded as a whole (``agent``) covers what is in it. One scaffolded through
    its subdirectories (``domain/topologies``) must have every subdirectory scaffolded.
    """
    scaffolded = {PurePosixPath(subdir) for subdir in init_cli.SCAFFOLD_OVERRIDE_SUBDIRS}
    parents = {parent for subdir in scaffolded for parent in subdir.parents} - {PurePosixPath()}

    def check(relative: PurePosixPath) -> list[str]:
        if relative in scaffolded:
            return []
        if relative not in parents:
            return [str(relative)]
        return [name for child in children(relative) for name in check(child)]

    def children(relative: PurePosixPath) -> list[PurePosixPath]:
        return sorted(
            relative / path.name
            for path in (config_dir / relative).iterdir()
            if path.is_dir() and not path.name.startswith((".", "__"))
        )

    top_level = children(PurePosixPath())
    return [name for path in top_level if str(path) not in NOT_SCAFFOLDED for name in check(path)]


def test_the_copied_directory_names_match_their_source() -> None:
    assert init_cli.SCAFFOLD_OVERRIDE_SUBDIRS == (
        PLUGIN_OVERRIDE_DIR,
        "app",
        TOPOLOGIES_DIR,
        AGENT_CONFIG_DIRNAME,
    )
    assert init_cli.LEGACY_AGENT_SUBDIR == LEGACY_AGENT_CONFIG_DIRNAME


def test_importing_the_scaffold_loads_no_configuration_code() -> None:
    """``qdash server list`` imports both modules, and must start fast.

    A fresh interpreter: the test session itself has already imported the configuration.
    """
    code = (
        "import json, sys\n"
        "from qdash.cli import init\n"
        "from qdash.runtime import named_instances\n"
        "heavy = ('qdash.common.config', 'pydantic', 'yaml')\n"
        "print(json.dumps([name for name in heavy if name in sys.modules]))\n"
    )
    result = subprocess.run(  # noqa: S603 - this interpreter, fixed code
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert json.loads(result.stdout) == []


def test_every_overridable_config_directory_is_scaffolded() -> None:
    assert _unscaffolded(CONFIG_DIR) == [], (
        "add the directory to qdash.cli.init.SCAFFOLD_OVERRIDE_SUBDIRS, or to "
        "NOT_SCAFFOLDED with the reason users do not override it in config.d/"
    )


def test_every_scaffolded_directory_exists_in_config() -> None:
    for subdir in set(init_cli.SCAFFOLD_OVERRIDE_SUBDIRS) - OVERRIDE_ONLY:
        assert (CONFIG_DIR / subdir).is_dir(), f"config/{subdir} was renamed or removed"
    assert not NOT_SCAFFOLDED.keys() & set(init_cli.SCAFFOLD_OVERRIDE_SUBDIRS)


def test_a_new_config_directory_is_detected(tmp_path: Path) -> None:
    for name in ("agent/profiles", "app/logging", "domain/topologies", "domain/new", "extra"):
        (tmp_path / name).mkdir(parents=True)
    assert _unscaffolded(tmp_path) == ["domain/new", "extra"]


def _environ(tmp_path: Path) -> dict[str, str]:
    return {
        "XDG_CONFIG_HOME": str(tmp_path / "xdg-config"),
        "XDG_DATA_HOME": str(tmp_path / "xdg-data"),
        "METRIC_RUNNER_SOCKET": str(tmp_path / "none.sock"),
    }


def _settings(tmp_path: Path, backend: str) -> init_cli.InitSettings:
    options = init_cli.InitOptions(home=str(tmp_path / "home"), backend=backend)
    return init_cli.resolve_settings(options, _environ(tmp_path), tmp_path)


def _scaffold(tmp_path: Path, backend: str = init_cli.DEFAULT_BACKEND) -> Path:
    """Scaffold a new home and return it."""
    settings = _settings(tmp_path, backend)
    init_cli.scaffold(settings, force=False, environ=_environ(tmp_path))
    return settings.home


@pytest.mark.parametrize("backend", [init_cli.QUBEX_BACKEND, "qubex_emulator"])
def test_a_scaffolded_home_validates_cleanly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], backend: str
) -> None:
    home = _scaffold(tmp_path, backend)
    for subdir in init_cli.SCAFFOLD_OVERRIDE_SUBDIRS:
        assert (home / "config.d" / subdir).is_dir()
    capsys.readouterr()
    status = run_validate(
        ConfigOptions(home=str(home)),
        as_json=True,
        environ=_environ(tmp_path),
        cwd=tmp_path,
        container=False,
    )
    report = json.loads(capsys.readouterr().out)
    assert report["errors"] == report["warnings"] == []
    assert status == 0


def test_a_topology_in_the_scaffolded_directory_is_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    override = _scaffold(tmp_path) / "config.d"
    monkeypatch.setenv("QDASH_CONFIG_OVERRIDE_DIR", str(override))
    bundled = {item["id"] for item in list_topologies()}
    topology = {
        "id": "scaffold-test-2",
        "name": "Scaffold test",
        "grid_size": 2,
        "num_qubits": 2,
        "muxes": {},
        "qubits": {0: {"row": 0, "col": 0}, 1: {"row": 0, "col": 1}},
        "couplings": [[0, 1]],
    }
    # The literal path the .env template and the documentation give users.
    path = override / "domain" / "topologies" / "scaffold-test-2.yaml"
    path.write_text(yaml.safe_dump(topology), encoding="utf-8")
    _clear_caches()

    assert {item["id"] for item in list_topologies()} == bundled | {"scaffold-test-2"}
    assert load_topology("scaffold-test-2").couplings == [[0, 1]]


def test_an_app_override_in_the_scaffolded_directory_is_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    override = _scaffold(tmp_path) / "config.d"
    bundled = ConfigLoader.load_settings()
    assert bundled["ui"]["task_files"]["sort_order"] != "name_only"
    monkeypatch.setenv("QDASH_CONFIG_OVERRIDE_DIR", str(override))
    _clear_caches()
    assert ConfigLoader.load_settings() == bundled, "an empty directory must change nothing"

    settings = {"ui": {"task_files": {"sort_order": "name_only"}}}
    (override / "app" / "settings.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
    _clear_caches()

    task_files = {**bundled["ui"]["task_files"], "sort_order": "name_only"}
    assert ConfigLoader.load_settings() == {
        **bundled,
        "ui": {**bundled["ui"], "task_files": task_files},
    }


def test_an_agent_override_in_the_scaffolded_directory_is_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    override = _scaffold(tmp_path) / "config.d"
    bundled = ConfigLoader.load_agent()
    monkeypatch.setenv("QDASH_CONFIG_OVERRIDE_DIR", str(override))
    _clear_caches()
    assert ConfigLoader.load_agent() == bundled, "empty directories must change nothing"

    models = [{"name": "Scaffold test", "provider": "openai", "model": "scaffold-test"}]
    agent = override / "agent"
    (agent / "config.yaml").write_text("scaffold_test: true\n", encoding="utf-8")
    (agent / "chat.yaml").write_text(yaml.safe_dump({"chat_models": models}), encoding="utf-8")
    _clear_caches()

    assert ConfigLoader.load_agent() == {**bundled, "scaffold_test": True, "chat_models": models}


def _template(tmp_path: Path) -> str:
    settings = _settings(tmp_path, init_cli.QUBEX_BACKEND)
    return init_cli.render_env_file(settings, _environ(tmp_path))


def _env_names(text: str) -> set[str]:
    """Every variable ``text`` sets or shows commented out, such as ``# NAME=value``."""
    return set(re.findall(r"^(?:#\s*)?([A-Z][A-Z0-9_]*)=", text, re.MULTILINE))


def test_the_env_template_covers_the_compose_example(tmp_path: Path) -> None:
    example = _env_names((REPO_ROOT / ".env.example").read_text(encoding="utf-8"))
    template = _env_names(_template(tmp_path))
    assert sorted(example - template) == sorted(EXAMPLE_ONLY_ENVS), (
        "add the variable of .env.example to qdash.cli.init.render_env_file, or to "
        "EXAMPLE_ONLY_ENVS with the reason a native instance does not use it"
    )
    assert sorted(template - example) == sorted(TEMPLATE_ONLY_ENVS)


def test_the_env_template_names_only_current_variables(tmp_path: Path) -> None:
    names = _env_names(_template(tmp_path))
    assert {"QDASH_HOME", "QUBEX_CONFIG_PATH", "OPENAI_API_KEY"} <= names
    assert names & legacy_env_names().keys() == set()
    unknown = {name for name in names if name not in ENV_VARS and not is_provider_env(name)}
    assert unknown == set()

    credentials = {name for name in names if "_API_KEY" in name}
    assert credentials == {
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "OPENAI_COMPATIBLE_API_KEY_CHAT",
        "CLASSIFIER_API_KEY",
    }
    assert all(is_provider_env(name) for name in credentials)


def test_the_env_template_names_the_scaffolded_directories(tmp_path: Path) -> None:
    text = _template(tmp_path)
    for subdir in ("app", TOPOLOGIES_DIR, AGENT_CONFIG_DIRNAME):
        assert subdir in init_cli.SCAFFOLD_OVERRIDE_SUBDIRS
        assert f"config.d/{subdir}/" in text

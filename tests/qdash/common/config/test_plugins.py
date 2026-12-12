"""Tests for the ``plugins.yaml`` loader."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

import pytest

from qdash.common.config import plugins as plugins_config
from qdash.common.config.loader import ConfigLoader, PluginsConfigError
from qdash.common.config.plugins import PluginsConfig, clear_cache, load_plugins_config

if TYPE_CHECKING:
    from pathlib import Path

WritePluginsYaml = Callable[[str], None]


@pytest.fixture
def write_plugins_yaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[WritePluginsYaml]:
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)

    def write(content: str) -> None:
        path = tmp_path / "app" / "plugins.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        plugins_config.clear_cache()

    yield write
    plugins_config.clear_cache()


def test_options_are_parsed(write_plugins_yaml: WritePluginsYaml) -> None:
    write_plugins_yaml(
        "backends:\n"
        "  lab:\n"
        "    adapter: my_lab.backend:MyBackend\n"
        "    options:\n"
        "      rack: B\n"
        "      limits:\n"
        "        shots_cap: 1024\n"
    )

    assert plugins_config.get_backend_options("lab") == {
        "rack": "B",
        "limits": {"shots_cap": 1024},
    }


def test_options_default_to_empty(write_plugins_yaml: WritePluginsYaml) -> None:
    write_plugins_yaml("backends:\n  lab:\n    description: no options\n")

    assert plugins_config.load_plugins_config().backends["lab"].options == {}
    assert plugins_config.get_backend_options("lab") == {}


def test_unknown_backend_has_no_options(write_plugins_yaml: WritePluginsYaml) -> None:
    write_plugins_yaml("backends:\n  lab:\n    options:\n      rack: B\n")

    assert plugins_config.get_backend_options("missing") == {}


def test_returned_options_do_not_alias_the_cached_config(
    write_plugins_yaml: WritePluginsYaml,
) -> None:
    write_plugins_yaml("backends:\n  lab:\n    options:\n      limits:\n        shots_cap: 1024\n")

    options = plugins_config.get_backend_options("lab")
    options["rack"] = "C"
    options["limits"]["shots_cap"] = 1

    assert plugins_config.get_backend_options("lab") == {"limits": {"shots_cap": 1024}}


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)
    clear_cache()
    yield tmp_path
    clear_cache()


def test_task_modules_default_to_empty() -> None:
    config = PluginsConfig(backends={"qubex": {"description": "hw"}})

    assert config.backends["qubex"].task_modules == []
    assert config.default_backend == ""


def test_task_modules_are_read_in_order_from_plugins_yaml(config_dir: Path) -> None:
    path = config_dir / "app" / "plugins.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(
        "backends:\n"
        "  lab:\n"
        "    adapter: my_lab.backend:LabBackend\n"
        "    task_modules:\n"
        "      - my_lab.tasks.one_qubit\n"
        "      - my_lab.tasks.two_qubit\n",
        encoding="utf-8",
    )

    definition = load_plugins_config().backends["lab"]

    assert definition.adapter == "my_lab.backend:LabBackend"
    assert definition.task_modules == ["my_lab.tasks.one_qubit", "my_lab.tasks.two_qubit"]


def test_task_modules_must_be_a_list_of_strings(config_dir: Path) -> None:
    path = config_dir / "app" / "plugins.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("backends:\n  lab:\n    task_modules: my_lab.tasks\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid plugin configuration"):
        load_plugins_config()


def test_legacy_backend_yaml_without_plugins_yaml_raises(config_dir: Path) -> None:
    legacy = config_dir / "app" / "backend.yaml"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("default_backend: qubex_emulator\n", encoding="utf-8")

    with pytest.raises(
        ValueError, match=r"Rename 'config/app/backend\.yaml' to 'config/app/plugins\.yaml'"
    ):
        load_plugins_config()


def test_plugins_yaml_wins_over_a_leftover_backend_yaml(config_dir: Path) -> None:
    app = config_dir / "app"
    app.mkdir(parents=True)
    (app / "backend.yaml").write_text("default_backend: stale\n", encoding="utf-8")
    (app / "plugins.yaml").write_text("default_backend: qubex_emulator\n", encoding="utf-8")

    assert load_plugins_config().default_backend == "qubex_emulator"


def test_missing_config_files_load_the_defaults(config_dir: Path) -> None:
    config = load_plugins_config()

    assert config.backends == {}
    assert config.default_backend == ""


def test_default_backend_prefers_the_environment(
    write_plugins_yaml: WritePluginsYaml, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "env_backend")
    write_plugins_yaml("default_backend: configured\nbackends:\n  first: {}\n")

    assert plugins_config.get_default_backend() == "env_backend"


def test_default_backend_uses_the_configured_default(
    write_plugins_yaml: WritePluginsYaml, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "")
    write_plugins_yaml("default_backend: configured\nbackends:\n  first: {}\n  second: {}\n")

    assert plugins_config.get_default_backend() == "configured"


def test_default_backend_falls_back_to_the_first_configured_backend(
    write_plugins_yaml: WritePluginsYaml, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEFAULT_BACKEND", raising=False)
    write_plugins_yaml("backends:\n  first: {}\n  second: {}\n")

    assert plugins_config.get_default_backend() == "first"


def test_default_backend_is_empty_without_any_backend(
    write_plugins_yaml: WritePluginsYaml, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEFAULT_BACKEND", raising=False)
    monkeypatch.setattr(plugins_config, "_plugin_backend_names", list)
    write_plugins_yaml("backends: {}\n")

    assert plugins_config.get_default_backend() == ""


def test_work_pool_defaults_to_none(write_plugins_yaml: WritePluginsYaml) -> None:
    write_plugins_yaml("backends:\n  lab:\n    description: no pool\n")

    assert plugins_config.load_plugins_config().backends["lab"].work_pool is None
    assert plugins_config.get_backend_work_pool("lab") == "user-flows-pool"


def test_backend_work_pool_is_read_from_plugins_yaml(
    write_plugins_yaml: WritePluginsYaml,
) -> None:
    write_plugins_yaml(
        "default_backend: lab\n"
        "backends:\n"
        "  lab:\n"
        "    work_pool: lab_pool-1\n"
        "  sim:\n"
        "    description: default pool\n"
    )

    assert plugins_config.get_backend_work_pool("lab") == "lab_pool-1"
    assert plugins_config.get_backend_work_pool("sim") == "user-flows-pool"


def test_backend_work_pool_defaults_to_the_default_backend(
    write_plugins_yaml: WritePluginsYaml, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEFAULT_BACKEND", raising=False)
    write_plugins_yaml("default_backend: lab\nbackends:\n  lab:\n    work_pool: lab-pool\n")

    assert plugins_config.get_backend_work_pool() == "lab-pool"
    assert plugins_config.get_backend_work_pool("") == "lab-pool"


def test_unknown_backend_uses_the_given_default_pool(
    write_plugins_yaml: WritePluginsYaml,
) -> None:
    write_plugins_yaml("backends:\n  lab:\n    work_pool: lab-pool\n")

    assert plugins_config.get_backend_work_pool("missing") == "user-flows-pool"
    assert plugins_config.get_backend_work_pool("missing", default="other") == "other"


@pytest.mark.parametrize("work_pool", ["", " lab-pool", "Lab-Pool", "lab pool", "-lab", "a" * 64])
def test_invalid_work_pool_is_rejected_without_quoting_it(
    write_plugins_yaml: WritePluginsYaml, work_pool: str
) -> None:
    write_plugins_yaml(f'backends:\n  lab:\n    work_pool: "{work_pool}"\n')

    with pytest.raises(PluginsConfigError, match=r"backends\.lab\.work_pool: value_error") as info:
        plugins_config.load_plugins_config()

    if work_pool.strip():
        assert work_pool.strip() not in str(info.value)


def test_default_backend_falls_back_to_a_plugin_backend(
    write_plugins_yaml: WritePluginsYaml, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEFAULT_BACKEND", raising=False)
    monkeypatch.setattr(plugins_config, "_plugin_backend_names", lambda: ["my_lab"])
    write_plugins_yaml("backends: {}\n")

    assert plugins_config.get_default_backend() == "my_lab"


def test_available_backends_add_plugin_backends_after_configured_ones(
    write_plugins_yaml: WritePluginsYaml, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        plugins_config, "_plugin_backend_names", lambda: ["my_lab", "second", "my_lab"]
    )
    write_plugins_yaml("backends:\n  second: {}\n  first: {}\n")

    assert plugins_config.get_available_backends() == ["second", "first", "my_lab"]


EXPLICIT_TASKS_YAML = """
backends:
  lab:
    tasks:
      One Qubit:
        - CheckRabi
        - CheckT1
      CW:
        - CheckResonatorSpectroscopy
    disabled_tasks:
      - CheckT1
      - NotListed
"""


def test_explicit_task_list_is_kept_without_disabled_tasks(
    write_plugins_yaml: WritePluginsYaml, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plugins_config, "_plugin_backend_names", list)
    write_plugins_yaml(EXPLICIT_TASKS_YAML)

    assert plugins_config.has_task_allowlist("lab")
    assert plugins_config.get_tasks("lab") == ["CheckRabi", "CheckResonatorSpectroscopy"]
    assert plugins_config.get_task_groups("lab") == {
        "One Qubit": ["CheckRabi"],
        "CW": ["CheckResonatorSpectroscopy"],
    }
    # Discovered tasks never widen an explicit list.
    assert plugins_config.resolve_tasks("lab", ["CheckRamsey", "CheckRabi"]) == [
        "CheckRabi",
        "CheckResonatorSpectroscopy",
    ]
    assert plugins_config.is_task_available("CheckRabi", "lab")
    assert not plugins_config.is_task_available("CheckT1", "lab")
    assert not plugins_config.is_task_available("CheckRamsey", "lab")
    assert plugins_config.get_task_category("CheckRabi", "lab", "qubit") == "One Qubit"
    assert plugins_config.get_task_category("CheckT1", "lab", "qubit") is None


def test_explicit_task_list_without_disabled_tasks_is_unchanged(
    write_plugins_yaml: WritePluginsYaml,
) -> None:
    write_plugins_yaml("backends:\n  lab:\n    tasks:\n      G:\n        - B\n        - A\n")

    assert plugins_config.get_tasks("lab") == ["B", "A"]
    assert plugins_config.get_disabled_tasks("lab") == []


def test_backend_without_a_task_list_exposes_discovered_tasks(
    write_plugins_yaml: WritePluginsYaml, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plugins_config, "_plugin_backend_names", list)
    write_plugins_yaml("backends:\n  lab:\n    tasks: {}\n    disabled_tasks: [CheckT1]\n")

    assert not plugins_config.has_task_allowlist("lab")
    assert plugins_config.get_tasks("lab") == []
    assert plugins_config.resolve_tasks("lab", ["CheckT1", "CheckRabi", "CheckRabi", "Zz"]) == [
        "CheckRabi",
        "Zz",
    ]
    assert plugins_config.resolve_task_groups(
        "lab", [("Zz", "coupling"), ("CheckT1", "qubit"), ("CheckRabi", "qubit"), ("X", None)]
    ) == {"coupling": ["Zz"], "other": ["X"], "qubit": ["CheckRabi"]}
    assert plugins_config.is_task_available("CheckRabi", "lab")
    assert not plugins_config.is_task_available("CheckT1", "lab")
    assert plugins_config.get_task_category("CheckRabi", "lab", "qubit") == "qubit"
    assert plugins_config.get_task_category("CheckT1", "lab", "qubit") is None


def test_plugin_backend_without_a_plugins_yaml_entry_exposes_its_tasks(
    write_plugins_yaml: WritePluginsYaml, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plugins_config, "_plugin_backend_names", lambda: ["my_lab"])
    write_plugins_yaml("backends:\n  configured: {}\n")

    assert plugins_config.resolve_tasks("my_lab", ["CheckRabi"]) == ["CheckRabi"]
    assert plugins_config.is_task_available("CheckRabi", "my_lab")
    # A backend nobody configures or provides exposes nothing.
    assert plugins_config.resolve_tasks("unknown", ["CheckRabi"]) == []
    assert not plugins_config.is_task_available("CheckRabi", "unknown")

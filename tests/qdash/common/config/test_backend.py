"""Tests for the ``backend.yaml`` loader."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

import pytest

from qdash.common.config import backend as backend_config
from qdash.common.config.backend import BackendConfig, clear_cache, load_backend_config
from qdash.common.config.loader import ConfigLoader

if TYPE_CHECKING:
    from pathlib import Path

WriteBackendYaml = Callable[[str], None]


@pytest.fixture
def write_backend_yaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[WriteBackendYaml]:
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)

    def write(content: str) -> None:
        path = tmp_path / "app" / "backend.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        backend_config.clear_cache()

    yield write
    backend_config.clear_cache()


def test_options_are_parsed(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml(
        "backends:\n"
        "  lab:\n"
        "    adapter: my_lab.backend:MyBackend\n"
        "    options:\n"
        "      rack: B\n"
        "      limits:\n"
        "        shots_cap: 1024\n"
    )

    assert backend_config.get_backend_options("lab") == {
        "rack": "B",
        "limits": {"shots_cap": 1024},
    }


def test_options_default_to_empty(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml("backends:\n  lab:\n    description: no options\n")

    assert backend_config.load_backend_config().backends["lab"].options == {}
    assert backend_config.get_backend_options("lab") == {}


def test_unknown_backend_has_no_options(write_backend_yaml: WriteBackendYaml) -> None:
    write_backend_yaml("backends:\n  lab:\n    options:\n      rack: B\n")

    assert backend_config.get_backend_options("missing") == {}


def test_returned_options_do_not_alias_the_cached_config(
    write_backend_yaml: WriteBackendYaml,
) -> None:
    write_backend_yaml("backends:\n  lab:\n    options:\n      limits:\n        shots_cap: 1024\n")

    options = backend_config.get_backend_options("lab")
    options["rack"] = "C"
    options["limits"]["shots_cap"] = 1

    assert backend_config.get_backend_options("lab") == {"limits": {"shots_cap": 1024}}


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)
    clear_cache()
    yield tmp_path
    clear_cache()


def test_task_modules_default_to_empty() -> None:
    config = BackendConfig(backends={"qubex": {"description": "hw"}})

    assert config.backends["qubex"].task_modules == []
    assert config.default_backend == "qubex"


def test_task_modules_are_read_in_order_from_backend_yaml(config_dir: Path) -> None:
    path = config_dir / "app" / "backend.yaml"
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

    definition = load_backend_config().backends["lab"]

    assert definition.adapter == "my_lab.backend:LabBackend"
    assert definition.task_modules == ["my_lab.tasks.one_qubit", "my_lab.tasks.two_qubit"]


def test_task_modules_must_be_a_list_of_strings(config_dir: Path) -> None:
    path = config_dir / "app" / "backend.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("backends:\n  lab:\n    task_modules: my_lab.tasks\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid backend configuration"):
        load_backend_config()

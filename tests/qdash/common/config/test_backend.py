"""Tests for the ``backend.yaml`` loader."""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from qdash.common.config import backend as backend_config
from qdash.common.config.loader import ConfigLoader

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

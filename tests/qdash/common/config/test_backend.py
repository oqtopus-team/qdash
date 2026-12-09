"""``backend.yaml`` backend definitions."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from qdash.common.config.backend import BackendConfig, clear_cache, load_backend_config
from qdash.common.config.loader import ConfigLoader

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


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

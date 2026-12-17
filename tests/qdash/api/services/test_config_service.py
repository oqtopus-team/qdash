from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from qdash.api.services.config_service import ConfigService
from qdash.common.config.loader import ConfigLoader
from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache


@pytest.fixture
def write_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[Callable[[str], None]]:
    """Point ConfigLoader at a temporary config directory whose settings.yaml the test writes."""
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")

    def write(content: str) -> None:
        settings = tmp_path / "app" / "settings.yaml"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(content, encoding="utf-8")
        ConfigLoader.clear_cache()
        clear_plugins_config_cache()

    yield write
    ConfigLoader.clear_cache()
    clear_plugins_config_cache()


def test_default_backend_falls_back_to_the_plugins_default(
    write_settings: Callable[[str], None],
) -> None:
    write_settings("ui:\n  task_files:\n    default_view_mode: tasks\n")

    task_files = ConfigService().get_all_config()["ui"]["task_files"]

    assert task_files == {
        "default_backend": "qubex_emulator",
        "default_view_mode": "tasks",
        "sort_order": None,
    }


def test_default_backend_without_ui_settings(write_settings: Callable[[str], None]) -> None:
    write_settings("")

    task_files = ConfigService().get_all_config()["ui"]["task_files"]

    assert task_files["default_backend"] == "qubex_emulator"


def test_settings_default_backend_overrides_the_plugins_default(
    write_settings: Callable[[str], None],
) -> None:
    write_settings("ui:\n  task_files:\n    default_backend: qubex\n")

    task_files = ConfigService().get_all_config()["ui"]["task_files"]

    assert task_files["default_backend"] == "qubex"

"""An installed ``qdash`` wheel falls back to the configuration it bundles.

The bundled tree (``qdash/_resources/config``) comes after ``QDASH_CONFIG_DIR``,
``/app/config``, and a checkout's ``config/``. ``QDASH_CONFIG_OVERRIDE_DIR`` layers over it
like over any other base directory, and nothing is written into it.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from qdash.common.config import paths
from qdash.common.config.loader import ConfigLoader
from qdash.common.infrastructure import logging as logging_config
from qdash.workflow import start_worker

if TYPE_CHECKING:
    from collections.abc import Iterator

REPO_CONFIG = Path(__file__).resolve().parents[4] / "config"


@pytest.fixture
def bundled(tmp_path: Path) -> Path:
    """A copy of the repository defaults laid out as the wheel bundles them."""
    root = tmp_path / "site-packages" / "qdash" / "_resources" / "config"
    shutil.copytree(REPO_CONFIG / "app", root / "app")
    shutil.copytree(REPO_CONFIG / "domain", root / "domain")
    return root


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bundled: Path) -> Iterator[Path]:
    """A process with no ``/app/config``, no checkout, and no ``QDASH_CONFIG_DIR``."""
    for name in ("QDASH_CONFIG_DIR", "QDASH_CONFIG_OVERRIDE_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(paths, "CONFIG_DIR", tmp_path / "app" / "config")
    monkeypatch.setattr(paths, "LOCAL_CONFIG_DIR", tmp_path / "no-checkout" / "config")
    monkeypatch.setattr(paths, "BUNDLED_CONFIG_DIR", bundled)
    monkeypatch.setattr(ConfigLoader, "LOCAL_CONFIG_DIR", tmp_path / "no-checkout" / "config")
    monkeypatch.setattr(ConfigLoader, "BUNDLED_CONFIG_DIR", bundled)
    ConfigLoader.clear_cache()
    yield bundled
    ConfigLoader.clear_cache()


def _snapshot(root: Path) -> dict[str, float]:
    return {str(path): path.stat().st_mtime for path in root.rglob("*")}


def test_the_bundled_directory_is_inside_the_package() -> None:
    assert paths.BUNDLED_CONFIG_DIR.parts[-3:] == ("qdash", "_resources", "config")
    assert paths.BUNDLED_CONFIG_DIR.parent.parent == Path(paths.__file__).resolve().parents[2]


def test_resolve_config_dir_falls_back_to_the_bundled_defaults(installed: Path) -> None:
    assert paths.resolve_config_dir() == installed


def test_every_earlier_directory_wins_over_the_bundled_defaults(
    installed: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    checkout = tmp_path / "checkout" / "config"
    checkout.mkdir(parents=True)
    monkeypatch.setattr(paths, "LOCAL_CONFIG_DIR", checkout)
    assert paths.resolve_config_dir() == checkout

    container = tmp_path / "app" / "config"
    container.mkdir(parents=True)
    assert paths.resolve_config_dir() == container

    monkeypatch.setenv("QDASH_CONFIG_DIR", str(tmp_path / "lab"))
    assert paths.resolve_config_dir() == (tmp_path / "lab").resolve()


def test_without_any_directory_the_container_path_is_returned(
    installed: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(paths, "BUNDLED_CONFIG_DIR", tmp_path / "missing")
    assert paths.resolve_config_dir() == tmp_path / "app" / "config"


def test_the_loader_reads_the_bundled_defaults(installed: Path) -> None:
    assert ConfigLoader.get_config_dir() == installed
    assert ConfigLoader.get_config_override_dir() is None
    assert ConfigLoader.load_settings() == ConfigLoader._load_yaml(
        installed / "app" / "settings.yaml"
    )
    assert ConfigLoader.load_metrics()


def test_the_loader_prefers_a_checkout_over_the_bundled_defaults(
    installed: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    checkout = tmp_path / "checkout" / "config"
    checkout.mkdir(parents=True)
    monkeypatch.setattr(ConfigLoader, "LOCAL_CONFIG_DIR", checkout)
    assert ConfigLoader.get_config_dir() == checkout


def test_an_override_directory_merges_over_the_bundled_defaults(
    installed: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    override = tmp_path / "config.d"
    (override / "app").mkdir(parents=True)
    (override / "app" / "settings.yaml").write_text("ui:\n  theme: lab\n", encoding="utf-8")
    monkeypatch.setenv("QDASH_CONFIG_OVERRIDE_DIR", str(override))
    before = _snapshot(installed)

    base = ConfigLoader._load_yaml(installed / "app" / "settings.yaml")
    merged = ConfigLoader.load_settings()

    assert ConfigLoader.get_config_override_dir() == override.resolve()
    assert merged["ui"]["theme"] == "lab"
    assert {key: value for key, value in merged.items() if key != "ui"} == {
        key: value for key, value in base.items() if key != "ui"
    }
    assert _snapshot(installed) == before, "the bundled directory is read-only"


def test_api_logging_resolves_the_bundled_yaml(
    installed: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(logging_config, "_CONFIG_DIR", tmp_path / "app" / "config" / "logging")
    monkeypatch.setattr(logging_config, "_LOCAL_CONFIG_DIR", tmp_path / "no-checkout")
    monkeypatch.setattr(logging_config, "_BUNDLED_CONFIG_DIR", installed / "app" / "logging")

    resolved = logging_config._resolve_config_dir(logging_config._CONFIG_DIR)

    assert resolved == installed / "app" / "logging"
    assert (resolved / "api.yaml").is_file()


def test_api_setup_logging_starts_from_the_bundled_yaml(
    installed: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import logging

    from qdash.api.logging_config import setup_logging

    monkeypatch.setattr(logging_config, "_CONFIG_DIR", tmp_path / "app" / "config" / "logging")
    monkeypatch.setattr(logging_config, "_LOCAL_CONFIG_DIR", tmp_path / "no-checkout")
    monkeypatch.setattr(logging_config, "_BUNDLED_CONFIG_DIR", installed / "app" / "logging")
    monkeypatch.setenv("QDASH_LOG_DIR", str(tmp_path / "logs"))
    root = logging.getLogger()
    saved = (root.level, list(root.handlers))
    try:
        setup_logging()
    finally:
        for handler in root.handlers:
            if handler not in saved[1]:
                handler.close()
        root.handlers[:] = saved[1]
        root.setLevel(saved[0])
    assert (tmp_path / "logs" / "api.log").is_file()


PREFECT_LOGGING_ENVS = ("PREFECT_LOGGING_SETTINGS_PATH", "PREFECT_LOGGING_HANDLERS_FILE_FILENAME")


def _use_bundled_prefect_logging(
    monkeypatch: pytest.MonkeyPatch, installed: Path, tmp_path: Path
) -> None:
    # setenv first records the original state, so the values the worker sets are undone;
    # delenv(raising=False) alone records nothing for an unset variable.
    for name in PREFECT_LOGGING_ENVS:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setattr(start_worker, "_prefect_logging_yaml_path", lambda: tmp_path / "missing")
    monkeypatch.setattr(
        start_worker, "_local_prefect_logging_yaml_path", lambda: tmp_path / "no-checkout"
    )
    monkeypatch.setattr(start_worker, "BUNDLED_CONFIG_DIR", installed)


def test_the_worker_uses_the_bundled_prefect_logging_yaml(
    installed: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _use_bundled_prefect_logging(monkeypatch, installed, tmp_path)

    start_worker._configure_prefect_logging(tmp_path / "logs")

    configured = start_worker.os.environ["PREFECT_LOGGING_SETTINGS_PATH"]
    assert configured == str(installed / "app" / "logging" / "prefect.yaml")
    assert start_worker.os.environ["PREFECT_LOGGING_HANDLERS_FILE_FILENAME"] == str(
        tmp_path / "logs" / "prefect.log"
    )


@pytest.mark.parametrize("initially_set", [False, True])
def test_the_prefect_logging_variables_are_restored_after_the_test(
    installed: Path, tmp_path: Path, initially_set: bool
) -> None:
    with pytest.MonkeyPatch.context() as outer:
        for name in PREFECT_LOGGING_ENVS:
            if initially_set:
                outer.setenv(name, f"original-{name}")
            else:
                outer.setenv(name, "")
                outer.delenv(name)
        before = {name: os.environ.get(name) for name in PREFECT_LOGGING_ENVS}

        with pytest.MonkeyPatch.context() as inner:
            _use_bundled_prefect_logging(inner, installed, tmp_path)
            start_worker._configure_prefect_logging(tmp_path / "logs")
            assert all(name in os.environ for name in PREFECT_LOGGING_ENVS)

        assert {name: os.environ.get(name) for name in PREFECT_LOGGING_ENVS} == before

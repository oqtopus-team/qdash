from pathlib import Path

import pytest

from qdash.common.config.loader import ConfigLoader
from qdash.common.config.paths import CONFIG_DIR


def _write_yaml(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_load_settings_reads_app_yaml(monkeypatch, tmp_path):
    _write_yaml(tmp_path / "app" / "settings.yaml", "ui:\n  task_files:\n    sort_order: name\n")
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)
    ConfigLoader.clear_cache()

    assert ConfigLoader.load_settings() == {"ui": {"task_files": {"sort_order": "name"}}}

    ConfigLoader.clear_cache()


def test_load_settings_expands_environment_variables(monkeypatch, tmp_path):
    monkeypatch.setenv("QDASH_TASK_FILE_SORT_ORDER", "updated_at")
    _write_yaml(
        tmp_path / "app" / "settings.yaml",
        "ui:\n  task_files:\n    sort_order: ${QDASH_TASK_FILE_SORT_ORDER}\n",
    )
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)
    ConfigLoader.clear_cache()

    assert ConfigLoader.load_settings() == {"ui": {"task_files": {"sort_order": "updated_at"}}}

    ConfigLoader.clear_cache()


def test_load_plugins_reads_app_yaml(monkeypatch, tmp_path):
    _write_yaml(tmp_path / "app" / "plugins.yaml", "default_backend: qubex_emulator\n")
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)
    ConfigLoader.clear_cache()

    assert ConfigLoader.load_plugins() == {"default_backend": "qubex_emulator"}

    ConfigLoader.clear_cache()


def test_load_workflow_reads_workflow_yaml(monkeypatch, tmp_path):
    _write_yaml(
        tmp_path / "app" / "workflow.yaml",
        "github:\n  params_file_names:\n    - params.yaml\n",
    )
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)
    ConfigLoader.clear_cache()

    assert ConfigLoader.load_workflow() == {"github": {"params_file_names": ["params.yaml"]}}

    ConfigLoader.clear_cache()


def test_load_metrics_reads_domain_yaml(monkeypatch, tmp_path):
    _write_yaml(tmp_path / "domain" / "metrics.yaml", "qubit_metrics:\n  t1:\n    title: T1\n")
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)
    ConfigLoader.clear_cache()

    assert ConfigLoader.load_metrics() == {"qubit_metrics": {"t1": {"title": "T1"}}}

    ConfigLoader.clear_cache()


def test_load_agent_reads_agent_config_yaml(monkeypatch, tmp_path):
    _write_yaml(tmp_path / "agent" / "config.yaml", "enabled: true\n")
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)
    ConfigLoader.clear_cache()

    assert ConfigLoader.load_agent() == {"enabled": True}

    ConfigLoader.clear_cache()


def test_load_agent_merges_chat_and_evaluation_yaml(monkeypatch, tmp_path):
    _write_yaml(tmp_path / "agent" / "config.yaml", "enabled: true\n")
    _write_yaml(
        tmp_path / "agent" / "chat.yaml",
        "chat_models:\n  - provider: openai\n    name: gpt-5.4\n",
    )
    _write_yaml(
        tmp_path / "agent" / "evaluation.yaml",
        "analysis:\n  max_expected_images: 2\n",
    )
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)
    ConfigLoader.clear_cache()

    assert ConfigLoader.load_agent() == {
        "enabled": True,
        "chat_models": [{"provider": "openai", "name": "gpt-5.4"}],
        "analysis": {"max_expected_images": 2},
    }

    ConfigLoader.clear_cache()


def test_config_dir_follows_qdash_config_dir(monkeypatch, tmp_path):
    """A host worker reads its config tree from QDASH_CONFIG_DIR, without /app/config."""
    _write_yaml(tmp_path / "lab" / "app" / "settings.yaml", "ui:\n  theme: lab\n")
    monkeypatch.setenv("QDASH_CONFIG_DIR", str(tmp_path / "lab"))
    ConfigLoader.clear_cache()

    assert ConfigLoader.get_config_dir() == (tmp_path / "lab").resolve()
    assert ConfigLoader.load_settings() == {"ui": {"theme": "lab"}}

    ConfigLoader.clear_cache()


def test_a_replaced_config_dir_wins_over_qdash_config_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("QDASH_CONFIG_DIR", str(tmp_path / "lab"))
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path)

    assert ConfigLoader.get_config_dir() == tmp_path


def test_a_replaced_missing_config_dir_still_falls_back_to_the_repository(monkeypatch, tmp_path):
    monkeypatch.setenv("QDASH_CONFIG_DIR", str(tmp_path / "lab"))
    monkeypatch.setattr(ConfigLoader, "_CONFIG_DIR", tmp_path / "missing")

    assert ConfigLoader.get_config_dir() == ConfigLoader.LOCAL_CONFIG_DIR


@pytest.mark.parametrize("value", [None, "", "  "])
def test_config_dir_without_qdash_config_dir_keeps_the_fallback(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("QDASH_CONFIG_DIR", raising=False)
    else:
        monkeypatch.setenv("QDASH_CONFIG_DIR", value)
    expected = CONFIG_DIR if CONFIG_DIR.exists() else ConfigLoader.LOCAL_CONFIG_DIR

    assert ConfigLoader.get_config_dir() == expected

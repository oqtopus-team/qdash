"""ExecutionConfig resolves an omitted backend from the deployment's configuration."""

import pytest

from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
from qdash.workflow.execution.config import ExecutionConfig


def _config(**overrides: object) -> ExecutionConfig:
    return ExecutionConfig(
        username="alice",
        chip_id="chip-1",
        qids=["0"],
        execution_id="exec-1",
        project_id="project-1",
        **overrides,  # ty: ignore[invalid-argument-type]
    )


def test_omitted_backend_name_uses_default_backend_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "custom_sim")
    clear_plugins_config_cache()

    assert _config().backend_name == "custom_sim"


def test_default_backend_is_resolved_per_config_not_at_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "custom_sim")
    first = _config()
    monkeypatch.setenv("DEFAULT_BACKEND", "qubex_emulator")

    assert (first.backend_name, _config().backend_name) == ("custom_sim", "qubex_emulator")


def test_explicit_backend_name_wins_over_default_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEFAULT_BACKEND", "custom_sim")

    assert _config(backend_name="qubex").backend_name == "qubex"

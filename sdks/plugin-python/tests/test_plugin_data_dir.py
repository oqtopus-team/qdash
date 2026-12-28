"""Tests for ``qdash.plugin_sdk.resolve_plugin_data_dir``."""

from __future__ import annotations

from pathlib import Path

import pytest

from qdash.plugin_sdk import resolve_plugin_data_dir
from qdash.plugin_sdk.stability import PUBLIC_API_STABILITY


def test_is_a_stable_public_name() -> None:
    assert PUBLIC_API_STABILITY["resolve_plugin_data_dir"] == "stable"


def test_an_env_variable_naming_an_existing_path_wins(tmp_path: Path) -> None:
    configured = tmp_path / "repo"
    configured.mkdir()
    container = tmp_path / "container"
    container.mkdir()

    resolved = resolve_plugin_data_dir(
        "my-lab",
        env_name="CONFIG_PATH",
        container_path=container,
        environ={"CONFIG_PATH": str(configured), "QDASH_HOME": str(tmp_path / "home")},
    )

    assert resolved == configured.resolve()


def test_the_first_existing_of_several_env_variables_wins(tmp_path: Path) -> None:
    second = tmp_path / "second"
    second.mkdir()

    resolved = resolve_plugin_data_dir(
        "my-lab",
        env_name=("FIRST", "SECOND"),
        environ={"FIRST": str(tmp_path / "missing"), "SECOND": str(second)},
    )

    assert resolved == second.resolve()


def test_an_env_variable_naming_a_missing_path_is_skipped(tmp_path: Path) -> None:
    # Compose passes the host's CONFIG_PATH into containers, where only the mount exists.
    container = tmp_path / "container"
    container.mkdir()

    resolved = resolve_plugin_data_dir(
        "my-lab",
        env_name="CONFIG_PATH",
        container_path=container,
        environ={"CONFIG_PATH": "/host/only/qubex-config"},
    )

    assert resolved == container


def test_qdash_home_wins_over_the_container_path(tmp_path: Path) -> None:
    container = tmp_path / "container"
    container.mkdir()

    resolved = resolve_plugin_data_dir(
        "my-lab",
        env_name="CONFIG_PATH",
        container_path=container,
        repo_local_path=tmp_path / "repo",
        environ={"CONFIG_PATH": "", "QDASH_HOME": str(tmp_path / "home")},
    )

    assert resolved == (tmp_path / "home").resolve() / "data" / "plugins" / "my-lab"
    assert not resolved.exists()


def test_each_qdash_home_gets_its_own_directory(tmp_path: Path) -> None:
    first = resolve_plugin_data_dir("my-lab", environ={"QDASH_HOME": str(tmp_path / "a")})
    second = resolve_plugin_data_dir("my-lab", environ={"QDASH_HOME": str(tmp_path / "b")})

    assert first == (tmp_path / "a").resolve() / "data/plugins/my-lab"
    assert second == (tmp_path / "b").resolve() / "data/plugins/my-lab"


def test_an_existing_container_path_wins_over_the_repository_path(tmp_path: Path) -> None:
    container = tmp_path / "container"
    container.mkdir()

    resolved = resolve_plugin_data_dir(
        "my-lab", container_path=container, repo_local_path=tmp_path / "repo", environ={}
    )

    assert resolved == container


def test_the_repository_path_is_used_without_a_container(tmp_path: Path) -> None:
    resolved = resolve_plugin_data_dir(
        "my-lab",
        container_path=tmp_path / "missing",
        repo_local_path=Path("config/my-lab"),
        environ={},
    )

    assert resolved == Path("config/my-lab").resolve()


def test_a_missing_container_path_is_the_last_resort(tmp_path: Path) -> None:
    container = tmp_path / "missing"

    assert resolve_plugin_data_dir("my-lab", container_path=container, environ={}) == container


def test_without_any_location_the_xdg_data_home_is_used(tmp_path: Path) -> None:
    resolved = resolve_plugin_data_dir("my_lab", environ={"XDG_DATA_HOME": str(tmp_path)})

    assert resolved == tmp_path.resolve() / "qdash" / "data" / "plugins" / "my_lab"


def test_xdg_data_home_defaults_to_local_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))

    resolved = resolve_plugin_data_dir("my-lab", environ={"XDG_DATA_HOME": " "})

    assert resolved == tmp_path.resolve() / ".local/share/qdash/data/plugins/my-lab"


def test_the_process_environment_is_read_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QDASH_HOME", str(tmp_path))

    assert resolve_plugin_data_dir("my-lab") == tmp_path.resolve() / "data/plugins/my-lab"


@pytest.mark.parametrize(
    "plugin_id",
    ["", ".", "..", "../etc", "a/b", "a\\b", "/abs", "my-lab/..", "My-Lab", " my-lab", "a\x00b"],
)
def test_a_plugin_id_that_could_leave_the_plugins_directory_is_rejected(
    plugin_id: str, tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match="Invalid plugin id"):
        resolve_plugin_data_dir(plugin_id, environ={"QDASH_HOME": str(tmp_path)})


def test_a_non_string_plugin_id_is_rejected() -> None:
    with pytest.raises(ValueError, match="Invalid plugin id"):
        resolve_plugin_data_dir(None, environ={})  # ty: ignore[invalid-argument-type]


def test_a_qdash_home_is_used_as_given_spaces_included(tmp_path: Path) -> None:
    home = tmp_path / " spaced home "

    resolved = resolve_plugin_data_dir("my-lab", environ={"QDASH_HOME": str(home)})

    assert resolved == home.resolve() / "data" / "plugins" / "my-lab"
    assert resolved.parent.parent.parent.name == " spaced home "


def test_a_blank_qdash_home_is_unset(tmp_path: Path) -> None:
    container = tmp_path / "container"
    container.mkdir()

    resolved = resolve_plugin_data_dir(
        "my-lab", container_path=container, environ={"QDASH_HOME": "  "}
    )

    assert resolved == container


def test_tilde_in_qdash_home_expands_against_the_given_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "process-home"))
    environ = {"HOME": str(tmp_path / "given-home"), "QDASH_HOME": "~/qdash"}

    resolved = resolve_plugin_data_dir("my-lab", environ=environ)

    assert resolved == (tmp_path / "given-home").resolve() / "qdash/data/plugins/my-lab"


@pytest.mark.parametrize("value", ["~//qdash", "~///qdash/"])
def test_repeated_separators_after_a_tilde_keep_the_given_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "process-home"))
    environ = {"HOME": str(tmp_path / "given-home"), "QDASH_HOME": value}

    resolved = resolve_plugin_data_dir("my-lab", environ=environ)

    assert resolved == (tmp_path / "given-home").resolve() / "qdash/data/plugins/my-lab"


def test_tilde_in_an_env_variable_expands_against_the_given_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "process-home"))
    (tmp_path / "given-home" / "repo").mkdir(parents=True)
    environ = {"HOME": str(tmp_path / "given-home"), "MY_LAB_DATA": "~/repo"}

    resolved = resolve_plugin_data_dir("my-lab", env_name="MY_LAB_DATA", environ=environ)

    assert resolved == (tmp_path / "given-home" / "repo").resolve()


def test_the_xdg_fallback_uses_the_given_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "process-home"))

    resolved = resolve_plugin_data_dir("my-lab", environ={"HOME": str(tmp_path / "given")})

    assert resolved == (tmp_path / "given").resolve() / ".local/share/qdash/data/plugins/my-lab"


def test_tilde_in_xdg_data_home_expands_against_the_given_home(tmp_path: Path) -> None:
    environ = {"HOME": str(tmp_path), "XDG_DATA_HOME": "~/data"}

    resolved = resolve_plugin_data_dir("my-lab", environ=environ)

    assert resolved == tmp_path.resolve() / "data/qdash/data/plugins/my-lab"

"""Directory options and variables are exported as absolute paths."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from qdash.runtime.paths import (
    PathOverrides,
    apply_path_overrides,
    qdash_home,
    sdk_config_conflicts,
    sdk_config_dir,
    select_config_tree,
)


def test_overrides_resolve_against_the_given_directory(tmp_path: Path) -> None:
    env: dict[str, str] = {"QDASH_CONFIG_DIR": "/inherited"}
    resolved = apply_path_overrides(
        PathOverrides(config_dir="conf", log_dir="../logs", calib_data_dir=str(tmp_path / "c")),
        env,
        cwd=tmp_path / "work",
    )
    assert env == {
        "QDASH_CONFIG_DIR": str((tmp_path / "work" / "conf").resolve()),
        "QDASH_LOG_DIR": str((tmp_path / "logs").resolve()),
        "CALIB_DATA_PATH": str((tmp_path / "c").resolve()),
    }
    assert set(resolved) == set(env)


def test_inherited_relative_values_become_absolute(tmp_path: Path) -> None:
    env = {"QDASH_LOG_DIR": "logs", "CALIB_DATA_PATH": "  "}
    apply_path_overrides(PathOverrides(), env, cwd=tmp_path)
    assert env == {"QDASH_LOG_DIR": str((tmp_path / "logs").resolve()), "CALIB_DATA_PATH": "  "}


def test_unset_variables_stay_unset(tmp_path: Path) -> None:
    env: dict[str, str] = {}
    assert apply_path_overrides(PathOverrides(), env, cwd=tmp_path) == {}
    assert env == {}


def test_home_directory(tmp_path: Path) -> None:
    assert qdash_home({"QDASH_HOME": str(tmp_path / "home")}) == (tmp_path / "home").resolve()
    assert qdash_home({"XDG_DATA_HOME": str(tmp_path)}) == (tmp_path / "qdash").resolve()
    assert qdash_home({}) == (Path.home() / ".local" / "share" / "qdash").resolve()


def test_override_dir_and_backend_config_path_become_absolute(tmp_path: Path) -> None:
    env = {
        "QDASH_CONFIG_OVERRIDE_DIR": "/inherited",
        "QUBEX_CONFIG_PATH": "lab/qubex-config",
        "CONFIG_PATH": "lab/legacy-config",
    }
    resolved = apply_path_overrides(PathOverrides(config_override_dir="site"), env, cwd=tmp_path)
    assert env == {
        "QDASH_CONFIG_OVERRIDE_DIR": str((tmp_path / "site").resolve()),
        "QUBEX_CONFIG_PATH": str((tmp_path / "lab" / "qubex-config").resolve()),
        "CONFIG_PATH": str((tmp_path / "lab" / "legacy-config").resolve()),
    }
    assert set(resolved) == set(env)


@pytest.mark.parametrize(
    ("canonical", "legacy", "expected"),
    [
        ("dir", "other", ("QUBEX_CONFIG_PATH", "dir")),
        ("missing", "dir", ("CONFIG_PATH", "dir")),
        ("missing", "gone", ("QUBEX_CONFIG_PATH", "missing")),
        ("", "gone", ("CONFIG_PATH", "gone")),
        ("  ", "", None),
    ],
    ids=["canonical-dir", "legacy-dir", "neither-dir", "legacy-only", "unset"],
)
def test_the_config_tree_prefers_an_existing_directory(
    tmp_path: Path, canonical: str, legacy: str, expected: tuple[str, str] | None
) -> None:
    for name in ("dir", "other"):
        (tmp_path / name).mkdir()

    def absolute(value: str) -> str:
        return str(tmp_path / value) if value.strip() else value

    env = {"QUBEX_CONFIG_PATH": absolute(canonical), "CONFIG_PATH": absolute(legacy)}
    selected = select_config_tree(env)
    if expected is None:
        assert selected is None
    else:
        assert selected == (expected[0], str(tmp_path / expected[1]))


def test_every_extra_task_directory_becomes_absolute(tmp_path: Path) -> None:
    entries = ["tasks", " ", "/abs/tasks", "../more"]
    env: dict[str, str] = {"CALIB_TASKS_EXTRA_PATHS": os.pathsep.join(entries)}
    resolved = apply_path_overrides(PathOverrides(), env, cwd=tmp_path / "work")
    assert env["CALIB_TASKS_EXTRA_PATHS"].split(os.pathsep) == [
        str((tmp_path / "work" / "tasks").resolve()),
        str(Path("/abs/tasks").resolve()),
        str((tmp_path / "more").resolve()),
    ]
    assert "CALIB_TASKS_EXTRA_PATHS" not in resolved


def test_a_blank_extra_task_list_stays_as_it_is(tmp_path: Path) -> None:
    env = {"CALIB_TASKS_EXTRA_PATHS": f" {os.pathsep} "}
    apply_path_overrides(PathOverrides(), env, cwd=tmp_path)
    assert env == {"CALIB_TASKS_EXTRA_PATHS": f" {os.pathsep} "}


def test_sdk_config_dir_follows_xdg_config_home(tmp_path: Path) -> None:
    assert sdk_config_dir({"XDG_CONFIG_HOME": str(tmp_path)}) == (tmp_path / "qdash").resolve()
    assert sdk_config_dir({}) == (Path.home() / ".config" / "qdash").resolve()


def test_server_files_inside_the_sdk_config_dir_are_reported(tmp_path: Path) -> None:
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
        "QDASH_CONFIG_OVERRIDE_DIR": str(tmp_path / "xdg" / "qdash" / "config.d"),
    }
    warnings = sdk_config_conflicts(tmp_path / "xdg" / "qdash", env)
    assert [message.split()[0] for message in warnings] == [
        "QDASH_HOME",
        "QDASH_CONFIG_OVERRIDE_DIR",
    ]
    assert "config.toml" in warnings[0]


def test_server_files_elsewhere_are_not_reported(tmp_path: Path) -> None:
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
        "QDASH_CONFIG_OVERRIDE_DIR": str(tmp_path / "site"),
    }
    assert sdk_config_conflicts(tmp_path / "home", env) == []
    assert sdk_config_conflicts(None, {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}) == []


def test_the_agent_token_file_is_exported_as_an_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The API, started from another directory, must read the file the command was given."""
    env = {"AGENT_RUNTIME_TOKEN_FILE": "secrets/token"}
    resolved = apply_path_overrides(PathOverrides(), env, cwd=tmp_path)
    assert env == {"AGENT_RUNTIME_TOKEN_FILE": str((tmp_path / "secrets" / "token").resolve())}
    assert "AGENT_RUNTIME_TOKEN_FILE" not in resolved, "only directories are returned"

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    env = {"AGENT_RUNTIME_TOKEN_FILE": " ~/token "}
    apply_path_overrides(PathOverrides(), env, cwd=tmp_path)
    assert env["AGENT_RUNTIME_TOKEN_FILE"] == str((tmp_path / "home" / "token").resolve())


def test_an_agent_token_file_of_an_unknown_user_is_kept_for_validate(tmp_path: Path) -> None:
    unknown = "~qdash-no-such-user-xyz/token"
    env = {"AGENT_RUNTIME_TOKEN_FILE": unknown, "AGENT_RUNTIME_TOKEN": ""}
    apply_path_overrides(PathOverrides(), env, cwd=tmp_path)
    assert env["AGENT_RUNTIME_TOKEN_FILE"] == unknown

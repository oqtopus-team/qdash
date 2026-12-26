"""``--env-file`` adds a dotenv file's variables below the environment's own."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from qdash.runtime.env_file import EnvFileError, load_env_file

if TYPE_CHECKING:
    from pathlib import Path


def test_the_environment_wins_over_the_file(tmp_path: Path) -> None:
    env_file = tmp_path / "qdash.env"
    env_file.write_text(
        "# a comment\n"
        "MONGO_DB_NAME=from-file\n"
        "LOG_LEVEL=DEBUG\n"
        "EMPTY_IN_ENV=from-file\n"
        "UI_PORT=6000\n"
        "CLIENT_URL=http://localhost:${UI_PORT}\n"
        "NO_VALUE\n"
    )
    env = {"MONGO_DB_NAME": "from-env", "EMPTY_IN_ENV": ""}

    added = load_env_file(str(env_file), env)

    assert added == ["LOG_LEVEL", "UI_PORT", "CLIENT_URL"]
    assert env == {
        "MONGO_DB_NAME": "from-env",
        "EMPTY_IN_ENV": "",
        "LOG_LEVEL": "DEBUG",
        "UI_PORT": "6000",
        "CLIENT_URL": "http://localhost:6000",
    }


@pytest.mark.parametrize(
    ("name", "reason"), [("missing.env", "no such file"), (".", "is a directory")]
)
def test_a_missing_file_is_an_error(tmp_path: Path, name: str, reason: str) -> None:
    env: dict[str, str] = {}
    with pytest.raises(EnvFileError, match=reason):
        load_env_file(str(tmp_path / name), env)
    assert env == {}


def test_an_unreadable_file_is_an_error(tmp_path: Path) -> None:
    env_file = tmp_path / "binary.env"
    env_file.write_bytes(b"NAME=\xff\xfe\n")
    with pytest.raises(EnvFileError, match="cannot be read"):
        load_env_file(str(env_file), {})


def test_references_see_the_environment_before_the_file(tmp_path: Path) -> None:
    """A file value the environment overrides never reaches a reference to it."""
    env_file = tmp_path / "qdash.env"
    env_file.write_text("UI_PORT=5714\nCLIENT_URL=http://localhost:${UI_PORT}\n")
    env = {"UI_PORT": "6000"}

    assert load_env_file(str(env_file), env) == ["CLIENT_URL"]

    assert env == {"UI_PORT": "6000", "CLIENT_URL": "http://localhost:6000"}


def test_references_fall_back_to_earlier_file_values_and_defaults(tmp_path: Path) -> None:
    env_file = tmp_path / "qdash.env"
    env_file.write_text(
        "BASE=/srv/qdash\nCALIB_DATA_PATH=${BASE}/calib\nLOG_LEVEL=${QDASH_UNSET_LEVEL:-INFO}\n"
    )
    env: dict[str, str] = {}

    load_env_file(str(env_file), env)

    assert env == {"BASE": "/srv/qdash", "CALIB_DATA_PATH": "/srv/qdash/calib", "LOG_LEVEL": "INFO"}


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root can search any directory"
)
def test_a_file_in_an_unsearchable_directory_is_an_error(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "qdash.env").write_text("NAME=value\n")
    locked.chmod(0)
    try:
        with pytest.raises(EnvFileError, match="cannot be read"):
            load_env_file(str(locked / "qdash.env"), {})
    finally:
        locked.chmod(0o700)


def test_a_reassignment_builds_on_the_earlier_value(tmp_path: Path) -> None:
    env_file = tmp_path / "qdash.env"
    env_file.write_text("CALIB_DATA_PATH=/srv/qdash\nCALIB_DATA_PATH=${CALIB_DATA_PATH}/runs\n")
    env: dict[str, str] = {}

    assert load_env_file(str(env_file), env) == ["CALIB_DATA_PATH"]

    assert env == {"CALIB_DATA_PATH": "/srv/qdash/runs"}


def test_a_reassignment_still_ranks_below_the_environment(tmp_path: Path) -> None:
    env_file = tmp_path / "qdash.env"
    env_file.write_text(
        "CALIB_DATA_PATH=/srv/qdash\n"
        "CALIB_DATA_PATH=${CALIB_DATA_PATH}/runs\n"
        "LOG_DIR=${CALIB_DATA_PATH}/logs\n"
    )
    env = {"CALIB_DATA_PATH": "/from/shell"}

    assert load_env_file(str(env_file), env) == ["LOG_DIR"]

    assert env == {"CALIB_DATA_PATH": "/from/shell", "LOG_DIR": "/from/shell/logs"}


def test_an_unparsable_statement_is_skipped(tmp_path: Path) -> None:
    env_file = tmp_path / "qdash.env"
    env_file.write_text("GOOD=1\nthis is not an assignment\nALSO_GOOD=2\n")
    env: dict[str, str] = {}

    load_env_file(str(env_file), env)

    assert env == {"GOOD": "1", "ALSO_GOOD": "2"}


@pytest.mark.parametrize(
    ("shell", "file", "expected"),
    [
        ({"api_port": "6001"}, "API_PORT=7000\n", ("6001", [])),
        ({"API_PORT": "6001"}, "api_port=7000\n", ("6001", [])),
        ({"API_PORT": ""}, "api_port=7000\n", ("", [])),
        ({}, "api_port=7000\n", ("7000", ["API_PORT"])),
        ({}, "API_PORT=7000\napi_port=7001\n", ("7000", ["API_PORT"])),
    ],
)
def test_every_spelling_of_api_port_is_one_variable(
    tmp_path: Path, shell: dict[str, str], file: str, expected: tuple[str, list[str]]
) -> None:
    env_file = tmp_path / "qdash.env"
    env_file.write_text(file)
    env = dict(shell)

    added = load_env_file(str(env_file), env)

    assert (env, added) == ({"API_PORT": expected[0]}, expected[1])


@pytest.mark.parametrize("reference", ["API_PORT", "api_port"])
@pytest.mark.parametrize(
    ("shell", "file", "port"),
    [
        ({"api_port": "6001"}, "API_PORT=7000\n", "6001"),
        ({"API_PORT": "6001"}, "api_port=7000\n", "6001"),
        ({"api_port": "6001"}, "", "6001"),
        ({}, "API_PORT=7000\n", "7000"),
        ({}, "api_port=7000\n", "7000"),
        ({}, "API_PORT=7000\napi_port=7001\n", "7000"),
        ({}, "API_PORT=\napi_port=7001\n", "7001"),
        # Set but empty in the environment: kept, as for any other variable.
        ({"API_PORT": ""}, "api_port=7000\n", ""),
    ],
)
def test_references_to_api_port_see_the_value_that_is_kept(
    tmp_path: Path, shell: dict[str, str], file: str, port: str, reference: str
) -> None:
    env_file = tmp_path / "qdash.env"
    env_file.write_text(f"{file}CLIENT_URL=http://localhost:${{{reference}}}\n")
    env = dict(shell)

    load_env_file(str(env_file), env)

    assert env == {"API_PORT": port, "CLIENT_URL": f"http://localhost:{port}"}


def test_a_default_applies_only_without_any_spelling_of_api_port(tmp_path: Path) -> None:
    env_file = tmp_path / "qdash.env"
    env_file.write_text("CLIENT_URL=http://localhost:${API_PORT:-5715}\n")
    unset: dict[str, str] = {}
    lower = {"api_port": "6001"}

    load_env_file(str(env_file), unset)
    load_env_file(str(env_file), lower)

    assert unset == {"CLIENT_URL": "http://localhost:5715"}
    assert lower == {"API_PORT": "6001", "CLIENT_URL": "http://localhost:6001"}

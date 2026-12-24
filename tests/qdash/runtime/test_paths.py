"""Directory options and variables are exported as absolute paths."""

from __future__ import annotations

from pathlib import Path

from qdash.runtime.paths import PathOverrides, apply_path_overrides, qdash_home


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

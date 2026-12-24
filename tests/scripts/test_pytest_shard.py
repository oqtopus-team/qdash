"""The CI shards of the pytest suite: every test file runs on exactly one shard."""

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/pytest_shard.py"
REAL_ROOTS = ["tests", "clients/python/tests", "sdks/python/tests"]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("pytest_shard", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ps = _load()


def _run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - the repository's own script
        [sys.executable, str(SCRIPT), *args], cwd=cwd, capture_output=True, text=True, check=False
    )


@pytest.fixture
def suite(tmp_path: Path) -> Path:
    files = {
        "tests/infra/test_caddy_proxy.py": 10,
        "tests/a/test_small.py": 100,
        "tests/a/test_large.py": 90_000,
        "tests/b/test_thing.py": 30_000,
        # The pytest config collects test_*.py only.
        "tests/b/thing_test.py": 30_000,
        "tests/b/helper.py": 50_000,
        "tests/b/conftest.py": 50_000,
        "tests/__pycache__/test_cached.py": 10,
        "tests/.venv/lib/test_vendored.py": 10,
        "other/tests/test_other.py": 60_000,
    }
    for name, size in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#" * size)
    return tmp_path


def test_discovers_only_test_modules_outside_skipped_directories(suite: Path) -> None:
    assert ps.discover([suite / "tests", suite / "other/tests"], suite) == [
        "other/tests/test_other.py",
        "tests/a/test_large.py",
        "tests/a/test_small.py",
        "tests/b/test_thing.py",
        "tests/infra/test_caddy_proxy.py",
    ]


@pytest.mark.parametrize("total", [1, 2, 3, 5])
def test_shards_cover_every_file_exactly_once(suite: Path, total: int) -> None:
    files = ps.discover([suite / "tests", suite / "other/tests"], suite)

    split = ps.shards(files, total, suite)

    assert len(split) == total
    assert sorted(path for shard in split for path in shard) == files
    assert sum(len(shard) for shard in split) == len(files)
    assert split == ps.shards(list(reversed(files)), total, suite)


def test_the_caddy_tests_always_run_on_the_first_shard(suite: Path) -> None:
    files = ps.discover([suite / "tests"], suite)

    for total in (1, 2, 4):
        assert "tests/infra/test_caddy_proxy.py" in ps.shards(files, total, suite)[0]


def test_files_go_longest_first_to_the_least_loaded_shard(suite: Path) -> None:
    files = ps.discover([suite / "tests", suite / "other/tests"], suite)

    first, second = ps.shards(files, 2, suite)

    # The Caddy tests are measured at 13 s; the other files together are estimated at 6 s.
    assert first == ["tests/infra/test_caddy_proxy.py"]
    assert second == [
        "other/tests/test_other.py",
        "tests/a/test_large.py",
        "tests/a/test_small.py",
        "tests/b/test_thing.py",
    ]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--shard", "0", "--total", "2", "tests"], "between 1 and --total"),
        (["--shard", "3", "--total", "2", "tests"], "between 1 and --total"),
        (["--shard", "1", "--total", "0", "tests"], "between 1 and --total"),
        (["--shard", "1", "--total", "2", "missing"], "not a directory"),
        (["--shard", "1", "--total", "2", "tests/b/empty"], "no test files"),
        (["--shard", "6", "--total", "6", "tests"], "has no test files"),
    ],
)
def test_invalid_arguments_exit_2_with_a_message(
    suite: Path, args: list[str], message: str
) -> None:
    (suite / "tests/b/empty").mkdir()

    result = _run(suite, *args)

    assert result.returncode == 2
    assert message in result.stderr
    assert result.stdout == ""


def test_a_root_outside_the_working_directory_exits_2(
    suite: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    outside = tmp_path_factory.mktemp("outside")
    (outside / "test_far.py").write_text("")

    result = _run(suite, "--shard", "1", "--total", "1", str(outside))

    assert result.returncode == 2
    assert "not inside" in result.stderr
    assert result.stdout == ""


def test_non_integer_arguments_exit_2(suite: Path) -> None:
    assert _run(suite, "--shard", "one", "--total", "2", "tests").returncode == 2


def test_prints_one_posix_path_per_line(suite: Path) -> None:
    result = _run(suite, "--shard", "2", "--total", "2", "tests", "other/tests")

    assert result.returncode == 0
    assert (
        result.stdout.splitlines()
        == ps.shards(ps.discover([suite / "tests", suite / "other/tests"], suite), 2, suite)[1]
    )


def test_the_real_suite_is_split_into_two_disjoint_shards_covering_every_file() -> None:
    files = ps.discover([ROOT / root for root in REAL_ROOTS], ROOT)
    printed = [
        _run(ROOT, "--shard", str(shard), "--total", "2", *REAL_ROOTS).stdout.splitlines()
        for shard in (1, 2)
    ]

    assert not set(printed[0]) & set(printed[1])
    assert sorted(printed[0] + printed[1]) == files
    assert "tests/infra/test_caddy_proxy.py" in printed[0]
    assert Path(__file__).relative_to(ROOT).as_posix() in files

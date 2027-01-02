"""Run the GitHub Actions selector against a real merge checkout."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(  # noqa: S603 - fixed commands against a temporary repository
        [
            shutil.which("git") or "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=root,
        text=True,
    ).strip()


@pytest.fixture
def merge(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-b", "develop")
    (tmp_path / "scripts").mkdir()
    for name in ("check_fast.py", "ci_test_plan.py"):
        shutil.copy(ROOT / "scripts" / name, tmp_path / "scripts")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "base")
    _git(tmp_path, "switch", "-c", "topic")
    return tmp_path


def _plan(root: Path, *paths: str, **overrides: str) -> dict[str, str]:
    for path in paths:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).touch()
    _git(root, "add", ".")
    _git(root, "commit", "-m", "change")
    _git(root, "switch", "develop")
    _git(root, "merge", "--no-ff", "-m", "merge", "topic")
    output = root / "output"
    env = dict(
        os.environ,
        GITHUB_EVENT_NAME="pull_request",
        GITHUB_BASE_REF="develop",
        BASE_SHA=_git(root, "rev-parse", "HEAD^1"),
        HEAD_SHA=_git(root, "rev-parse", "HEAD^2"),
        GITHUB_OUTPUT=str(output),
    )
    subprocess.run(
        [sys.executable, "scripts/ci_test_plan.py"], cwd=root, env=env | overrides, check=True
    )
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


@pytest.mark.parametrize(
    "overrides",
    [
        {"GITHUB_EVENT_NAME": "push"},
        {"GITHUB_BASE_REF": "main"},
        {"BASE_SHA": "mismatch"},
        {"HEAD_SHA": ""},
    ],
)
def test_other_events_and_unverified_merges_keep_full_ci(
    merge: Path, overrides: dict[str, str]
) -> None:
    result = _plan(merge, "src/qdash/cli/main.py", **overrides)
    assert result["full"] == result["caddy"] == result["agent"] == "true"
    assert "plugins/qdash-slack/tests" in result["roots"]
    assert len(json.loads(result["offline"])) == 5


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/qdash/runtime/server.py", "tests/qdash/cli"),
        ("src/qdash/cli/main.py", "tests/qdash/runtime"),
        ("src/qdash/workflow/execution/job.py", "tests/compatibility"),
        ("src/qdash/common/units/quantity.py", "tests"),
        ("plugins/qdash-qubex/src/task.py", "plugins/qdash-qubex-emulator/tests"),
        ("plugins/qdash-qm/tests/test_plugin.py", "tests/infra/test_plugin_boundary_guardrails.py"),
    ],
)
def test_develop_shards_are_nonempty_and_disjoint(merge: Path, path: str, expected: str) -> None:
    result = _plan(merge, path)
    assert result["full"] == "false"
    assert expected in result["roots"].split()
    assert result["caddy"] == ("true" if expected == "tests" else "false")
    assert "plugins/qdash-slack" not in result["roots"]
    assert json.loads(result["offline"]) == (["qdash-qm"] if "qdash-qm" in path else [])
    shards = []
    for shard in ("1", "2"):
        files = subprocess.check_output(  # noqa: S603 - fixed local test sharder
            [
                sys.executable,
                "scripts/pytest_shard.py",
                "--shard",
                shard,
                "--total",
                "2",
                *result["roots"].split(),
            ],
            cwd=ROOT,
            text=True,
        ).splitlines()
        assert files
        shards.append(set(files))
    assert shards[0].isdisjoint(shards[1])


def test_ui_skips_agent_checks(merge: Path) -> None:
    assert _plan(merge, "ui/src/main.tsx")["agent"] == "false"


def test_mixed_unknown_path_restores_all_checks(merge: Path) -> None:
    result = _plan(merge, "ui/src/main.tsx", "src/qdash/cli/main.py", "uv.lock")
    assert result["full"] == result["agent"] == "true"


def test_feature_sources_include_their_own_tests_and_related_imports(merge: Path) -> None:
    result = _plan(
        merge,
        "ui/src/features/auth/Login.tsx",
        "ui/src/features/auth/__tests__/Login.test.tsx",
        "ui/src/features/chat/model.ts",
        "ui/src/features/chat/model.test.ts",
    )
    assert result["ui"] == "related"
    assert result["agent"] == "false"
    assert result["sources"].split() == [
        "src/features/auth/Login.tsx",
        "src/features/auth/__tests__/Login.test.tsx",
        "src/features/chat/model.test.ts",
        "src/features/chat/model.ts",
    ]


@pytest.mark.parametrize(
    "path",
    [
        "ui/src/features/uncovered/model.ts",
        "ui/src/routes/index.tsx",
        "ui/src/features/auth/style.css",
        "ui/src/features/auth/unsafe\nagent=true.ts",
        "ui/src/components/ui/Dialog.tsx",
    ],
)
def test_shared_or_uncovered_ui_changes_restore_both_shards(merge: Path, path: str) -> None:
    result = _plan(merge, "ui/src/features/auth/Login.test.tsx", path)
    assert result["ui"] == "all"
    assert not result["sources"]


@pytest.mark.parametrize(
    ("path", "ui", "tasks"),
    [
        ("agent-runtime/src/index.ts", "skip", "ci-agent-runtime"),
        ("packages/agent-ui-spec/src/index.ts", "all", "ci-agent-runtime"),
        ("clients/typescript/src/index.ts", "skip", "build-client-ts test-client-ts"),
        ("packages/pi-qdash/extensions/index.ts", "skip", "ci-pi-packages ci-agent-runtime"),
        ("packages/qdash-mcp/test/api.ts", "skip", "ci-pi-packages ci-agent-runtime"),
        (
            "sdks/typescript/src/index.ts",
            "skip",
            "check-sdk-ts-package ci-pi-packages ci-agent-runtime",
        ),
    ],
)
def test_package_consumers_run_on_develop(merge: Path, path: str, ui: str, tasks: str) -> None:
    result = _plan(merge, path)
    assert result["ui"] == ui
    assert result["tasks"] == tasks
    assert result["agent"] == "true"


def test_api_shards_keep_tach_tests_in_their_original_shard(merge: Path) -> None:
    service = "src/qdash/api/services/admin_bootstrap.py"
    result = _plan(merge, service)
    assert result["api_changes"] == service
    selected = set()
    for shard in ("1", "2"):
        command = [
            sys.executable,
            "scripts/pytest_shard.py",
            "--shard",
            shard,
            "--total",
            "2",
            *result["roots"].split(),
        ]
        original = subprocess.check_output(command, cwd=ROOT, text=True).splitlines()  # noqa: S603
        filtered = subprocess.check_output(  # noqa: S603 - fixed repository sharder
            [*command, "--api-changes", service], cwd=ROOT, text=True
        ).splitlines()
        assert filtered
        assert set(filtered) <= set(original)
        selected.update(filtered)
    assert "tests/qdash/api/services/test_admin_bootstrap.py" in selected
    assert "tests/infra/test_api_import_boundaries.py" in selected
    assert "tests/infra/test_xdist_groups.py" in selected
    assert len(selected) < len(list((ROOT / "tests/qdash/api").rglob("test_*.py")))

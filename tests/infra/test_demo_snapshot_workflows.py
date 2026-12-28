"""demo-snapshot-weekly.yml records the static demo's API snapshot; deploy-pages.yml reuses it.

A push to develop only builds the UI from the newest `demo-snapshot` artifact. deploy-pages.yml
records the snapshot itself when no trusted, unexpired artifact exists, when the snapshot script
changed since it was recorded, or when a manual run asks for a fresh one. The weekly run
dispatches deploy-pages.yml with its own run ID instead of being a `workflow_run` trigger, so the
deployment, which holds the Pages token, never consumes the payload of another run (it reads only
the conclusion of the Release run that triggers it after a tag); it verifies
the named run itself, after waiting for it to complete.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WEEKLY = REPO_ROOT / ".github/workflows/demo-snapshot-weekly.yml"
DEPLOY = REPO_ROOT / ".github/workflows/deploy-pages.yml"
ARTIFACT = "demo-snapshot"
SNAPSHOT_SCRIPT = "scripts/generate_demo_snapshot.py"
RECORD_COMMAND = f"uv run --no-sync python {SNAPSHOT_SCRIPT} --timeout 600"
SHA_PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
FALLBACK = "${{ steps.snapshot.outputs.hit != 'true' }}"


def _load(path: Path) -> dict[Any, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), path
    return data


def _triggers(path: Path) -> dict[str, Any]:
    # PyYAML reads the bare key `on` as the boolean True.
    return _load(path)[True]


def _steps(path: Path, job: str) -> list[dict[str, Any]]:
    return _load(path)["jobs"][job]["steps"]


def _step(path: Path, job: str, name: str) -> dict[str, Any]:
    (step,) = [step for step in _steps(path, job) if step.get("name") == name]
    return step


def _names(path: Path, job: str) -> list[str]:
    return [str(step.get("name")) for step in _steps(path, job)]


def _uses_step(path: Path, job: str, action: str) -> dict[str, Any]:
    (step,) = [step for step in _steps(path, job) if str(step.get("uses", "")).startswith(action)]
    return step


def test_both_workflows_grant_nothing_at_the_top_level() -> None:
    for path in (WEEKLY, DEPLOY):
        assert _load(path)["permissions"] == {}, path


def test_every_action_is_pinned_to_a_commit() -> None:
    for path in (WEEKLY, DEPLOY):
        for job in _load(path)["jobs"].values():
            for step in job.get("steps", []):
                if "uses" in step:
                    assert SHA_PINNED.match(step["uses"]), (path, step["uses"])


def test_the_weekly_workflow_records_develop_on_a_schedule() -> None:
    weekly = _load(WEEKLY)
    assert weekly["name"] == "Demo snapshot (weekly)"
    assert _triggers(WEEKLY)["schedule"] == [{"cron": "0 1 * * 1"}]
    assert "workflow_dispatch" in _triggers(WEEKLY)
    assert weekly["concurrency"]["cancel-in-progress"] is False

    record = weekly["jobs"]["record"]
    assert record["permissions"] == {"contents": "read"}
    checkout = _uses_step(WEEKLY, "record", "actions/checkout@")
    # The run's head_sha, which deploy-pages.yml compares, not wherever develop has moved since.
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    assert checkout["with"]["persist-credentials"] is False
    assert _uses_step(WEEKLY, "record", "astral-sh/setup-uv@")["with"]["enable-cache"] is False
    assert _step(WEEKLY, "record", "Record the API snapshot")["run"] == RECORD_COMMAND


def test_the_weekly_artifact_outlives_the_gap_between_runs() -> None:
    upload = _uses_step(WEEKLY, "record", "actions/upload-artifact@")["with"]
    assert upload["name"] == ARTIFACT
    assert upload["path"] == "ui/.demo-data"
    assert upload["if-no-files-found"] == "error"
    # upload-artifact skips hidden paths, and the snapshot directory is one.
    assert upload["include-hidden-files"] is True
    assert upload["retention-days"] >= 14
    assert upload["retention-days"] == 30


def test_only_a_develop_run_republishes_pages_by_a_dispatch() -> None:
    publish = _load(WEEKLY)["jobs"]["publish"]
    assert publish["needs"] == "record"
    assert publish["if"] == "${{ github.ref == 'refs/heads/develop' }}"
    assert publish["permissions"] == {"actions": "write"}
    (step,) = publish["steps"]
    assert "uses" not in step
    dispatch = (
        f'gh workflow run {DEPLOY.name} --ref develop -f snapshot_run_id="${{GITHUB_RUN_ID}}"'
    )
    # A failed dispatch must not fail the run, which would disqualify the snapshot it recorded.
    assert step["run"].startswith(f"if ! {dispatch}; then\n")
    assert "::warning " in step["run"]
    assert "exit 1" not in step["run"]

    triggers = _triggers(DEPLOY)
    # A tag push would run the workflow file of the tagged commit, which may predate the demo.
    assert triggers["push"] == {"branches": ["develop"]}
    refresh = triggers["workflow_dispatch"]["inputs"]["refresh_demo_snapshot"]
    assert refresh["type"] == "boolean"
    assert refresh["default"] is False
    run_id = triggers["workflow_dispatch"]["inputs"]["snapshot_run_id"]
    assert run_id["type"] == "string"
    assert run_id["default"] == ""


def test_a_release_deploys_develop_with_the_workflow_of_the_default_branch() -> None:
    release = _load(REPO_ROOT / ".github/workflows/release.yaml")
    assert _triggers(DEPLOY)["workflow_run"] == {
        "workflows": [release["name"]],
        "types": ["completed"],
    }
    succeeded = (
        "github.event_name != 'workflow_run' || github.event.workflow_run.conclusion == 'success'"
    )
    jobs = _load(DEPLOY)["jobs"]
    assert jobs["demo"]["if"] == f"${{{{ {succeeded} }}}}"
    assert jobs["build"]["if"] == f"${{{{ !cancelled() && ({succeeded}) }}}}"
    for job in ("demo", "build"):
        checkout = _uses_step(DEPLOY, job, "actions/checkout@")["with"]
        assert (
            checkout["ref"]
            == "${{ github.event_name == 'workflow_run' && 'develop' || github.ref }}"
        )
        assert checkout["fetch-depth"] == 0


def test_only_the_demo_job_may_read_other_runs() -> None:
    jobs = _load(DEPLOY)["jobs"]
    assert jobs["demo"]["permissions"] == {"contents": "read", "actions": "read"}
    assert jobs["demo"]["continue-on-error"] is True
    for name, job in jobs.items():
        if name != "demo":
            assert "actions" not in job["permissions"], name


def test_the_deployment_downloads_only_a_trusted_unexpired_snapshot() -> None:
    step = _step(DEPLOY, "demo", "Download weekly demo snapshot")
    assert step["id"] == "snapshot"
    assert step["if"] == "${{ inputs.refresh_demo_snapshot != true }}"
    # A failure here must fall back to recording, never fail the demo.
    assert step["continue-on-error"] is True
    assert step["env"]["ARTIFACT"] == ARTIFACT
    assert step["env"]["SNAPSHOT_WORKFLOW"] == WEEKLY.name
    assert step["env"]["SNAPSHOT_SCRIPT"] == SNAPSHOT_SCRIPT
    # The input reaches the script through the environment, never as interpolated shell text.
    assert step["env"]["SNAPSHOT_RUN_ID"] == "${{ inputs.snapshot_run_id }}"
    assert "inputs." not in step["run"]

    script = step["run"]
    assert "-f branch=develop -f status=success" in script
    assert 'select(.head_branch == "develop" and .conclusion == "success")' in script
    assert 'select(.event == "schedule" or .event == "workflow_dispatch")' in script
    assert "select(.head_repository.full_name == $ENV.GH_REPO)" in script
    assert "select(.name == $ENV.ARTIFACT and .expired == false)" in script
    assert 'git diff --quiet "$head_sha" HEAD -- "$SNAPSHOT_SCRIPT"' in script
    assert 'gh run download "$run_id" --repo "$GH_REPO" --name "$ARTIFACT"' in script
    # The download lands outside ui/.demo-data, which only a validated snapshot replaces.
    assert '--dir "$download"' in script
    assert script.index("jq -r '.schema'") < script.index('mv "$download" ui/.demo-data')
    assert script.rstrip().endswith('echo "hit=true" >> "$GITHUB_OUTPUT"')


def test_the_deployment_records_a_snapshot_when_none_is_reused() -> None:
    names = _names(DEPLOY, "demo")
    fallback = ["Install uv", "Install Python dependencies", "Record the API snapshot"]
    for name in fallback:
        assert _step(DEPLOY, "demo", name)["if"] == FALLBACK, name
    assert _step(DEPLOY, "demo", "Record the API snapshot")["run"] == RECORD_COMMAND

    build = names.index("Build the static demo")
    assert names.index("Download weekly demo snapshot") < names.index("Install uv")
    assert all(names.index(name) < build for name in fallback)
    for name in ("Install UI dependencies", "Build the static demo", "Upload the static demo"):
        assert "if" not in _step(DEPLOY, "demo", name), name


def test_the_ui_build_needs_no_python_toolchain() -> None:
    assert (
        _step(DEPLOY, "demo", "Install UI dependencies")["run"] == "bun install --frozen-lockfile"
    )
    for step in _steps(DEPLOY, "demo"):
        if "uv " in str(step.get("run", "")) or "setup-uv" in str(step.get("uses", "")):
            assert step["if"] == FALLBACK, step.get("name")


# Behavior of the download step, run with a stand-in `gh` that applies its --jq filters with jq.

FAKE_GH = """
import json, os, re, subprocess, sys

state_path = os.environ["FAKE_GH_STATE"]
with open(state_path) as handle:
    state = json.load(handle)
args = sys.argv[1:]
state["calls"].append(args)


def finish(code):
    with open(state_path, "w") as handle:
        json.dump(state, handle)
    sys.exit(code)


def flag(name):
    return args[args.index(name) + 1] if name in args else None


if args[:2] == ["run", "download"]:
    manifest = state["downloads"].get(args[2])
    if manifest is None:
        finish(1)
    os.makedirs(flag("--dir"), exist_ok=True)
    with open(os.path.join(flag("--dir"), "manifest.json"), "w") as handle:
        json.dump(manifest, handle)
    finish(0)

endpoint = next(arg for arg in args[1:] if arg.startswith("repos/"))
body = None
if match := re.fullmatch(r"repos/[^/]+/[^/]+/actions/runs/(\\d+)/artifacts\\?.*", endpoint):
    body = {"artifacts": state["artifacts"].get(match[1], [])}
elif match := re.fullmatch(r"repos/[^/]+/[^/]+/actions/runs/(\\d+)", endpoint):
    reads = state["runs"].get(match[1])
    if reads:
        body = reads.pop(0) if len(reads) > 1 else reads[0]
elif re.fullmatch(r"repos/[^/]+/[^/]+/actions/workflows/[^/]+/runs", endpoint):
    body = {"workflow_runs": state["listing"]}
if body is None:
    sys.stderr.write("gh: Not Found (HTTP 404)\\n")
    finish(1)
text = json.dumps(body)
if (jq := flag("--jq")) is not None:
    text = subprocess.run(["jq", "-r", jq], input=text, capture_output=True, text=True, check=True).stdout
sys.stdout.write(text)
finish(0)
"""
REPO = "example/qdash"
SCHEMA = "qdash-demo-snapshot-v1"
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def _run(*, run_id: str = "42", **overrides: Any) -> dict[str, Any]:
    run = {
        "id": int(run_id),
        "path": ".github/workflows/demo-snapshot-weekly.yml",
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
        "head_branch": "develop",
        "event": "schedule",
        "status": "completed",
        "conclusion": "success",
    }
    run.update(overrides)
    return run


def _artifact(*, expired: bool = False) -> dict[str, Any]:
    return {"name": ARTIFACT, "expired": expired}


class Checkout:
    """A checkout holding the snapshot script, with a stand-in `gh` on PATH."""

    def __init__(self, root: Path) -> None:
        bash, git = shutil.which("bash"), shutil.which("git")
        if bash is None or git is None or shutil.which("jq") is None:
            pytest.skip("the download step needs bash, git, and jq")
        self.bash, self.git = bash, git
        self.root = root / "checkout"
        self.temp = root / "runner"
        self.bin = root / "bin"
        self.state = root / "gh-state.json"
        for directory in (self.root / "scripts", self.root / "ui", self.temp, self.bin):
            directory.mkdir(parents=True)
        gh = self.bin / "gh"
        gh.write_text(f"#!{sys.executable}\n{FAKE_GH}", encoding="utf-8")
        gh.chmod(0o755)
        self._git("init", "--quiet")
        self.head_sha = self.commit(f'MANIFEST_SCHEMA = "{SCHEMA}"\n')

    def _git(self, *args: str) -> str:
        return subprocess.run(  # noqa: S603 - git on a temporary repository
            [self.git, *args],
            cwd=self.root,
            env={**os.environ, **GIT_ENV},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def commit(self, script: str) -> str:
        (self.root / SNAPSHOT_SCRIPT).write_text(script, encoding="utf-8")
        self._git("add", SNAPSHOT_SCRIPT)
        self._git("commit", "--quiet", "--no-verify", "-m", "snapshot script")
        return self._git("rev-parse", "HEAD")

    def download(
        self,
        *,
        snapshot_run_id: str = "",
        runs: dict[str, list[dict[str, Any]]] | None = None,
        listing: list[dict[str, Any]] | None = None,
        artifacts: dict[str, list[dict[str, Any]]] | None = None,
        downloads: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
        self.state.write_text(
            json.dumps(
                {
                    "calls": [],
                    "runs": runs or {},
                    "listing": listing or [],
                    "artifacts": artifacts or {},
                    "downloads": downloads or {},
                }
            ),
            encoding="utf-8",
        )
        step = _step(DEPLOY, "demo", "Download weekly demo snapshot")
        literal = {key: str(value) for key, value in step["env"].items() if "${{" not in str(value)}
        env = {
            **os.environ,
            **literal,
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "FAKE_GH_STATE": str(self.state),
            "GH_REPO": REPO,
            "SNAPSHOT_RUN_ID": snapshot_run_id,
            "WAIT_SECONDS": "0",
            "RUNNER_TEMP": str(self.temp),
            "GITHUB_OUTPUT": str(self.temp / "output"),
            "GITHUB_STEP_SUMMARY": str(self.temp / "summary"),
            "GITHUB_SERVER_URL": "https://github.com",
        }
        result = subprocess.run(  # noqa: S603 - the workflow's own step against a stand-in gh
            [self.bash, "-c", step["run"]],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        recorded = json.loads(self.state.read_text(encoding="utf-8"))["calls"]
        calls = [[str(arg) for arg in call] for call in recorded]
        return result, calls

    @property
    def hit(self) -> bool:
        output = self.temp / "output"
        return output.exists() and "hit=true" in output.read_text(encoding="utf-8")

    @property
    def snapshot(self) -> Path:
        return self.root / "ui/.demo-data/manifest.json"

    def manifest(self) -> dict[str, Any]:
        return {"schema": SCHEMA, "generatedAt": "2026-12-28T01:00:00+00:00", "entries": {}}


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    return Checkout(tmp_path)


def _downloaded(calls: list[list[str]]) -> list[str]:
    return [call[2] for call in calls if call[:2] == ["run", "download"]]


def test_a_named_run_is_reused_once_it_completes(checkout: Checkout) -> None:
    sha = checkout.head_sha
    in_progress = _run(head_sha=sha, status="in_progress", conclusion=None)
    result, calls = checkout.download(
        snapshot_run_id="42",
        runs={"42": [in_progress, in_progress, _run(head_sha=sha)]},
        # A search for successful runs would pick last week's snapshot instead.
        listing=[_run(run_id="7", head_sha=sha)],
        artifacts={"42": [_artifact()], "7": [_artifact()]},
        downloads={"42": checkout.manifest(), "7": checkout.manifest()},
    )
    assert result.returncode == 0, result.stderr
    assert checkout.hit
    assert json.loads(checkout.snapshot.read_text(encoding="utf-8"))["schema"] == SCHEMA
    assert _downloaded(calls) == ["42"]
    assert sum(call[1:2] == [f"repos/{REPO}/actions/runs/42"] for call in calls) == 3
    assert not any("workflows/" in " ".join(call) for call in calls)


@pytest.mark.parametrize(
    "overrides",
    [
        {"path": ".github/workflows/other.yml"},
        {"repository": {"full_name": "fork/qdash"}},
        {"head_repository": {"full_name": "fork/qdash"}},
        {"head_branch": "feature/demo"},
        {"event": "push"},
        {"event": "pull_request"},
        {"conclusion": "failure"},
        {"status": "in_progress", "conclusion": None},
    ],
    ids=[
        "other-workflow",
        "other-repository",
        "fork-head",
        "other-branch",
        "push-event",
        "pull-request-event",
        "failed",
        "never-completes",
    ],
)
def test_a_named_run_that_fails_verification_is_recorded_again(
    checkout: Checkout, overrides: dict[str, Any]
) -> None:
    result, calls = checkout.download(
        snapshot_run_id="42",
        runs={"42": [_run(head_sha=checkout.head_sha, **overrides)]},
        artifacts={"42": [_artifact()]},
        downloads={"42": checkout.manifest()},
    )
    assert result.returncode == 0, result.stderr
    assert "::notice title=Demo snapshot::" in result.stdout
    assert not checkout.hit
    assert not checkout.snapshot.exists()
    assert _downloaded(calls) == []


@pytest.mark.parametrize("run_id", ["42; touch pwned", "../42", "-1", "4 2"])
def test_a_named_run_id_must_be_a_number(checkout: Checkout, run_id: str) -> None:
    result, calls = checkout.download(snapshot_run_id=run_id)
    assert result.returncode == 0, result.stderr
    assert not checkout.hit
    assert calls == []
    assert not (checkout.root / "pwned").exists()


def test_a_named_run_with_an_expired_artifact_is_recorded_again(checkout: Checkout) -> None:
    result, calls = checkout.download(
        snapshot_run_id="42",
        runs={"42": [_run(head_sha=checkout.head_sha)]},
        artifacts={"42": [_artifact(expired=True)]},
        downloads={"42": checkout.manifest()},
    )
    assert result.returncode == 0, result.stderr
    assert not checkout.hit
    assert _downloaded(calls) == []


def test_without_a_named_run_the_newest_unexpired_snapshot_is_reused(checkout: Checkout) -> None:
    sha = checkout.head_sha
    result, calls = checkout.download(
        listing=[
            _run(run_id="9", head_sha=sha, event="push"),
            _run(run_id="8", head_sha=sha),
            _run(run_id="7", head_sha=sha),
        ],
        artifacts={"9": [_artifact()], "8": [_artifact(expired=True)], "7": [_artifact()]},
        downloads={"9": checkout.manifest(), "7": checkout.manifest()},
    )
    assert result.returncode == 0, result.stderr
    assert checkout.hit
    assert _downloaded(calls) == ["7"]


def test_a_snapshot_of_another_script_version_is_recorded_again(checkout: Checkout) -> None:
    recorded = checkout.head_sha
    checkout.commit(f'MANIFEST_SCHEMA = "{SCHEMA}"\nCHANGED = True\n')
    result, calls = checkout.download(
        snapshot_run_id="42",
        runs={"42": [_run(head_sha=recorded)]},
        artifacts={"42": [_artifact()]},
        downloads={"42": checkout.manifest()},
    )
    assert result.returncode == 0, result.stderr
    assert f"{SNAPSHOT_SCRIPT} changed since run 42" in result.stdout
    assert not checkout.hit
    assert _downloaded(calls) == []


def test_a_download_without_the_expected_manifest_is_discarded(checkout: Checkout) -> None:
    result, _ = checkout.download(
        snapshot_run_id="42",
        runs={"42": [_run(head_sha=checkout.head_sha)]},
        artifacts={"42": [_artifact()]},
        downloads={"42": {"schema": "another-schema"}},
    )
    assert result.returncode == 0, result.stderr
    assert not checkout.hit
    assert not checkout.snapshot.exists()

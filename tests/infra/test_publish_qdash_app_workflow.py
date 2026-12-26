"""publish-qdash-app.yml publishes the qdash-app server distribution with Trusted Publishing.

It reuses the release boundary of publish-qdash-client.yml: the build job verifies the
TypeScript pipeline's release record with default-branch scripts before it checks out the
triggering commit, and holds no id-token; the publish jobs hold the id-token and run no
repository code. The build bundles the web UI, verifies the artifacts and a wheel rebuilt from
the sdist, and smoke-tests the wheel in a clean virtual environment before anything uploads.
publish-qdash-client.yml keeps publishing qdash-client, qdash-sdk, and qdash-plugin-sdk alone.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github/workflows/publish-qdash-app.yml"
CLIENT_WORKFLOW = REPO_ROOT / ".github/workflows/publish-qdash-client.yml"
VERIFY_SCRIPT = "scripts/verify_qdash_app_dist.py"
PUBLISH_JOBS = ("publish", "publish-testpypi")
TRUSTED_RELEASE = (
    'node .github/scripts/client-release.mjs --pypi "$RUNNER_TEMP/release/release.json"'
)
PYPI_PUBLISH = "pypa/gh-action-pypi-publish@"


def _load(path: Path) -> dict[Any, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), path
    return data


def _workflow() -> dict[Any, Any]:
    return _load(WORKFLOW)


def _triggers() -> dict[str, Any]:
    # PyYAML reads the bare key `on` as the boolean True.
    return _workflow()[True]


def _jobs() -> dict[str, Any]:
    return _workflow()["jobs"]


def _steps(job: str) -> list[dict[str, Any]]:
    return _jobs()[job]["steps"]


def _step(job: str, name: str) -> dict[str, Any]:
    (step,) = [step for step in _steps(job) if step.get("name") == name]
    return step


def _index(job: str, name: str) -> int:
    return [step.get("name") for step in _steps(job)].index(name)


def _uses(step: dict[str, Any]) -> str:
    return str(step.get("uses", ""))


def test_the_workflow_is_named_for_trusted_publishing() -> None:
    assert _workflow()["name"] == "Publish qdash-app"
    assert _workflow()["permissions"] == {"contents": "read"}


def test_pull_requests_validate_every_input_of_the_distribution() -> None:
    pull_request = _triggers()["pull_request"]
    assert pull_request["branches"] == ["develop"]
    assert set(pull_request["paths"]) >= {
        "src/qdash/**",
        "ui/**",
        "packages/agent-ui-spec/**",
        "config/agent/**",
        "config/app/**",
        "config/domain/**",
        "hatch_build.py",
        "pyproject.toml",
        "uv.lock",
        VERIFY_SCRIPT,
        ".github/scripts/client-release*",
        ".github/workflows/publish-qdash-app.yml",
    }


def test_releases_follow_the_typescript_pipeline() -> None:
    assert _triggers()["workflow_run"] == {
        "workflows": ["Publish TypeScript packages"],
        "types": ["completed"],
    }
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "# arbitre ignore=dangerous-triggers\n  workflow_run:" in text


def test_a_manual_run_checks_or_publishes_to_testpypi() -> None:
    target = _triggers()["workflow_dispatch"]["inputs"]["publish_target"]
    assert target["type"] == "choice"
    assert target["default"] == "check"
    assert target["options"] == ["check", "testpypi"]


def test_the_build_job_holds_no_id_token() -> None:
    build = _jobs()["build"]
    # Only the channel gates publication; arbitre rejects an output no job reads.
    assert set(build["outputs"]) == {"channel"}
    assert build["permissions"] == {"contents": "read", "actions": "read"}
    assert "id-token" not in str(build)


def test_the_release_source_is_verified_before_the_commit_is_checked_out() -> None:
    trusted = _step("build", "Checkout release scripts")
    assert trusted["with"]["path"] == "trusted"
    assert trusted["with"]["sparse-checkout"] == ".github"
    assert trusted["with"]["persist-credentials"] is False
    assert "ref" not in trusted["with"], "release scripts must come from the default branch"

    tests = _step("build", "Test release versioning")
    assert tests["run"] == "node --test .github/scripts/client-release.test.mjs"
    assert tests["working-directory"] == "trusted"

    record = _step("build", "Download release record")
    assert record["if"] == "github.event_name == 'workflow_run'"
    assert record["with"]["name"] == "qdash-client-release"
    assert record["with"]["run-id"] == "${{ github.event.workflow_run.id }}"

    release = _step("build", "Verify release source")
    assert release["id"] == "release"
    assert release["if"] == "github.event_name == 'workflow_run'"
    assert release["working-directory"] == "trusted"
    assert release["run"] == TRUSTED_RELEASE

    source = _step("build", "Checkout code")
    assert source["with"]["ref"] == "${{ github.event.workflow_run.head_sha || github.sha }}"
    assert source["with"]["fetch-depth"] == 0
    assert source["with"]["persist-credentials"] is False
    assert _index("build", "Verify release source") < _index("build", "Checkout code")


def test_validation_builds_take_a_check_version() -> None:
    check = _step("build", "Set validation version")
    assert check["if"] == "github.event_name != 'workflow_run'"
    assert check["working-directory"] == "source"
    assert check["run"] == "node .github/scripts/client-release.mjs --python"


def test_the_ui_is_built_and_required_before_the_wheel() -> None:
    ui = _step("build", "Build web UI")
    assert "bun install --frozen-lockfile" in ui["run"]
    assert "bun run --cwd ui build" in ui["run"]
    assert any("oven-sh/setup-bun@" in _uses(step) for step in _steps("build"))
    assert _index("build", "Build web UI") < _index("build", "Build packages")

    build = _step("build", "Build packages")
    assert build["env"]["QDASH_REQUIRE_UI_BUILD"] == "1"
    version = "${{ steps.release.outputs.version || steps.check.outputs.version }}"
    assert build["env"]["SETUPTOOLS_SCM_PRETEND_VERSION"] == version
    run = build["run"]
    assert "uv build --package qdash-app --out-dir dist" in run
    # The SDK wheels serve the smoke test only and never reach the uploaded dist/.
    assert "uv build --wheel --package qdash-sdk --out-dir local-deps" in run
    assert "uv build --wheel --package qdash-plugin-sdk --out-dir local-deps" in run
    assert "--package qdash-sdk --out-dir dist" not in run
    assert "--package qdash-plugin-sdk --out-dir dist" not in run


def test_artifacts_and_a_clean_install_are_verified_before_upload() -> None:
    artifacts = _step("build", "Verify built artifacts")
    assert f"{VERIFY_SCRIPT} artifacts" in artifacts["run"]
    assert '--dist dist --version "$APP_VERSION"' in artifacts["run"]

    smoke = _step("build", "Smoke-test in a clean virtual environment")
    assert f"{VERIFY_SCRIPT} smoke" in smoke["run"]
    assert "--local-deps local-deps" in smoke["run"]

    upload = _step("build", "Upload qdash-app artifact")
    assert upload["with"] == {
        "name": "qdash-app-dist",
        "path": "source/dist/qdash_app-*",
        "if-no-files-found": "error",
    }
    assert (
        _index("build", "Build packages")
        < _index("build", "Verify built artifacts")
        < _index("build", "Smoke-test in a clean virtual environment")
        < _index("build", "Upload qdash-app artifact")
    )


def test_the_verifier_rebuilds_the_wheel_from_the_sdist() -> None:
    text = (REPO_ROOT / VERIFY_SCRIPT).read_text(encoding="utf-8")
    assert '"QDASH_REQUIRE_UI_BUILD": "1"' in text
    assert "def rebuild_from_sdist(" in text
    assert "--ephemeral" in text
    assert '"server", "start"' in text


@pytest.mark.parametrize("job", PUBLISH_JOBS)
def test_publish_jobs_run_no_repository_code(job: str) -> None:
    spec = _jobs()[job]
    assert spec["needs"] == "build"
    assert spec["permissions"] == {"contents": "read", "id-token": "write"}
    steps = spec["steps"]
    assert not [step for step in steps if "actions/checkout" in _uses(step)]
    assert not [step for step in steps if "run" in step]
    download, publish = steps
    assert "actions/download-artifact@" in _uses(download)
    assert download["with"] == {"name": "qdash-app-dist", "path": "dist"}
    assert _uses(publish).startswith(PYPI_PUBLISH)
    assert publish["with"]["packages-dir"] == "dist"
    assert publish["with"]["skip-existing"] is True


def test_pypi_publishes_only_verified_releases() -> None:
    publish = _jobs()["publish"]
    condition = " ".join(publish["if"].split())
    assert condition == (
        "github.event_name == 'workflow_run' && "
        "(needs.build.outputs.channel == 'latest' || needs.build.outputs.channel == 'beta')"
    )
    assert "repository-url" not in publish["steps"][1]["with"]


def test_testpypi_publishes_only_on_request_from_trusted_refs() -> None:
    """Commit-count versions of feature branches could collide with develop's on TestPyPI."""
    publish = _jobs()["publish-testpypi"]
    assert " ".join(publish["if"].split()) == (
        "github.event_name == 'workflow_dispatch' && inputs.publish_target == 'testpypi' && "
        "(github.ref == 'refs/heads/develop' || github.ref == 'refs/heads/main' || "
        "startsWith(github.ref, 'refs/tags/v'))"
    )
    assert publish["steps"][1]["with"]["repository-url"] == "https://test.pypi.org/legacy/"


def test_actions_are_pinned_like_the_client_workflow() -> None:
    def pins(path: Path) -> dict[str, str]:
        found: dict[str, str] = {}
        for job in _load(path)["jobs"].values():
            for step in job.get("steps", []):
                if "@" in _uses(step):
                    action, ref = _uses(step).split("@", 1)
                    found[action] = ref
        return found

    app, client = pins(WORKFLOW), pins(CLIENT_WORKFLOW)
    for action, ref in app.items():
        assert len(ref) == 40, f"{action} must be pinned to a commit SHA"
        if action in client:
            assert ref == client[action], f"{action} must match publish-qdash-client.yml"
    assert app["pypa/gh-action-pypi-publish"] == client["pypa/gh-action-pypi-publish"]


def test_the_published_ui_is_built_without_a_shared_bun_cache() -> None:
    assert _step("build", "Set up Bun")["with"]["no-cache"] is True


def test_the_client_workflow_keeps_publishing_its_own_packages() -> None:
    client = _load(CLIENT_WORKFLOW)
    assert client["name"] == "Publish qdash-client"
    assert set(client["jobs"]) == {"build", "publish", "publish-sdk", "publish-plugin-sdk"}
    text = CLIENT_WORKFLOW.read_text(encoding="utf-8")
    assert "qdash-app" not in text
    assert "qdash_app" not in text

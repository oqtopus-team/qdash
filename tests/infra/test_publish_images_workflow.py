"""publish-images.yml builds exactly the images deploy/compose.yaml runs, from the Dockerfiles
the development compose.yaml builds them with, and the worker bases a custom backend's worker
starts FROM, on each supported Python, for linux/amd64 and linux/arm64.

A Dockerfile that copies a path the repository no longer has fails only when the image is
built, so every COPY source of the published images must exist.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github/workflows/publish-images.yml"
IMAGE_NAME = re.compile(r"/(?P<name>qdash-[a-z0-9-]+):")
WORKER_BASE = "qdash-worker-base"
# The worker base on each newer Python, by image name; WORKER_BASE keeps the Dockerfile's 3.11.
WORKER_BASE_VARIANTS = {
    "qdash-worker-base-py312": "3.12",
    "qdash-worker-base-py313": "3.13",
}
WORKER_BASES = {WORKER_BASE, *WORKER_BASE_VARIANTS}
WORKFLOW_DOCKERFILE = "src/qdash/workflow/Dockerfile"
PLUGIN_BASE_ARG = re.compile(
    r"^ARG QDASH_WORKER_BASE=ghcr\.io/oqtopus-team/(?P<image>[^:]+):", re.MULTILINE
)


def _load(path: Path) -> dict[Any, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), path
    return data


def _jobs() -> dict[str, Any]:
    return _load(WORKFLOW)["jobs"]


def _images() -> dict[str, dict[str, str]]:
    """The build job's matrix entries by image name."""
    return {image["name"]: image for image in _jobs()["build"]["strategy"]["matrix"]["image"]}


def _build_matrix() -> dict[str, str]:
    """Image name to Dockerfile, as the build job's matrix lists them."""
    return {name: image["dockerfile"] for name, image in _images().items()}


def _published_dockerfiles() -> dict[str, str]:
    """Each QDash image of deploy/compose.yaml and the Dockerfile compose.yaml builds it from."""
    deployed = _load(REPO_ROOT / "deploy/compose.yaml")["services"]
    built = _load(REPO_ROOT / "compose.yaml")["services"]
    result: dict[str, str] = {}
    for service, spec in deployed.items():
        match = IMAGE_NAME.search(str(spec.get("image", "")))
        if match is None:
            continue
        dockerfile = built[service]["build"]["dockerfile"]
        result[match["name"]] = Path(dockerfile).as_posix()
    return result


def _copy_sources(dockerfile: Path) -> list[str]:
    """The build-context sources of every COPY, continuations joined, stage copies left out."""
    sources: list[str] = []
    pending = ""
    for raw in dockerfile.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("#") and not pending:
            continue
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        instruction, pending = (pending + line).split(), ""
        if not instruction or instruction[0].upper() != "COPY":
            continue
        arguments = instruction[1:]
        if any(argument.startswith("--from=") for argument in arguments):
            continue
        paths = [argument for argument in arguments if not argument.startswith("--")]
        sources.extend(paths[:-1])
    return sources


def test_the_workflow_builds_every_published_image_from_its_compose_dockerfile() -> None:
    deployed = {name: path for name, path in _build_matrix().items() if name not in WORKER_BASES}
    assert deployed == _published_dockerfiles()
    assert len(deployed) == 6
    # Only the worker bases pick a stage or build arguments; the others ship their final stage.
    for name, image in _images().items():
        if name not in WORKER_BASES:
            assert set(image) == {"name", "dockerfile"}, name


def test_the_worker_base_ships_core_without_the_workspace_plugins() -> None:
    assert _images()[WORKER_BASE] == {
        "name": WORKER_BASE,
        "dockerfile": WORKFLOW_DOCKERFILE,
        "target": "worker-base",
        # Empty, so neither Qubex nor the Slack plugin is installed.
        "build-args": "WORKFLOW_UV_EXTRAS=",
    }


def test_the_python_variants_build_the_same_worker_base_on_their_python() -> None:
    images = _images()
    for name, python in WORKER_BASE_VARIANTS.items():
        assert images[name] == {
            "name": name,
            "dockerfile": WORKFLOW_DOCKERFILE,
            "target": "worker-base",
            "build-args": f"WORKFLOW_UV_EXTRAS=\nPYTHON_VERSION={python}\n",
        }, name


def test_the_unsuffixed_worker_base_keeps_the_dockerfile_default_python() -> None:
    dockerfile = (REPO_ROOT / WORKFLOW_DOCKERFILE).read_text(encoding="utf-8")
    # Declared before the first FROM, the only place a FROM line can read it from.
    before_first_from = dockerfile.split("\nFROM ", 1)[0]
    assert "\nARG PYTHON_VERSION=3.11\n" in before_first_from
    assert "PYTHON_VERSION" not in _images()[WORKER_BASE]["build-args"]


def test_the_plugin_dockerfiles_start_from_a_published_worker_base() -> None:
    expected = {
        "plugins/qdash-qibocal-emulator/Dockerfile": "qdash-worker-base-py312",
        "plugins/qdash-tergite-emulator/Dockerfile": "qdash-worker-base-py313",
    }
    for dockerfile, image in expected.items():
        match = PLUGIN_BASE_ARG.search((REPO_ROOT / dockerfile).read_text(encoding="utf-8"))
        assert match is not None, dockerfile
        assert match["image"] == image, dockerfile
        assert image in _images(), dockerfile


def _merge_steps() -> list[dict[str, Any]]:
    return _jobs()["merge"]["steps"]


def _step(name: str) -> dict[str, Any]:
    (found,) = [step for step in _merge_steps() if step["name"] == name]
    return found


def test_the_merge_job_publishes_every_built_image() -> None:
    script = _step("Publish multi-arch images")["run"]
    listed = re.search(r"images=\((?P<names>[^)]*)\)", script)
    assert listed is not None
    assert listed["names"].split() == list(_build_matrix())


def test_one_merge_at_a_time_per_channel_and_no_run_dropped() -> None:
    merge = _jobs()["merge"]
    # One job for all images: no matrix leg can promote one image while another waits.
    assert "strategy" not in merge
    assert merge["concurrency"] == {
        "group": "publish-images-merge-${{ needs.plan.outputs.channel }}",
        "cancel-in-progress": False,
        # A newer pending run must not replace an older one, whose version tags would be lost.
        "queue": "max",
    }


def test_only_pull_request_runs_replace_each_other_before_the_merge() -> None:
    # A pending run of a shared group is replaced by a newer one, so a push grouped by ref
    # could vanish before it reaches the merge job's queue; the run ID keeps every push.
    assert _load(WORKFLOW)["concurrency"] == {
        "group": "${{ github.workflow }}-${{ github.event.pull_request.number || github.run_id }}",
        "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
    }


def test_the_merge_job_revalidates_the_moving_tags_right_before_publishing() -> None:
    names = [step["name"] for step in _merge_steps()]
    promote = _step("Revalidate tags")
    publish = _step("Publish multi-arch images")

    assert promote["run"] == "node .github/scripts/image-release.mjs --promote"
    assert names.index("Revalidate tags") == names.index("Publish multi-arch images") - 1
    assert publish["env"]["TAGS"] == "${{ steps.promote.outputs.tags }}"
    assert "needs.plan.outputs.tags" not in WORKFLOW.read_text(encoding="utf-8")


def test_every_image_builds_natively_for_amd64_and_arm64() -> None:
    platforms = _jobs()["build"]["strategy"]["matrix"]["platform"]
    assert {(item["platform"], item["arch"]) for item in platforms} == {
        ("linux/amd64", "amd64"),
        ("linux/arm64", "arm64"),
    }
    arm = next(item for item in platforms if item["arch"] == "arm64")
    assert "arm" in arm["runner"]


def test_pull_requests_build_when_a_dockerfile_changes() -> None:
    # PyYAML reads the bare `on` key as True.
    trigger = _load(WORKFLOW)[True]
    paths = trigger["pull_request"]["paths"]
    for dockerfile in _build_matrix().values():
        assert dockerfile in paths, dockerfile


def test_every_copy_source_of_a_published_image_exists() -> None:
    missing = [
        f"{dockerfile}: {source}"
        for dockerfile in _build_matrix().values()
        for source in _copy_sources(REPO_ROOT / dockerfile)
        if not any(REPO_ROOT.glob(source.removeprefix("./")))
    ]
    assert missing == []

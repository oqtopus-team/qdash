"""publish-images.yml builds exactly the images deploy/compose.yaml runs, from the Dockerfiles
and targets deploy/compose.build.yaml builds them with, and the worker bases a custom
backend's worker starts FROM, on each supported Python, for linux/amd64 and linux/arm64. The
root Dockerfile builds qdash-api, qdash-workflow, and the worker bases from wheels versioned
with the run's PEP 440 version.

The images and the paths each one copies live in .github/scripts/image-catalog.json, from which
image-selection.mjs picks the images a develop push changed. A Dockerfile that copies a path the
repository no longer has fails only when the image is built, so every COPY source of the
published images must exist, and a COPY source the catalog does not list would publish a stale
image, so every one must be listed.
"""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github/workflows/publish-images.yml"
CATALOG = REPO_ROOT / ".github/scripts/image-catalog.json"
IMAGE_NAME = re.compile(r"/(?P<name>qdash-[a-z0-9-]+):")
WORKER_BASE = "qdash-worker-base"
# The worker base on each newer Python, by image name; WORKER_BASE keeps the Dockerfile's 3.11.
WORKER_BASE_VARIANTS = {
    "qdash-worker-base-py312": "3.12",
    "qdash-worker-base-py313": "3.13",
}
WORKER_BASES = {WORKER_BASE, *WORKER_BASE_VARIANTS}
ROOT_DOCKERFILE = "Dockerfile"
# The images the root Dockerfile builds, by target.
WHEEL_IMAGES = {
    "qdash-api": "api",
    "qdash-workflow": "worker",
    WORKER_BASE: "worker-base",
    **dict.fromkeys(WORKER_BASE_VARIANTS, "worker-base"),
}
PLUGIN_BASE_ARG = re.compile(
    r"^ARG QDASH_WORKER_BASE=ghcr\.io/oqtopus-team/(?P<image>[^:]+):", re.MULTILINE
)


class ComposeLoader(yaml.SafeLoader):
    """SafeLoader that reads Compose's ``!reset`` tag, which drops a value, as None."""


ComposeLoader.add_constructor("!reset", lambda _loader, _node: None)


def _load(path: Path) -> dict[Any, Any]:
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=ComposeLoader)  # noqa: S506
    assert isinstance(data, dict), path
    return data


def _jobs() -> dict[str, Any]:
    return _load(WORKFLOW)["jobs"]


def _catalog() -> dict[str, Any]:
    data = json.loads(CATALOG.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _images() -> dict[str, dict[str, str]]:
    """The core images of the catalog by name, as the build job's matrix entries carry them."""
    return {
        image["name"]: {key: value for key, value in image.items() if key != "paths"}
        for image in _catalog()["core"]
    }


def _build_matrix() -> dict[str, tuple[str, str | None]]:
    """Image name to Dockerfile and target, as the build job's matrix lists them."""
    return {name: (image["dockerfile"], image.get("target")) for name, image in _images().items()}


def _published_dockerfiles() -> dict[str, tuple[str, str | None]]:
    """Each QDash image of deploy/compose.yaml, with the Dockerfile and target that build it."""
    deployed = _load(REPO_ROOT / "deploy/compose.yaml")["services"]
    built = _load(REPO_ROOT / "deploy/compose.build.yaml")["services"]
    result: dict[str, tuple[str, str | None]] = {}
    for service, spec in deployed.items():
        match = IMAGE_NAME.search(str(spec.get("image", "")))
        if match is None:
            continue
        build = built[service]["build"]
        result[match["name"]] = (Path(build["dockerfile"]).as_posix(), build.get("target"))
    return result


def _stages(dockerfile: Path) -> list[tuple[str | None, str, list[list[str]]]]:
    """Each stage's name, base, and instructions split into words, heredoc bodies left out."""
    stages: list[tuple[str | None, str, list[list[str]]]] = []
    pending = ""
    heredoc_end: str | None = None
    for raw in dockerfile.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if heredoc_end is not None:
            heredoc_end = None if line == heredoc_end else heredoc_end
            continue
        if line.startswith("#") and not pending:
            continue
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        instruction, pending = (pending + line).split(), ""
        if any(word.startswith("<<") for word in instruction):
            heredoc_end = next(w for w in instruction if w.startswith("<<"))[2:].strip("'\"-")
        if instruction and instruction[0].upper() == "FROM":
            name = (
                instruction[3] if len(instruction) > 3 and instruction[2].upper() == "AS" else None
            )
            stages.append((name, instruction[1], []))
        elif instruction and stages:
            stages[-1][2].append(instruction)
    return stages


def _stage_references(base: str, instructions: list[list[str]]) -> set[str]:
    """The names a stage starts FROM, copies from, or bind-mounts from."""
    references = {base}
    for instruction in instructions:
        for word in instruction:
            for option in word.split(","):
                if option.startswith(("--from=", "from=")):
                    references.add(option.split("=", 1)[1])
    return references


def _copy_sources(dockerfile: Path, target: str | None = None) -> list[str]:
    """The build-context sources of every COPY the target builds, stage copies left out.

    The target, the last stage by default, builds its own stage and every stage it starts
    FROM, copies from, or bind-mounts from, as BuildKit builds them.
    """
    stages = _stages(dockerfile)
    by_name = {
        name: (base, instructions) for name, base, instructions in stages if name is not None
    }
    if target is None:
        final = stages[-1]
        queue = sorted(_stage_references(final[1], final[2]))
    else:
        final = None
        queue = [target]
    needed: set[str] = set()
    while queue:
        name = queue.pop()
        if name in needed or name not in by_name:
            continue
        needed.add(name)
        queue.extend(_stage_references(*by_name[name]))
    selected = [stage for stage in stages if stage[0] is not None and stage[0] in needed]
    if final is not None and final not in selected:
        selected.append(final)
    sources: list[str] = []
    for _name, _base, instructions in selected:
        for instruction in instructions:
            if instruction[0].upper() != "COPY":
                continue
            arguments = instruction[1:]
            if any(argument.startswith("--from=") for argument in arguments):
                continue
            paths = [a for a in arguments if not a.startswith(("--", "<<"))]
            sources.extend(paths[:-1])
    return sources


def test_the_workflow_builds_every_published_image_from_its_compose_dockerfile() -> None:
    deployed = {name: spec for name, spec in _build_matrix().items() if name not in WORKER_BASES}
    assert deployed == _published_dockerfiles()
    assert len(deployed) == 6
    # Only the root Dockerfile's images pick a stage and take the run's version; the others
    # ship their final stage.
    for name, image in _images().items():
        if name not in WHEEL_IMAGES:
            assert set(image) == {"name", "dockerfile"}, name


def test_the_root_dockerfile_builds_the_api_worker_and_worker_base_images() -> None:
    images = _images()
    for name, target in WHEEL_IMAGES.items():
        assert images[name]["dockerfile"] == ROOT_DOCKERFILE, name
        assert images[name]["target"] == target, name
        assert images[name]["qdash-version"] is True, name


def test_the_worker_base_ships_core_without_the_workspace_plugins() -> None:
    # worker-base installs no workspace plugin whatever the extras, so it takes no build args.
    assert _images()[WORKER_BASE] == {
        "name": WORKER_BASE,
        "dockerfile": ROOT_DOCKERFILE,
        "target": "worker-base",
        "qdash-version": True,
    }
    sources = _copy_sources(REPO_ROOT / ROOT_DOCKERFILE, "worker-base")
    plugin_sources = [source for source in sources if source.startswith("plugins/")]
    # Only the project files uv export reads; the plugin sources stay out.
    assert plugin_sources
    assert all(source.endswith(("/pyproject.toml", "/README.md")) for source in plugin_sources)


def test_the_python_variants_build_the_same_worker_base_on_their_python() -> None:
    images = _images()
    for name, python in WORKER_BASE_VARIANTS.items():
        assert images[name] == {
            "name": name,
            "dockerfile": ROOT_DOCKERFILE,
            "target": "worker-base",
            "build-args": f"PYTHON_VERSION={python}",
            "qdash-version": True,
        }, name


def test_the_unsuffixed_worker_base_keeps_the_dockerfile_default_python() -> None:
    dockerfile = (REPO_ROOT / ROOT_DOCKERFILE).read_text(encoding="utf-8")
    # Declared before the first FROM, the only place a FROM line can read it from.
    before_first_from = dockerfile.split("\nFROM ", 1)[0]
    assert "\nARG PYTHON_VERSION=3.11\n" in before_first_from
    assert "build-args" not in _images()[WORKER_BASE]


def test_the_build_versions_the_wheels_with_the_pep440_release() -> None:
    """The root Dockerfile's images get QDASH_VERSION; npm-style X.Y.Z-beta.N is not PEP 440."""
    plan = _jobs()["plan"]
    assert plan["outputs"]["python_version"] == "${{ steps.release.outputs.python_version }}"
    (build,) = [step for step in _jobs()["build"]["steps"] if step["name"] == "Build image"]
    args = build["with"]["build-args"].splitlines()
    assert args == [
        "${{ matrix.image.build-args }}",
        (
            "${{ matrix.image.qdash-version && format('QDASH_VERSION={0}', "
            "needs.plan.outputs.python_version) || '' }}"
        ),
    ]
    assert build["with"]["target"] == "${{ matrix.image.target }}"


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


def test_the_merge_job_publishes_the_images_the_plan_selected() -> None:
    publish = _step("Publish multi-arch images")
    assert publish["env"]["IMAGES"] == "${{ needs.plan.outputs.core_images }}"
    assert "jq -r '.[]' <<< \"$IMAGES\"" in publish["run"]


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


def test_every_run_has_its_own_group_so_no_push_is_dropped_before_the_merge() -> None:
    # A pending run of a shared group is replaced by a newer one, so a push grouped by ref could
    # vanish before it reaches the merge jobs' queue; the run ID keeps every push, and a running
    # release is never cancelled.
    assert _load(WORKFLOW)["concurrency"] == {
        "group": "${{ github.workflow }}-${{ github.run_id }}",
        "cancel-in-progress": False,
    }


def _assert_promotes_each_image_right_before_publishing(job: str, publish_step: str) -> None:
    steps = _jobs()[job]["steps"]
    names = [step["name"] for step in steps]
    (promote,) = [step for step in steps if step["name"] == "Revalidate tags"]
    (publish,) = [step for step in steps if step["name"] == publish_step]

    # Per image: a build of an older commit keeps beta while develop's newer commits rebuild
    # nothing of it (image-selection.test.mjs).
    assert promote["run"] == "node .github/scripts/image-selection.mjs --promote"
    assert promote["env"]["IMAGES"] == publish["env"]["IMAGES"]
    assert names.index("Revalidate tags") == names.index(publish_step) - 1
    assert publish["env"]["TAGS"] == "${{ steps.promote.outputs.tags }}"
    assert 'jq -r --arg image "$image" \'.[$image][]\' <<< "$TAGS"' in publish["run"]
    # Comparing with develop's newer commits needs the whole history.
    assert steps[0]["with"]["fetch-depth"] == 0


def test_the_merge_jobs_revalidate_each_image_beta_right_before_publishing() -> None:
    _assert_promotes_each_image_right_before_publishing("merge", "Publish multi-arch images")
    _assert_promotes_each_image_right_before_publishing(
        "merge-emulators", "Publish emulator images"
    )
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "needs.plan.outputs.tags" not in text
    assert "needs.merge.outputs" not in text


def test_every_image_builds_natively_for_amd64_and_arm64() -> None:
    platforms = _catalog()["platforms"]
    assert {(item["platform"], item["arch"]) for item in platforms.values()} == {
        ("linux/amd64", "amd64"),
        ("linux/arm64", "arm64"),
    }
    assert all(arch == item["arch"] for arch, item in platforms.items())
    assert "arm" in platforms["arm64"]["runner"]
    assert _jobs()["build"]["strategy"]["matrix"] == {
        "include": "${{ fromJSON(needs.plan.outputs.core_builds) }}"
    }


def test_only_pushes_and_manual_runs_build_images() -> None:
    # PyYAML reads the bare `on` key as True.
    trigger = _load(WORKFLOW)[True]
    assert set(trigger) == {"push", "workflow_dispatch"}
    assert trigger["push"] == {
        "branches": ["develop"],
        "tags": ["v[0-9]+.[0-9]+.[0-9]+"],
    }


def test_the_plan_selects_the_images_after_computing_the_release() -> None:
    plan = _jobs()["plan"]
    steps = [step.get("id") or step["name"] for step in plan["steps"]]
    assert steps.index("release") < steps.index("select")
    (tests,) = [step for step in plan["steps"] if step["name"].startswith("Test release")]
    assert ".github/scripts/image-selection.test.mjs" in tests["run"]
    (select,) = [step for step in plan["steps"] if step.get("id") == "select"]
    assert select["run"] == "node .github/scripts/image-selection.mjs"
    assert (
        select["env"]["PUBLISHED_REVISIONS"] == "${{ steps.published.outputs.revisions || '{}' }}"
    )
    # The previous commit of a push must be in the checkout to diff against it.
    assert plan["steps"][0]["with"]["fetch-depth"] == 0
    for key in ("has_core", "core_builds", "core_images"):
        assert plan["outputs"][key] == f"${{{{ steps.select.outputs.{key} }}}}"
    for key in ("has_emulators", "emulator_builds", "emulator_images"):
        assert plan["outputs"][key] == f"${{{{ steps.select.outputs.{key} }}}}"


def test_the_plan_reads_the_revision_of_each_published_beta() -> None:
    plan = _jobs()["plan"]
    assert plan["permissions"] == {"contents": "read", "packages": "read"}
    steps = {step.get("id") or step["name"]: step for step in plan["steps"]}
    names = list(steps)
    assert names.index("Log in to GHCR") < names.index("published") < names.index("select")
    assert steps["Log in to GHCR"]["if"] == "steps.release.outputs.channel == 'beta'"
    published = steps["published"]
    assert published["if"] == "steps.release.outputs.channel == 'beta'"
    script = published["run"]
    # Every image of the catalog, read from its beta's index annotation.
    assert "jq -r '.core[].name, .emulators[].name' .github/scripts/image-catalog.json" in script
    assert 'docker buildx imagetools inspect --raw "ghcr.io/$OWNER/$image:beta"' in script
    assert '.annotations["org.opencontainers.image.revision"]' in script
    assert 'echo "revisions=$revisions" >> "$GITHUB_OUTPUT"' in script


def test_the_merge_jobs_annotate_each_index_with_the_built_commit() -> None:
    annotation = 'args=(--annotation "index:org.opencontainers.image.revision=$GITHUB_SHA")'
    for job, step in (
        ("merge", "Publish multi-arch images"),
        ("merge-emulators", "Publish emulator images"),
    ):
        (publish,) = [s for s in _jobs()[job]["steps"] if s["name"] == step]
        assert annotation in publish["run"], job
        assert 'docker buildx imagetools create "${args[@]}"' in publish["run"], job


def test_jobs_without_selected_images_are_skipped() -> None:
    jobs = _jobs()
    assert jobs["build"]["if"] == "needs.plan.outputs.has_core == 'true'"
    assert jobs["merge"]["if"] == (
        "needs.plan.outputs.should_push == 'true' && needs.plan.outputs.has_core == 'true'"
    )
    assert "needs.plan.outputs.has_emulators == 'true'" in jobs["build-emulators"]["if"]
    assert "needs.build-emulators.result == 'success'" in jobs["merge-emulators"]["if"]


def _covered(source: str, patterns: list[str]) -> bool:
    """Whether a COPY source lies under one of the catalog's path globs."""
    path = source.removeprefix("./").rstrip("/")
    # A wildcard COPY such as dir/*.ts is covered by a glob over its directory.
    if "*" in path:
        path = path[: path.index("*")].rstrip("/")
    for pattern in patterns:
        if pattern.endswith("/**"):
            directory = pattern.removesuffix("/**")
            if path == directory or path.startswith(f"{directory}/"):
                return True
        elif fnmatch.fnmatchcase(path, pattern):
            return True
    return False


def test_the_catalog_lists_every_path_each_dockerfile_copies() -> None:
    images = [*_catalog()["core"], *_catalog()["emulators"]]
    for image in images:
        context = image.get("context", "")
        sources = [
            str(Path(context) / source.removeprefix("./")) if context else source
            for source in _copy_sources(REPO_ROOT / image["dockerfile"], image.get("target"))
        ]
        missing = [s for s in [image["dockerfile"], *sources] if not _covered(s, image["paths"])]
        assert missing == [], image["name"]


def test_the_publishing_machinery_rebuilds_every_image() -> None:
    assert set(_catalog()["rebuild-all"]) == {
        ".github/workflows/publish-images.yml",
        ".github/scripts/image-*",
        ".github/scripts/client-release.mjs",
        ".dockerignore",
    }


def test_every_copy_source_of_a_published_image_exists() -> None:
    missing = [
        f"{dockerfile}: {source}"
        for dockerfile, target in _build_matrix().values()
        for source in _copy_sources(REPO_ROOT / dockerfile, target=target)
        if not any(REPO_ROOT.glob(source.removeprefix("./")))
    ]
    assert missing == []


# Emulator image name -> (Dockerfile, the published image it starts FROM, architectures).
EMULATOR_IMAGES = {
    "qdash-qibocal-emulator-api": (
        "plugins/qdash-qibocal-emulator/Dockerfile.api",
        "qdash-api",
        {"amd64", "arm64"},
    ),
    "qdash-qibocal-emulator-worker": (
        "plugins/qdash-qibocal-emulator/Dockerfile",
        "qdash-worker-base-py312",
        {"amd64", "arm64"},
    ),
    "qdash-tergite-emulator-api": (
        "plugins/qdash-tergite-emulator/Dockerfile.api",
        "qdash-api",
        {"amd64", "arm64"},
    ),
    # tergite-tuner needs PyQt5 and an x86-64 assembler, so its worker is linux/amd64 only.
    "qdash-tergite-emulator-worker": (
        "plugins/qdash-tergite-emulator/Dockerfile",
        "qdash-worker-base-py313",
        {"amd64"},
    ),
    "qdash-qm-api": (
        "plugins/qdash-qm/Dockerfile.api",
        "qdash-api",
        {"amd64", "arm64"},
    ),
    "qdash-qm-worker": (
        "plugins/qdash-qm/Dockerfile",
        "qdash-worker-base-py312",
        {"amd64", "arm64"},
    ),
}
BASE_ARG = re.compile(r"^ARG (?P<arg>QDASH_[A-Z_]+)=ghcr\.io/oqtopus-team/(?P<image>[^:]+):latest$")


def _emulators() -> dict[str, dict[str, Any]]:
    return {image["name"]: image for image in _catalog()["emulators"]}


def test_the_emulator_stage_builds_each_plugin_image_from_its_own_directory() -> None:
    images = _emulators()
    assert images.keys() == EMULATOR_IMAGES.keys()
    for name, (dockerfile, base_image, _arches) in EMULATOR_IMAGES.items():
        image = images[name]
        assert image["dockerfile"] == dockerfile, name
        # The plugin directory alone is the context, as the plugin READMEs build it.
        assert image["context"] == str(Path(dockerfile).parent), name
        # The build inputs only, so an edit of deploy/ or tests/ rebuilds nothing.
        assert image["paths"] == [
            f"{image['context']}/{path}"
            for path in ("Dockerfile*", ".dockerignore", "pyproject.toml", "README.md", "src/**")
        ], name
        assert image["base-image"] == base_image, name
        assert base_image in _images(), name
        # The build argument is the one the Dockerfile's FROM reads, with the same base image.
        lines = (REPO_ROOT / dockerfile).read_text(encoding="utf-8").splitlines()
        matches = [match for line in lines if (match := BASE_ARG.match(line))]
        assert [(m["arg"], m["image"]) for m in matches] == [(image["base-arg"], base_image)], name
        context = REPO_ROOT / image["context"]
        for source in _copy_sources(REPO_ROOT / dockerfile):
            assert (context / source).exists(), f"{dockerfile}: {source}"


def test_the_emulator_api_images_add_only_the_plugin_base_package() -> None:
    for name, (dockerfile, _base, _arches) in EMULATOR_IMAGES.items():
        if not name.endswith("-api"):
            continue
        text = (REPO_ROOT / dockerfile).read_text(encoding="utf-8")
        # --no-deps keeps the API image's numpy; the worker extra would pull its runtime in.
        assert "--no-deps /tmp/plugin" in text, dockerfile
        assert "[worker]" not in text, dockerfile
        assert "--mount=from=ghcr.io/astral-sh/uv:latest,source=/uv,target=/bin/uv" in text


def test_the_emulator_images_build_for_their_supported_architectures() -> None:
    arches = {name: set(image["arches"]) for name, image in _emulators().items()}
    assert arches == {name: expected for name, (_d, _b, expected) in EMULATOR_IMAGES.items()}
    assert _jobs()["build-emulators"]["strategy"]["matrix"] == {
        "include": "${{ fromJSON(needs.plan.outputs.emulator_builds) }}"
    }


def test_the_emulator_images_build_from_the_base_the_plan_picked() -> None:
    jobs = _jobs()
    build = jobs["build-emulators"]
    assert build["needs"] == ["plan", "merge"]
    # A run that publishes rebuilt bases waits for the merge; otherwise a skipped one is expected.
    condition = " ".join(build["if"].split())
    assert "needs.merge.result == 'success'" in condition
    assert (
        "needs.merge.result == 'skipped' && (needs.plan.outputs.has_core != 'true' "
        "|| needs.plan.outputs.should_push != 'true')"
    ) in condition
    assert "outputs" not in jobs["merge"]
    (step,) = [step for step in build["steps"] if step["name"] == "Build image"]
    assert step["with"]["build-args"] == (
        "${{ matrix.image.base-arg }}=ghcr.io/${{ needs.plan.outputs.owner }}/"
        "${{ matrix.image.base-image }}:${{ matrix.image.base-tag }}"
    )
    assert step["with"]["context"] == "${{ matrix.image.context }}"


def test_the_emulator_merge_publishes_the_built_emulator_images() -> None:
    merge = _jobs()["merge-emulators"]
    assert merge["needs"] == ["plan", "merge", "build-emulators"]
    assert merge["concurrency"] == {
        "group": "publish-images-merge-emulators-${{ needs.plan.outputs.channel }}",
        "cancel-in-progress": False,
        "queue": "max",
    }
    (publish,) = [step for step in merge["steps"] if step["name"] == "Publish emulator images"]
    assert publish["env"]["IMAGES"] == "${{ needs.plan.outputs.emulator_images }}"

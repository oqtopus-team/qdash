"""Check scripts/generate_deploy_bundle.py: the generated files in deploy/, the release archive,
and the workflow that attaches it.

The archive is checked as an operator uses it: extracted outside the repository, with .env copied
from its .env.example and rendered by Docker Compose there. Those tests skip without the Docker
Compose CLI.
"""

import gzip
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = "scripts/generate_deploy_bundle.py"
OVERLAYS = ("qm", "qibocal-emulator", "tergite-emulator")
GENERATED = ["compose.yaml", *(f"compose.{name}.yaml" for name in OVERLAYS)]
BUNDLE = {".env.example", "README.md", *GENERATED}
RELEASE = "1.13.0"
QM_SETTINGS = {"QM_HOST": "qop.example", "QM_CLUSTER_NAME": "lab", "QM_STATE_DIR": "./quam"}
CORE_IMAGES = {"qdash-ui", "qdash-api", "qdash-workflow", "qdash-metric-runner"}
AGENT_IMAGES = {"qdash-agent-runtime", "qdash-agent-sandbox"}


def run_script(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the script of ``root`` as the release workflow does, outside the project environment."""
    return subprocess.run(  # noqa: S603
        [sys.executable, "-I", str(root / SCRIPT), *args],
        capture_output=True,
        check=False,
        cwd=root,
        text=True,
    )


def write_archive(path: Path, *args: str) -> bytes:
    result = run_script(REPO_ROOT, "--archive", str(path), *args)
    assert result.returncode == 0, result.stderr
    return path.read_bytes()


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A copy of the files the script reads and writes."""
    root = tmp_path / "checkout"
    sources = [f"plugins/qdash-{name}/deploy/compose.yaml" for name in OVERLAYS]
    deploy = [f"deploy/{name}" for name in sorted(BUNDLE)]
    for name in (SCRIPT, "compose.yaml", *sources, *deploy):
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO_ROOT / name, target)
    return root


@pytest.fixture
def installation(tmp_path: Path) -> Path:
    """The release's archive, extracted outside the repository with .env from its example."""
    archive = write_archive(tmp_path / f"qdash-deploy_{RELEASE}.tar.gz", "--version", f"v{RELEASE}")
    host = tmp_path / "host"
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        tar.extractall(host, filter="data")
    assert [path.name for path in host.iterdir()] == ["qdash-deploy"]
    directory = host / "qdash-deploy"
    shutil.copy(directory / ".env.example", directory / ".env")
    return directory


def test_the_committed_deploy_files_are_current() -> None:
    result = run_script(REPO_ROOT, "--check")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("name", GENERATED)
def test_check_names_a_drifted_file_and_sync_restores_it(checkout: Path, name: str) -> None:
    drifted = checkout / "deploy" / name
    expected = drifted.read_bytes()
    drifted.write_bytes(expected + b"# edited by hand\n")

    result = run_script(checkout, "--check")
    assert result.returncode == 1
    assert f"Out of date: deploy/{name}." in result.stderr
    assert "./scripts/generate.sh generate-deploy-bundle" in result.stderr
    # The check only reports.
    assert drifted.read_bytes() != expected

    drifted.unlink()
    assert run_script(checkout, "--check").returncode == 1

    result = run_script(checkout, "--sync-deploy")
    assert (result.returncode, result.stdout) == (0, f"Wrote deploy/{name}\n")
    assert drifted.read_bytes() == expected
    assert run_script(checkout, "--check").returncode == 0


@pytest.mark.parametrize(
    "source", ["compose.yaml", *(f"plugins/qdash-{name}/deploy/compose.yaml" for name in OVERLAYS)]
)
def test_an_edited_source_makes_its_copy_out_of_date(checkout: Path, source: str) -> None:
    path = checkout / source
    path.write_text(path.read_text() + "# a new setting\n")
    copy = (
        "compose.yaml" if source == "compose.yaml" else f"compose.{source.split('/')[1][6:]}.yaml"
    )

    result = run_script(checkout, "--check")
    assert result.returncode == 1
    assert f"Out of date: deploy/{copy}." in result.stderr


def test_a_root_compose_file_without_an_adapted_line_is_refused(checkout: Path) -> None:
    """The standalone project name and the like must not be lost to an edit of the root file."""
    path = checkout / "compose.yaml"
    path.write_text(path.read_text().replace("name: ${ENV:-default}", "name: qdash"))

    for args in (["--check"], ["--sync-deploy"], ["--archive", str(checkout / "out.tar.gz")]):
        result = run_script(checkout, *args)
        assert result.returncode == 1, args
        assert "'name: ${ENV:-default}' exactly once, found 0" in result.stderr
    assert not (checkout / "out.tar.gz").exists()


def test_the_standalone_compose_file_keeps_its_own_project_name() -> None:
    text = (REPO_ROOT / "deploy/compose.yaml").read_text(encoding="utf-8")
    compose = yaml.safe_load(text)
    assert compose["name"] == "${ENV:-qdash}"
    assert compose["services"]["caddy"]["environment"]["ENV"] == "${ENV:-qdash}"
    header = text.partition("name:")[0]
    assert "Generated from the repository-root compose.yaml" in header
    # A host without a checkout has neither the build overlay nor the documentation sources.
    assert "compose.build.yaml" not in text
    assert "docs/src/" not in text


def test_the_archive_is_byte_identical_across_runs(tmp_path: Path) -> None:
    first = write_archive(tmp_path / "first.tar.gz", "--version", RELEASE)
    second = write_archive(tmp_path / "other" / "second.tar.gz", "--version", f"v{RELEASE}")
    assert first == second
    # No time and no file name in the gzip header.
    assert first[3] == 0
    assert first[4:8] == b"\0\0\0\0"

    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(first))) as tar:
        members = tar.getmembers()
    assert [member.name for member in members] == sorted(f"qdash-deploy/{name}" for name in BUNDLE)
    for member in members:
        assert member.isfile(), member.name
        assert (member.mode, member.mtime) == (0o644, 0), member.name
        assert (member.uid, member.gid, member.uname, member.gname) == (0, 0, "", ""), member.name


# The longest version whose image tag, vX.Y.Z, still fits Docker's 128 characters.
LONGEST_VERSION = f"1.0.{'9' * 123}"


@pytest.mark.parametrize(
    "version",
    [
        "",
        "1.13",
        "1.13.0+local",
        "latest",
        "1.13.0\n",
        "vv1.13.0",
        "0.0.0",
        "v0.0.0",
        f"{LONGEST_VERSION}9",
        f"v{LONGEST_VERSION}9",
    ],
)
def test_a_version_no_image_is_tagged_with_is_refused(tmp_path: Path, version: str) -> None:
    result = run_script(REPO_ROOT, "--archive", str(tmp_path / "a.tar.gz"), "--version", version)
    assert result.returncode == 1
    assert "invalid release version" in result.stderr
    assert not (tmp_path / "a.tar.gz").exists()


@pytest.mark.parametrize(
    "version", ["0.0.1", "v0.1.0", "1.13.1-beta.42", LONGEST_VERSION, f"v{LONGEST_VERSION}"]
)
def test_a_version_an_image_is_tagged_with_is_pinned(tmp_path: Path, version: str) -> None:
    assert len(f"v{LONGEST_VERSION}") == 128
    archive = write_archive(tmp_path / "a.tar.gz", "--version", version)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        example = tar.extractfile("qdash-deploy/.env.example")
        assert example is not None
        lines = example.read().decode().splitlines()
    assert f"QDASH_VERSION={version.removeprefix('v')}" in lines


def test_a_version_without_an_archive_is_refused() -> None:
    result = run_script(REPO_ROOT, "--check", "--version", RELEASE)
    assert result.returncode == 2
    assert "--version needs --archive" in result.stderr


def test_the_bundle_holds_only_what_an_image_installation_needs(installation: Path) -> None:
    files = {
        path.relative_to(installation).as_posix()
        for path in installation.rglob("*")
        if path.name != ".env"
    }
    assert files == BUNDLE
    for name in sorted(files):
        assert str(REPO_ROOT) not in (installation / name).read_text(encoding="utf-8"), name
    for name in GENERATED:
        assert (installation / name).read_bytes() == (REPO_ROOT / "deploy" / name).read_bytes()


def test_the_bundle_pins_the_release_and_holds_no_secret(installation: Path) -> None:
    example = (installation / ".env.example").read_text(encoding="utf-8")
    assert re.findall(r"^QDASH_VERSION=.*$", example, re.MULTILINE) == [f"QDASH_VERSION={RELEASE}"]
    source = (REPO_ROOT / "deploy/.env.example").read_text(encoding="utf-8")
    assert example == source.replace("QDASH_VERSION=latest", f"QDASH_VERSION={RELEASE}")

    settings = dict(re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", example, re.MULTILINE))
    secret = re.compile(r"PASSWORD|TOKEN|SECRET|API_KEY|WEBHOOK")
    values = {value.strip('"') for name, value in settings.items() if secret.search(name)}
    assert values == {"", "change-me"}


def test_remote_mcp_reuses_the_agent_profile_and_web_origin(installation: Path) -> None:
    settings = {
        "CLIENT_URL": "https://lab.example.org",
        "QDASH_CF_ISSUER": "https://lab.cloudflareaccess.com",
        "QDASH_CF_WEB_AUD": "a" * 64,
        "QDASH_CF_MCP_AUD": "b" * 64,
    }
    services = render(installation, "--profile", "agent", **settings)["services"]
    api = services["api"]["environment"]
    runtime = services["agent-runtime"]
    assert settings.items() <= api.items()
    assert runtime["environment"]["QDASH_WEB_URL"] == settings["CLIENT_URL"]
    assert runtime["environment"]["QDASH_CF_MCP_AUD"] == settings["QDASH_CF_MCP_AUD"]
    assert not runtime.get("ports")


def test_the_pinned_version_is_a_tag_the_release_publishes() -> None:
    """publish-images.yml tags the images of Git tag vX.Y.Z through imageTags()."""
    if shutil.which("node") is None:
        pytest.skip("Node.js is not installed")
    code = (
        "import { imageTags } from './.github/scripts/image-release.mjs';"
        f"console.log(JSON.stringify(imageTags('latest', '{RELEASE}', 'abc1234')));"
    )
    result = subprocess.run(  # noqa: S603
        ["node", "--input-type=module", "-e", code],  # noqa: S607
        capture_output=True,
        check=True,
        cwd=REPO_ROOT,
        text=True,
    )
    assert RELEASE in json.loads(result.stdout)


def render(directory: Path, *args: str, **variables: str) -> dict[str, Any]:
    """Run ``docker compose config`` in the installation, which reads its own .env."""
    if shutil.which("docker") is None:
        pytest.skip("Docker Compose CLI is not installed")
    # Keep the caller's shell variables (QDASH_VERSION, COMPOSE_FILE and so on) out of it.
    environment = {
        key: value
        for key, value in os.environ.items()
        if key in {"PATH", "HOME"} or key.startswith("DOCKER_")
    }
    result = subprocess.run(  # noqa: S603
        ["docker", "compose", *args, "config", "--format", "json"],  # noqa: S607
        capture_output=True,
        check=False,
        cwd=directory,
        env=environment | variables,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "variable is not set" not in result.stderr, result.stderr
    compose: dict[str, Any] = json.loads(result.stdout)
    return compose


@pytest.mark.parametrize(
    ("args", "images"),
    [
        ((), CORE_IMAGES),
        (("--profile", "agent"), CORE_IMAGES | AGENT_IMAGES),
        (("--profile", "tunnel"), CORE_IMAGES),
        (("--profile", "agent", "--profile", "tunnel"), CORE_IMAGES | AGENT_IMAGES),
        *(
            (
                ("-f", "compose.yaml", "-f", f"compose.{name}.yaml"),
                CORE_IMAGES - {"qdash-api"} | {f"qdash-{name}-api", f"qdash-{name}-worker"},
            )
            for name in OVERLAYS
        ),
    ],
    ids=["core", "agent", "tunnel", "all-profiles", *OVERLAYS],
)
def test_the_extracted_bundle_runs_the_release_images(
    installation: Path, args: tuple[str, ...], images: set[str]
) -> None:
    compose = render(installation, *args, **(QM_SETTINGS if "compose.qm.yaml" in args else {}))
    services = compose["services"]

    assert compose["name"] == "qdash"
    assert ("tunnel" in services) is ("tunnel" in args)
    for name, service in services.items():
        assert "build" not in service, name
        assert service.get("pull_policy") != "build", name
    qdash = {service["image"] for service in services.values() if "/qdash-" in service["image"]}
    assert qdash == {f"ghcr.io/oqtopus-team/{image}:{RELEASE}" for image in images}

    # Every host path stays in the installation directory.
    assert str(REPO_ROOT) not in json.dumps(compose)
    for name, service in services.items():
        for volume in service.get("volumes", []):
            if volume["type"] == "bind":
                source = Path(volume["source"]).resolve()
                assert source.is_relative_to(installation.resolve()), name


def release_job() -> dict[str, Any]:
    path = REPO_ROOT / ".github/workflows/release.yaml"
    workflow: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    job: dict[str, Any] = workflow["jobs"]["release"]
    return job


def test_the_release_workflow_attaches_the_bundle_to_a_draft() -> None:
    steps = release_job()["steps"]
    names = [step.get("name") for step in steps]
    runs = {step["name"]: step["run"] for step in steps if "run" in step}

    ancestry = runs["Verify the tag is on main"]
    assert 'git merge-base --is-ancestor "$GITHUB_SHA" origin/main' in ancestry
    assert "exit 1" in ancestry

    bundle = " ".join(runs["Build the deployment bundle"].replace("\\\n", " ").split())
    check = f"python3 {SCRIPT} --check"
    build = (
        f'python3 {SCRIPT} --version "${{VERSION}}" '
        '--archive "assets/qdash-deploy_${release}.tar.gz"'
    )
    checksum = (
        'sha256sum "qdash-deploy_${release}.tar.gz" > "qdash-deploy_${release}_checksums.txt"'
    )
    assert 0 <= bundle.index(check) < bundle.index(build) < bundle.index(checksum)

    publish = runs["Create draft release"]
    assert "gh release create" in publish
    assert "--draft" in publish
    for assets in ("assets/qdash-mcp_*", "assets/qdash-agent-runtime_*", "assets/qdash-deploy_*"):
        assert assets in publish

    order = ["Verify the tag is on main", "Build the deployment bundle", "Create draft release"]
    assert sorted(order, key=names.index) == order


@pytest.mark.skipif(shutil.which("sha256sum") is None, reason="sha256sum is not installed")
def test_the_bundle_step_writes_a_checksum_that_verifies(checkout: Path) -> None:
    """Run the workflow step itself, as the release job does from the repository root."""
    (step,) = [
        step for step in release_job()["steps"] if step.get("name") == "Build the deployment bundle"
    ]
    (checkout / "assets").mkdir()
    result = subprocess.run(  # noqa: S603
        ["bash", "-e", "-o", "pipefail", "-c", step["run"]],  # noqa: S607
        capture_output=True,
        check=False,
        cwd=checkout,
        env={"PATH": os.environ["PATH"], "VERSION": f"v{RELEASE}"},
        text=True,
    )
    assert result.returncode == 0, result.stderr
    archive = f"qdash-deploy_{RELEASE}.tar.gz"
    checksums = f"qdash-deploy_{RELEASE}_checksums.txt"
    assert {path.name for path in (checkout / "assets").iterdir()} == {archive, checksums}
    verified = subprocess.run(  # noqa: S603
        ["sha256sum", "-c", checksums],  # noqa: S607
        capture_output=True,
        check=False,
        cwd=checkout / "assets",
        text=True,
    )
    assert verified.returncode == 0, verified.stderr

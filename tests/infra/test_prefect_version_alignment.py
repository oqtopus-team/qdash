"""Check that every Prefect pin in the repository names the same release.

The worker, API and Prefect server must run one Prefect release. The root ``qdash``
distribution, which every API and worker image installs, pins ``prefect[dask]`` exactly,
``uv.lock`` resolves that pin, and ``compose.yaml`` runs the matching ``prefecthq/prefect``
image.
Renovate updates all of them in one ``prefect`` group: the pep621 manager handles the pins
and lock file, and a regex custom manager handles the compose image. Exact pins keep lock
file maintenance (``uv lock --upgrade``) from moving Prefect on its own.

These tests read the files directly and need neither Docker nor a network.
"""

import json
import re
import tomllib
from pathlib import Path
from typing import Any, cast

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PREFECT_IMAGE = re.compile(r"^prefecthq/prefect:(?P<version>[^-]+)-python3\.11$")
# The JSON5 subset renovate.json5 uses: double-quoted strings, // comments, bare keys, and
# trailing commas. Strings come first so "//" inside a URL is not taken as a comment.
JSON5_TOKEN = re.compile(
    r'(?P<string>"(?:[^"\\]|\\.)*")'
    r"|(?P<comment>//[^\n]*)"
    r"|(?P<key>[A-Za-z_$][\w$]*)(?=\s*:)"
    r"|(?P<trailing_comma>,)(?=\s*[}\]])"
)


def locked_version(name: str) -> str:
    """Return the version of a package pinned in uv.lock."""
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    versions = {str(package["version"]) for package in lock["package"] if package["name"] == name}
    assert len(versions) == 1, f"expected one locked version of {name}, found {versions}"
    return versions.pop()


def project_dependencies(pyproject: str) -> list[str]:
    """Return the project.dependencies list of a pyproject.toml relative to the repo root."""
    data = tomllib.loads((REPO_ROOT / pyproject).read_text(encoding="utf-8"))
    return [str(dependency) for dependency in data["project"]["dependencies"]]


def prefect_server_image(compose_file: str = "compose.yaml") -> str:
    """Return the image of the prefect-server service in a compose file."""
    compose: dict[str, Any] = yaml.safe_load((REPO_ROOT / compose_file).read_text(encoding="utf-8"))
    return cast("str", compose["services"]["prefect-server"]["image"])


def _json5_token_to_json(match: re.Match[str]) -> str:
    if isinstance(string := match.group("string"), str):
        return string
    if isinstance(key := match.group("key"), str):
        return f'"{key}"'
    return ""


def renovate_config() -> dict[str, Any]:
    """Return renovate.json5 parsed without a JSON5 dependency."""
    text = (REPO_ROOT / "renovate.json5").read_text(encoding="utf-8")
    return cast("dict[str, Any]", json.loads(JSON5_TOKEN.sub(_json5_token_to_json, text)))


def renovate_package_rule(match_package_names: list[str]) -> dict[str, Any]:
    """Return the single packageRules entry with exactly these matchPackageNames."""
    rules = [
        rule
        for rule in renovate_config()["packageRules"]
        if rule.get("matchPackageNames") == match_package_names
    ]
    assert len(rules) == 1, f"expected one packageRules entry for {match_package_names}"
    return rules[0]


def test_prefect_client_is_not_locked_beside_prefect() -> None:
    """prefect ships prefect-client's modules; a second distribution could drift from it."""
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    assert "prefect-client" not in {package["name"] for package in lock["package"]}


def test_pyproject_files_pin_the_locked_prefect_release() -> None:
    locked = locked_version("prefect")
    expected = {"pyproject.toml": f"prefect[dask]=={locked}"}
    for pyproject, requirement in expected.items():
        assert requirement in project_dependencies(pyproject), (
            f"{pyproject} must pin {requirement} so lock file maintenance cannot move "
            "Prefect without also updating compose.yaml."
        )


def test_prefect_server_image_matches_locked_prefect() -> None:
    image = prefect_server_image()
    match = PREFECT_IMAGE.match(image)
    assert match, f"unexpected prefect-server image {image!r} in compose.yaml"

    locked = locked_version("prefect")
    assert match["version"] == locked, (
        f"compose.yaml runs {image} but uv.lock pins prefect {locked}. "
        f"Set the prefect-server image to prefecthq/prefect:{locked}-python3.11 "
        "so the server matches the worker and API."
    )


def test_deploy_bundle_runs_the_development_prefect_server_image() -> None:
    assert prefect_server_image("deploy/compose.yaml") == prefect_server_image(), (
        "deploy/compose.yaml must run the same prefect-server image as compose.yaml: "
        "run `./scripts/generate.sh generate-deploy-bundle`"
    )


def test_renovate_custom_manager_extracts_the_compose_prefect_image() -> None:
    config = renovate_config()
    assert "custom.regex" in config["enabledManagers"]
    (manager,) = config["customManagers"]
    assert manager["depNameTemplate"] == "prefecthq/prefect"
    (pattern,) = manager["matchStrings"]
    # Renovate uses JavaScript named groups; Python spells them (?P<name>...).
    python_pattern = pattern.replace("(?<", "(?P<")
    (file_pattern,) = manager["managerFilePatterns"]
    file_regex = re.compile(file_pattern.strip("/"))
    for compose_file in ("compose.yaml", "deploy/compose.yaml"):
        assert file_regex.match(compose_file), f"Renovate must scan {compose_file}"
        compose = (REPO_ROOT / compose_file).read_text(encoding="utf-8")
        matches = list(re.finditer(python_pattern, compose))
        assert len(matches) == 1, (
            f"the Renovate regex must match the prefect-server image once in {compose_file}"
        )
        assert matches[0]["currentValue"] == locked_version("prefect")


def test_renovate_groups_prefect_updates_outside_security_alerts() -> None:
    rule = renovate_package_rule(["prefect", "prefect-client", "prefecthq/prefect"])
    assert rule["groupName"] == "prefect"
    assert rule["groupSlug"] == "prefect"
    # Without this condition the group would take vulnerability alerts away from the
    # "security updates" group defined earlier in packageRules.
    assert rule["matchJsonata"] == ["isVulnerabilityAlert = false"]


def test_renovate_never_pins_the_prefect_image_digest() -> None:
    rule = renovate_package_rule(["prefecthq/prefect"])
    assert rule["pinDigests"] is False
    assert set(rule) == {"matchPackageNames", "pinDigests"}, (
        "the pinDigests rule must stay unconditional so it also covers security updates"
    )

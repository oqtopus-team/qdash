"""Check that the Prefect server image in compose.yaml matches the Prefect release in uv.lock.

Renovate lock file maintenance upgrades uv.lock without touching compose.yaml, so the
worker and API can drift ahead of the server they talk to. These tests read both files
directly and need neither Docker nor a network.
"""

import re
from pathlib import Path
from typing import Any

import tomllib
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PREFECT_IMAGE = re.compile(r"^prefecthq/prefect:(?P<version>[^-]+)-python3\.11$")


def locked_version(name: str) -> str:
    """Return the version of a package pinned in uv.lock."""
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    versions = {str(package["version"]) for package in lock["package"] if package["name"] == name}
    assert len(versions) == 1, f"expected one locked version of {name}, found {versions}"
    return versions.pop()


def prefect_server_image() -> str:
    """Return the image of the prefect-server service in compose.yaml."""
    compose: dict[str, Any] = yaml.safe_load(
        (REPO_ROOT / "compose.yaml").read_text(encoding="utf-8")
    )
    image: str = compose["services"]["prefect-server"]["image"]
    return image


def test_prefect_and_prefect_client_are_locked_to_the_same_release() -> None:
    assert locked_version("prefect") == locked_version("prefect-client")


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

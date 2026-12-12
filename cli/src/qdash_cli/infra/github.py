"""QDash releases on GitHub: the latest tag and each release's ``deploy/compose.yaml``."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import yaml

if TYPE_CHECKING:
    from qdash_cli.infra.runtime import RuntimeContext

LATEST_RELEASE_URL = "https://api.github.com/repos/oqtopus-team/qdash/releases/latest"
RELEASE_COMPOSE_URL_TEMPLATE = (
    "https://raw.githubusercontent.com/oqtopus-team/qdash/{ref}/deploy/compose.yaml"
)
# Services every QDash compose.yaml defines; a document without them is not one.
_REQUIRED_SERVICES = ("api", "caddy")
_RELEASE = re.compile(r"\d+\.\d+\.\d+")
# The moving image tags follow the branches their images are built from.
_CHANNEL_REFS = {"beta": "develop", "latest": "main"}


def latest_release_tag(runtime: RuntimeContext) -> str | None:
    """Return the latest release's tag without its leading ``v``, or None.

    The tag is not stripped: surrounding whitespace makes it fail image-tag validation.
    """
    document = runtime.fetch_json(LATEST_RELEASE_URL)
    if not isinstance(document, dict):
        return None
    tag: object = document.get("tag_name")
    if not isinstance(tag, str):
        return None
    version = tag.removeprefix("v")
    return version or None


def compose_ref_for_version(version: str) -> str | None:
    """Return the Git ref whose ``deploy/compose.yaml`` matches image tag ``version``.

    A release ``X.Y.Z`` maps to its ``vX.Y.Z`` tag, ``beta`` to develop, and ``latest`` to
    main; any other tag has no known source, so the answer is None.
    """
    if _RELEASE.fullmatch(version) is not None:
        return f"v{version}"
    return _CHANNEL_REFS.get(version)


def is_release_compose(text: str) -> bool:
    """Return whether ``text`` parses as a QDash compose.yaml with its core services."""
    try:
        document: object = yaml.safe_load(text)
    except yaml.YAMLError:
        return False
    if not isinstance(document, dict):
        return False
    services: object = document.get("services")
    return isinstance(services, dict) and all(name in services for name in _REQUIRED_SERVICES)


def fetch_release_compose(runtime: RuntimeContext, version: str) -> str | None:
    """Return the ``deploy/compose.yaml`` of the QDash release ``version``, or None.

    None when the tag maps to no Git ref, GitHub is unreachable, or the document is not a
    QDash compose.yaml.
    """
    ref = compose_ref_for_version(version)
    if ref is None:
        return None
    text = runtime.fetch_text(RELEASE_COMPOSE_URL_TEMPLATE.format(ref=ref))
    if text is None or not is_release_compose(text):
        return None
    return text

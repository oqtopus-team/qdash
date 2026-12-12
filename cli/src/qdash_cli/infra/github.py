"""The latest QDash release on GitHub, for ``qdash upgrade`` without ``--to``."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from qdash_cli.infra.runtime import RuntimeContext

LATEST_RELEASE_URL = "https://api.github.com/repos/oqtopus-team/qdash/releases/latest"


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

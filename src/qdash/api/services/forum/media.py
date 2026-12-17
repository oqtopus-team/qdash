"""Storage of images embedded in Forum posts."""

from __future__ import annotations

import re
from pathlib import Path
from uuid import uuid4

from starlette.exceptions import HTTPException

from qdash.common.config.paths import resolve_calib_data_base

# Resolved once at import: CALIB_DATA_PATH does not change while the API runs.
FORUM_IMAGE_DIR = resolve_calib_data_base() / "forum"

ALLOWED_CONTENT_TYPES = {
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
}
CONTENT_TYPE_TO_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}
EXT_TO_MEDIA_TYPE: dict[str, str] = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}
MAX_IMAGE_SIZE = 5 * 1024 * 1024
FILENAME_PATTERN = re.compile(r"^[0-9a-f\-]{36}\.(png|jpg|gif|webp)$")


def upload_image(data: bytes, content_type: str) -> str:
    """Validate and save an uploaded forum image, returning its API URL."""
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(
            status_code=400,
            detail=(f"Unsupported image type: {content_type}. Allowed: png, jpeg, gif, webp"),
        )

    if len(data) > MAX_IMAGE_SIZE:
        raise HTTPException(status_code=400, detail="Image exceeds 5MB size limit")

    ext = CONTENT_TYPE_TO_EXT[content_type]
    filename = f"{uuid4()}{ext}"
    dest = FORUM_IMAGE_DIR / filename

    FORUM_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)

    return f"/api/forum/images/{filename}"


def get_image_path(filename: str) -> tuple[Path, str]:
    """Resolve and validate a forum image filename."""
    if not FILENAME_PATTERN.match(filename):
        raise HTTPException(status_code=400, detail="Invalid filename")

    filepath = FORUM_IMAGE_DIR / filename
    if not filepath.is_file():
        raise HTTPException(status_code=404, detail="Image not found")

    ext = Path(filename).suffix.lstrip(".")
    return filepath, EXT_TO_MEDIA_TYPE.get(ext, "application/octet-stream")

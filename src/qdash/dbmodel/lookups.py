"""Shared document lookups used when denormalizing identifiers at write time."""

from typing import cast

from qdash.dbmodel.chip import ChipDocument
from qdash.dbmodel.user import UserDocument


def user_id_for_username(username: str | None) -> str | None:
    """Return the user ID for *username*, or None when it is empty or unknown."""
    if username is None or username == "":
        return None
    user = cast("UserDocument | None", UserDocument.find_one({"username": username}).run())
    return user.user_id if user is not None else None


def current_cooldown_id(*, project_id: str | None, chip_id: str | None) -> str:
    """Return the chip's current cool-down ID, or an empty string when there is none."""
    if project_id is None or project_id == "" or chip_id is None or chip_id == "":
        return ""
    chip = cast(
        "ChipDocument | None",
        ChipDocument.find_one({"project_id": project_id, "chip_id": chip_id}).run(),
    )
    if chip is None:
        return ""
    return chip.current_cooldown_id or ""

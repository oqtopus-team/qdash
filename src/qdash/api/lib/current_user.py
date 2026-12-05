import logging
from typing import cast

from fastapi import Depends

from qdash.api.lib.auth import get_user, username_header

logger = logging.getLogger(__name__)


def get_current_user_id(username: str | None = Depends(username_header)) -> str:
    """Get the current user ID from the username header.

    Parameters
    ----------
    username : str | None
        Username from request header (optional)

    Returns
    -------
    str
        Current user ID

    """
    try:
        if username is not None and username != "":
            logger.debug("Getting current user ID from username")
            user = get_user(username)
            if user and user.user_id:
                logger.debug("Current user ID resolved from username")
                return cast("str", user.user_id)
            if user and user.username:
                logger.debug("Falling back to username as current user ID")
                return cast("str", user.username)
    except Exception as e:
        logger.debug("Error getting user from username: %s", e)

    # Return default user
    default_user = "default"
    logger.debug("Using default user: %s", default_user)
    return default_user

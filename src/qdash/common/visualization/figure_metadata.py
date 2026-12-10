"""Helpers for figure metadata shared by artifact producers and savers.

The helpers live in ``qdash.plugin_sdk`` so backend plugins can tag figures without the
QDash server; this module keeps the server's import path.
"""

from qdash.plugin_sdk import (
    ALLOWED_FIGURE_ROLES,
    FIGURE_ROLE_META_KEY,
    figure_role_suffix,
    set_figure_role,
)

__all__ = [
    "ALLOWED_FIGURE_ROLES",
    "FIGURE_ROLE_META_KEY",
    "figure_role_suffix",
    "set_figure_role",
]

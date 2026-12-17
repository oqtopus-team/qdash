"""Keep backend plotting helpers headless while a workflow runs.

Backend fitting helpers and tasks call ``fig.show()``. On a host with a discoverable browser
(macOS, desktop Linux) Plotly then defaults to its ``"browser"`` renderer, which starts a local
HTTP server per figure; with many MUXes running in parallel that exhausts socket buffers
(``OSError: [Errno 55] No buffer space available``) and stalls the run. Workflow execution
never has a viewer, so the renderer is disabled unless the operator chooses one.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

PLOTLY_RENDERER_ENV = "PLOTLY_RENDERER"


def disable_interactive_plotly() -> None:
    """Make ``fig.show()`` a no-op unless ``PLOTLY_RENDERER`` names a renderer explicitly."""
    if os.environ.get(PLOTLY_RENDERER_ENV, "").strip():
        return
    # Plotly reads this variable on first import and rejects a blank value, so a blank
    # setting is treated as unset rather than passed through.
    os.environ.pop(PLOTLY_RENDERER_ENV, None)
    try:
        import plotly.io as pio
    except ImportError:
        return
    if pio.renderers.default:
        logger.debug("Disabling Plotly renderer %r for headless execution", pio.renderers.default)
    pio.renderers.default = ""

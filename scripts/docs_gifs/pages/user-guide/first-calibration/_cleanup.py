"""Remove the demo chip, flow, configuration and history; the runner calls this after the last GIF."""

from __future__ import annotations

from _journey import cleanup

if __name__ == "__main__":
    cleanup()

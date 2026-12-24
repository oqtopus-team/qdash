"""Example native Qblox configurations shipped with the plugin.

``dummy/`` describes a two-transmon setup on dummy Clusters (no ``ip``), and ``hardware/``
the same wiring for a real Cluster with a placeholder address the hardware-mode preflight
refuses until a lab replaces it. Both pairs are native files a ``HardwareAgent`` loads
unchanged; see the README for the fields each lab must set.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final, Literal

CONFIGS_DIR: Final = Path(__file__).resolve().parent


def example_config_dir(variant: Literal["dummy", "hardware"]) -> Path:
    """Return the directory of the ``dummy`` or ``hardware`` example configuration."""
    return CONFIGS_DIR / variant


__all__ = ["CONFIGS_DIR", "example_config_dir"]

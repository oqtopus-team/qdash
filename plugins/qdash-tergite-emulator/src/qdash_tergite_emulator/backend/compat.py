"""Shims over the device element API that changed between tergite-tuner releases.

tergite-tuner 2026.10 builds on quantify-scheduler, whose transmon is a QCoDeS instrument: its
settings are callable QCoDeS parameters and the instrument must be closed to free its
process-global name. 2026.12 builds on qblox-scheduler 1.0, whose transmon is a Pydantic model:
its settings are plain attributes and ``close()`` only warns. These helpers import nothing from
tergite-tuner or QCoDeS, so they are tested without them.
"""

from __future__ import annotations

from importlib import metadata
from typing import TYPE_CHECKING, Final, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable

# The scheduler distributions tergite-tuner compiles with, newest first: 2026.12 uses
# qblox-scheduler, 2026.10 quantify-scheduler.
SCHEDULER_DISTRIBUTIONS: Final = ("qblox-scheduler", "quantify-scheduler")


class Closable(Protocol):
    """An object with a ``close()`` method, such as a QCoDeS instrument."""

    def close(self) -> None:
        """Release the object."""


def setting_value(setting: object) -> float:
    """Return a device element setting as a float, read from a QCoDeS parameter or a value.

    Raises:
        TypeError: If the setting is neither a number nor a parameter returning one.

    """
    value = setting() if callable(setting) else setting
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError(f"Expected a numeric device element setting, got {value!r}")
    return float(value)


def close_element(element: Closable, instrument_type: type | None) -> None:
    """Close ``element`` only when it is an ``instrument_type`` (a QCoDeS instrument).

    ``instrument_type`` is ``None`` when QCoDeS is not installed, so nothing needs closing.
    """
    if instrument_type is not None and isinstance(element, instrument_type):
        element.close()


def scheduler_version(version: Callable[[str], str] = metadata.version) -> str:
    """Return the name and version of the installed scheduler, such as ``qblox-scheduler 1.0``.

    Raises:
        metadata.PackageNotFoundError: If no scheduler tergite-tuner uses is installed.

    """
    for name in SCHEDULER_DISTRIBUTIONS:
        try:
            return f"{name} {version(name)}"
        except metadata.PackageNotFoundError:
            continue
    raise metadata.PackageNotFoundError(" or ".join(SCHEDULER_DISTRIBUTIONS))

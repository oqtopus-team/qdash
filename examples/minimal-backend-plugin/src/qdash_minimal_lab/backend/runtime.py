"""The runner that drives Minimal Lab hardware through the vendor SDK.

This module is the plugin's only import boundary to the vendor SDK. The session loads it only
when it opens a controller that is not ``mock://`` and no runner factory was injected, and it
imports the SDK only inside :func:`load_vendor_sdk`. QDash imports the backend, the API lists
its tasks, and the tests run without the plugin's ``backend`` extra; only a worker that drives a
controller installs it.

Replace :data:`VENDOR_SDK_MODULE` with your SDK's package, add that package to the ``backend``
extra in ``pyproject.toml``, and fill in :class:`HardwareRunner` with your SDK's calls.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from types import ModuleType

    from qdash_minimal_lab.backend.config import (
        MinimalLabConfig,
    )
    from qdash_minimal_lab.backend.experiment import ExperimentRequest

VENDOR_SDK_MODULE: Final = "minimal_lab_vendor_sdk"
"""The import name of the vendor SDK; replace it with your control software's package."""

MISSING_VENDOR_SDK_MESSAGE: Final = (
    "The minimal_lab backend needs the Minimal Lab SDK to drive a controller. Install the "
    "plugin with its backend extra into the QDash worker environment: "
    "`pip install 'qdash-minimal-lab[backend]'`."
)


def load_vendor_sdk() -> ModuleType:
    """Import the vendor SDK.

    Raises:
        ImportError: If it is not installed, naming the plugin's ``backend`` extra.
    """
    try:
        return importlib.import_module(VENDOR_SDK_MODULE)
    except ImportError as err:
        raise ImportError(MISSING_VENDOR_SDK_MESSAGE) from err


class HardwareRunner:
    """Drives one controller through the vendor SDK; fill in your SDK's calls.

    Args:
        config: The backend configuration; ``config.controller`` is the controller address.
        sdk: The imported vendor SDK.
    """

    def __init__(self, config: MinimalLabConfig, sdk: ModuleType) -> None:
        """Connect to ``config.controller`` with ``sdk``."""
        self.config = config
        self.sdk = sdk

    def run(self, request: ExperimentRequest) -> list[float]:
        """Run ``request`` with the vendor SDK and return the value at each sweep point.

        Dispatch on ``request.experiment`` to the SDK call that builds and runs that
        experiment's sequence on qubit ``request.qid``: sweep ``request.axis`` over
        ``request.sweep``, average ``request.shots`` shots per point, and read the calibration
        values the sequence needs from ``request.parameters``, such as
        ``request.parameters["qubit_frequency_ghz"]`` for ``"t1"``.

        Raises:
            NotImplementedError: Until the experiment is wired to your SDK.
        """
        raise NotImplementedError(
            f"Run the {request.experiment!r} experiment with your SDK's client here"
        )

    def close(self) -> None:
        """Disconnect from the controller."""


def build_runtime_runner(config: MinimalLabConfig) -> HardwareRunner:
    """Load the vendor SDK and connect a runner to ``config.controller``.

    Raises:
        ImportError: If the vendor SDK is not installed, naming the ``backend`` extra.
    """
    return HardwareRunner(config, load_vendor_sdk())

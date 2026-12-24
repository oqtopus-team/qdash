"""The ``demo_emulator`` backend: an in-memory synthetic device, never real hardware."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from typing_extensions import override

from qdash.plugin_sdk import BaseBackend
from qdash_demo_emulator.device import SYNTHETIC_LABEL, SyntheticDevice
from qdash_demo_emulator.plugin import BACKEND_NAME, REQUIRED_SDK_API_VERSION

if TYPE_CHECKING:
    from qdash.plugin_sdk import BackendSessionConfig

VERSION = "0.1.0"


class DemoEmulatorBackend(BaseBackend):
    """Backend QDash builds from each execution's session config.

    ``backend_options`` may set ``noise``, the relative standard deviation of the synthetic
    samples (default 0.01).
    """

    name = BACKEND_NAME
    sdk_api_version: ClassVar[str | None] = REQUIRED_SDK_API_VERSION

    def __init__(self, config: BackendSessionConfig) -> None:
        self.chip_id = config["chip_id"]
        options = dict(config.get("backend_options") or {})
        noise = options.get("noise", 0.01)
        if isinstance(noise, bool) or not isinstance(noise, int | float) or not 0 <= noise < 1:
            msg = f"demo_emulator backend option 'noise' must be a number in [0, 1), not {noise!r}"
            raise ValueError(msg)
        self.noise = float(noise)
        self._device: SyntheticDevice | None = None

    @override
    def connect(self) -> None:
        self.get_instance()

    @override
    def disconnect(self) -> None:
        self._device = None

    @property
    @override
    def is_connected(self) -> bool:
        return self._device is not None

    @override
    def version(self) -> str:
        return f"demo_emulator {VERSION} ({SYNTHETIC_LABEL})"

    @override
    def get_instance(self) -> SyntheticDevice:
        if self._device is None:
            self._device = SyntheticDevice(noise=self.noise)
        return self._device

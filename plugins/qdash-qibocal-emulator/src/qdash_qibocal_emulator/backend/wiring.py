"""Conversion of a Qibolab ``Platform`` into QDash's hardware-neutral ``WiringIR``.

The platform is read by attribute, as Qibolab 0.2 lays it out, so this module imports
neither Qibolab nor Qibocal: ``platform.qubits`` maps each qubit to an object whose
``drive``, ``drive_extra``, ``flux``, ``probe`` and ``acquisition`` name channels, and each
instrument in ``platform.instruments`` that is a controller lists its ``channels``. A
channel may name the controller port it uses (``device`` and ``path``), its local
oscillator (``lo``) and, for acquisition, its probe channel (``probe``) and TWPA pump
(``twpa_pump``).

Each qubit claims every channel it uses and the controller port behind each one, so two
qubits on a shared readout line or port never run in the same round. Local oscillators,
TWPA pumps and controllers become qubit tags; ``controller_exclusive=True`` also makes a
controller a claim, for hardware that plays one sequence per controller at a time.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final

from qdash.plugin_sdk import WiringIR

SOURCE_FORMAT: Final = "qibolab-platform"
_CHANNEL_ROLES: Final = ("drive", "flux", "probe", "acquisition")


def _channel_ids(qubit: Any) -> list[str]:
    """The channel IDs a Qibolab qubit uses, in role order, skipping unset roles."""
    ids: list[Any] = [getattr(qubit, role, None) for role in _CHANNEL_ROLES]
    extra = getattr(qubit, "drive_extra", None)
    if isinstance(extra, Mapping):
        ids.extend(extra.values())
    return [str(channel_id) for channel_id in ids if channel_id is not None]


def _controllers(platform: Any) -> dict[str, tuple[str, Mapping[str, Any]]]:
    """Channel ID -> (controller name, the controller's channels)."""
    found: dict[str, tuple[str, Mapping[str, Any]]] = {}
    instruments = getattr(platform, "instruments", None)
    if not isinstance(instruments, Mapping):
        return found
    for name, instrument in instruments.items():
        channels = getattr(instrument, "channels", None)
        if isinstance(channels, Mapping):
            for channel_id in channels:
                found[str(channel_id)] = (str(name), channels)
    return found


def _channel_claims(
    channel_id: str, controllers: Mapping[str, tuple[str, Mapping[str, Any]]]
) -> tuple[set[str], set[str], str | None]:
    """Claims and tags of one channel, and the controller that owns it."""
    claims = {f"channel:{channel_id}"}
    tags: set[str] = set()
    owner = controllers.get(channel_id)
    if owner is None:
        return claims, tags, None
    controller, channels = owner
    channel = channels[channel_id]
    path = getattr(channel, "path", None)
    if path:
        # Port numbers repeat across the devices of one controller, so the device keeps
        # ``device-a/1`` and ``device-b/1`` apart.
        device = getattr(channel, "device", None)
        claims.add(f"port:{controller}/{device}/{path}" if device else f"port:{controller}/{path}")
    lo = getattr(channel, "lo", None)
    if lo:
        tags.add(f"lo:{lo}")
    pump = getattr(channel, "twpa_pump", None)
    if pump:
        tags.add(f"twpa:{pump}")
    probe = getattr(channel, "probe", None)
    if probe:
        claims.add(f"channel:{probe}")
    return claims, tags, controller


def platform_to_wiring_ir(
    platform: Any, *, qids: Iterable[str] | None = None, controller_exclusive: bool = False
) -> WiringIR:
    """The ``WiringIR`` of a Qibolab platform's qubits.

    Qubit IDs become strings, as QDash names qubits. ``qids`` limits the result to those
    qubits; by default every qubit of ``platform.qubits`` is described.
    """
    controllers = _controllers(platform)
    wanted = None if qids is None else set(qids)
    qubit_resources: dict[str, set[str]] = {}
    qubit_tags: dict[str, set[str]] = {}
    for qubit_id, qubit in platform.qubits.items():
        qid = str(qubit_id)
        if wanted is not None and qid not in wanted:
            continue
        claims: set[str] = set()
        tags: set[str] = set()
        for channel_id in _channel_ids(qubit):
            channel_claims, channel_tags, controller = _channel_claims(channel_id, controllers)
            claims |= channel_claims
            tags |= channel_tags
            if controller is not None:
                tags.add(f"controller:{controller}")
                if controller_exclusive:
                    claims.add(f"controller:{controller}")
        qubit_resources[qid] = claims
        qubit_tags[qid] = tags
    return WiringIR(
        qubit_resources=qubit_resources,
        qubit_tags=qubit_tags,
        metadata={"source_format": SOURCE_FORMAT, "controller_exclusive": controller_exclusive},
    )

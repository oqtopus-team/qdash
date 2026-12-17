"""Schema definitions for device_topology router."""

import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Position(BaseModel):
    """Position of the qubit on the device."""

    x: float
    y: float


class MeasError(BaseModel):
    """Measurement error of the qubit."""

    prob_meas1_prep0: float
    prob_meas0_prep1: float
    readout_assignment_error: float


class QubitLifetime(BaseModel):
    """Qubit lifetime of the qubit."""

    t1: float
    t2: float


class QubitGateDuration(BaseModel):
    """Gate duration of the qubit."""

    rz: int
    sx: int
    x: int


class Qubit(BaseModel):
    """Qubit information."""

    id: int
    physical_id: int
    position: Position
    fidelity: float
    meas_error: MeasError
    qubit_lifetime: QubitLifetime
    gate_duration: QubitGateDuration


class CouplingGateDuration(BaseModel):
    """Gate duration of the coupling."""

    rzx90: int


class Coupling(BaseModel):
    """Coupling information."""

    control: int
    target: int
    fidelity: float
    gate_duration: CouplingGateDuration


class Device(BaseModel):
    """Device information."""

    name: str
    device_id: str
    qubits: list[Qubit]
    couplings: list[Coupling]
    calibrated_at: datetime | str


_UNLIMITED_WITHIN_VALUES = frozenset({"all", "none"})
_DURATION_PATTERN = re.compile(
    r"(?:(?P<weeks>\d+)w)?(?:(?P<days>\d+)d)?(?:(?P<hours>\d+)h)?"
    r"(?:(?P<minutes>\d+)m)?(?:(?P<seconds>\d+)s)?",
    re.IGNORECASE | re.ASCII,
)
# Require the extended ISO 8601 date form so loose strings such as "12345" or the
# basic "20261208" form are not mistaken for timestamps.
_ISO_DATE_PREFIX_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}(?:[Tt ].+)?", re.ASCII)


def parse_within(value: str) -> timedelta | datetime | None:
    """Parse a freshness window expression.

    Returns ``None`` for an unlimited window (``all`` or ``none``), a positive
    ``timedelta`` for a relative duration such as ``6h`` or ``2d12h``, or a
    timezone-aware ``datetime`` for an ISO 8601 date or datetime. Naive values
    are interpreted as UTC, and a date-only value means midnight UTC.

    Raises
    ------
    ValueError
        If ``value`` is empty or not one of the supported formats.

    """
    text = value.strip()
    if not text:
        raise ValueError("within must not be empty")
    if text.lower() in _UNLIMITED_WITHIN_VALUES:
        return None

    duration_match = _DURATION_PATTERN.fullmatch(text)
    if duration_match is not None and any(duration_match.groupdict().values()):
        parts = {unit: int(amount or 0) for unit, amount in duration_match.groupdict().items()}
        try:
            duration = timedelta(**parts)
        except OverflowError as err:
            raise ValueError(f"within duration is too large: {value!r}") from err
        if duration <= timedelta(0):
            raise ValueError(f"within duration must be positive: {value!r}")
        return duration

    if _ISO_DATE_PREFIX_PATTERN.fullmatch(text) is not None:
        try:
            parsed = datetime.fromisoformat(text)
            # Converting an aware value near datetime.min/max to UTC can overflow.
            return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
        except (ValueError, OverflowError) as err:
            raise ValueError(f"within is not a valid ISO 8601 date or datetime: {value!r}") from err

    raise ValueError(
        f"Unsupported within value {value!r}. Use 'all'/'none', a duration such as "
        "'30m', '6h', '3d', '1w', or '2d12h', or an ISO 8601 date or datetime."
    )


class FidelityCondition(BaseModel):
    """Condition for fidelity filtering."""

    min: float
    max: float
    is_within_24h: bool = Field(
        default=True,
        description=(
            "Use only values calibrated within the last 24 hours. Ignored when `within` is set."
        ),
    )
    within: str | None = Field(
        default=None,
        description=(
            "Freshness window for calibrated values; overrides `is_within_24h` when set. "
            "Accepts 'all' or 'none' for no time restriction, a relative duration built "
            "from w/d/h/m/s units (for example '30m', '6h', '72h', '3d', '1w', '2d12h'), "
            "or an ISO 8601 date or datetime cutoff (for example '2026-12-08' or "
            "'2026-12-08T09:00:00+09:00'). Naive and date-only values are interpreted as UTC. "
            "Values calibrated before the cutoff fall back to defaults."
        ),
        examples=["72h", "all", "2026-12-08T09:00:00+09:00"],
    )
    metric: str | None = None

    @field_validator("within")
    @classmethod
    def _validate_within(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parse_within(value)
        return value.strip()

    def resolve_cutoff(self, reference: datetime) -> datetime | None:
        """Return the earliest accepted calibration time, or ``None`` for no limit.

        Parameters
        ----------
        reference : datetime
            Timezone-aware "now" that relative windows are measured from.

        """
        if self.within is None:
            return reference - timedelta(hours=24) if self.is_within_24h else None
        window = parse_within(self.within)
        if isinstance(window, timedelta):
            try:
                return reference - window
            except OverflowError:
                # The window reaches past the earliest representable time, so nothing is too old.
                return None
        return window


class Condition(BaseModel):
    """Condition for filtering device topology."""

    model_config = ConfigDict(extra="forbid")

    coupling_fidelity: FidelityCondition
    qubit_fidelity: FidelityCondition
    readout_fidelity: FidelityCondition
    cr_direction: Literal["forward", "inverse", "mix"] | None = Field(
        default="mix",
        description=(
            "Optional CR direction filter. "
            "forward uses the topology coupling order; inverse uses the reverse order; "
            "mix returns both available calibrated directions. "
            "When omitted, mix is used."
        ),
    )
    only_maximum_connected: bool = True

    @model_validator(mode="before")
    @classmethod
    def _normalize_cr_direction_alias(cls, data: Any) -> Any:
        if isinstance(data, dict) and "crDirection" in data and "cr_direction" not in data:
            normalized = dict(data)
            normalized["cr_direction"] = normalized.pop("crDirection")
            return normalized
        return data


class DeviceTopologyRequest(BaseModel):
    """Request model for device topology."""

    model_config = ConfigDict(extra="forbid")

    name: str = "anemone"
    device_id: str = "anemone"
    qubits: list[str] = ["0", "1", "2", "3", "4", "5"]
    exclude_couplings: list[str] = []
    condition: Condition = Field(
        default_factory=lambda: Condition(
            coupling_fidelity=FidelityCondition(min=0.0, max=1.0, is_within_24h=True),
            qubit_fidelity=FidelityCondition(min=0.0, max=1.0, is_within_24h=True),
            readout_fidelity=FidelityCondition(min=0.0, max=1.0, is_within_24h=True),
            only_maximum_connected=True,
        )
    )

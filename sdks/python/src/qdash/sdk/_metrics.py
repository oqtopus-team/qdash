"""The server's metrics display configuration, reached as ``QDash.metrics``.

``QDash.metrics.config()`` reads the metadata the dashboard uses to show qubit and coupling
metrics (titles, units, scales), the heatmap color scale and the CDF groups, in one request.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from typing_extensions import override

from qdash.sdk._http import api_errors, read_options

if TYPE_CHECKING:
    from qdash.sdk._config import QDashConfig
    from qdash.sdk._generated.client import QDashApi


def _empty() -> Mapping[str, Any]:
    return MappingProxyType({})


def _section(payload: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    """A top-level section as a read-only view; an absent or non-object section is empty."""
    value = payload.get(name)
    return MappingProxyType(dict(value)) if isinstance(value, Mapping) else _empty()


@dataclass(frozen=True, repr=False)
class MetricsConfig:
    """The metrics display configuration as the server reported it.

    ``qubit_metrics`` and ``coupling_metrics`` map a metric name to its display metadata.
    ``color_scale`` and ``cdf_groups`` are the heatmap and CDF settings. A section the server
    left out (only ``cdf_groups`` is optional in the API contract) is an empty mapping. ``raw``
    is the whole response, including sections a newer server adds. The mappings are read-only views, not deep copies: nested values stay as
    reported and mutable.
    """

    qubit_metrics: Mapping[str, Mapping[str, Any]] = field(default_factory=_empty)
    coupling_metrics: Mapping[str, Mapping[str, Any]] = field(default_factory=_empty)
    color_scale: Mapping[str, Any] = field(default_factory=_empty)
    cdf_groups: Mapping[str, Any] = field(default_factory=_empty)
    raw: Mapping[str, Any] = field(default_factory=_empty, compare=False)

    @classmethod
    def from_reported(cls, payload: Mapping[str, Any]) -> MetricsConfig:
        return cls(
            qubit_metrics=_section(payload, "qubit_metrics"),
            coupling_metrics=_section(payload, "coupling_metrics"),
            color_scale=_section(payload, "color_scale"),
            cdf_groups=_section(payload, "cdf_groups"),
            raw=MappingProxyType(dict(payload)),
        )

    @override
    def __repr__(self) -> str:
        return (
            f"MetricsConfig(qubit_metrics={len(self.qubit_metrics)}, "
            f"coupling_metrics={len(self.coupling_metrics)})"
        )


class Metrics:
    """Metrics metadata of the server, reached as ``QDash.metrics``."""

    def __init__(self, api: QDashApi, config: QDashConfig) -> None:
        self._api = api
        self._config = config

    def config(self) -> MetricsConfig:
        """The metrics display configuration; one request, retried within ``read_attempts``."""
        with api_errors():
            reported = self._api.metrics.get_metrics_config(
                request_options=read_options(self._config)
            )
        # The generated client validates the body into a model (a non-object or off-contract
        # body is a transport error); dump only the fields the server sent so ``raw`` and the
        # sections mirror the response, including fields a newer server adds.
        payload: dict[str, Any] = reported.model_dump(
            mode="json", by_alias=True, exclude_unset=True
        )
        return MetricsConfig.from_reported(payload)

    @override
    def __repr__(self) -> str:
        return "Metrics()"

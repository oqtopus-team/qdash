"""Metrics display configuration: QDash.metrics.config()."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from test_sdk_session import Server

from qdash.sdk import (
    Metrics,
    MetricsConfig,
    QDash,
    QDashApiError,
    QDashAuthError,
    QDashNotFoundError,
    QDashTransportError,
)

CONFIG = "/metrics/config"


def config_body(**extra: Any) -> dict[str, Any]:
    return {
        "qubit_metrics": {
            "t1": {"title": "T1", "unit": "us", "scale": 1e6},
            "qubit_frequency": {"title": "Frequency", "unit": "GHz"},
        },
        "coupling_metrics": {"zx90_gate_fidelity": {"title": "ZX90", "unit": "%"}},
        "color_scale": {"colors": ["#000", "#fff"]},
        "cdf_groups": {"coherence": {"metrics": ["t1", "t2_echo"]}},
        **extra,
    }


def test_config_reads_every_section_scoped_to_the_project() -> None:
    server = Server({("GET", CONFIG): [httpx.Response(200, json=config_body(added_later=[1]))]})
    with server.session(project_id="project-b") as qdash:
        assert isinstance(qdash.metrics, Metrics)
        config = qdash.metrics.config()

    assert isinstance(config, MetricsConfig)
    assert server.paths() == [("GET", CONFIG)]
    assert server.requests[0].headers["X-Project-Id"] == "project-b"
    assert set(config.qubit_metrics) == {"t1", "qubit_frequency"}
    assert config.qubit_metrics["t1"] == {"title": "T1", "unit": "us", "scale": 1e6}
    assert config.coupling_metrics["zx90_gate_fidelity"]["title"] == "ZX90"
    assert config.color_scale == {"colors": ["#000", "#fff"]}
    assert config.cdf_groups == {"coherence": {"metrics": ["t1", "t2_echo"]}}
    assert config.raw["added_later"] == [1]
    assert dict(config.raw) == config_body(added_later=[1])
    assert repr(config) == "MetricsConfig(qubit_metrics=2, coupling_metrics=1)"
    assert repr(qdash.metrics) == "Metrics()"


def test_config_sections_are_read_only() -> None:
    server = Server({("GET", CONFIG): [httpx.Response(200, json=config_body())]})
    config = server.session().metrics.config()

    with pytest.raises(TypeError):
        config.qubit_metrics["t1"] = {}  # ty: ignore[invalid-assignment]
    with pytest.raises(TypeError):
        config.raw["qubit_metrics"] = {}  # ty: ignore[invalid-assignment]
    with pytest.raises(AttributeError):
        config.color_scale = {}  # ty: ignore[invalid-assignment]


def test_missing_sections_are_empty_mappings() -> None:
    server = Server({("GET", CONFIG): [httpx.Response(200, json={"qubit_metrics": {"t1": {}}})]})
    config = server.session().metrics.config()

    assert dict(config.qubit_metrics) == {"t1": {}}
    assert (config.coupling_metrics, config.color_scale, config.cdf_groups) == ({}, {}, {})
    assert dict(config.raw) == {"qubit_metrics": {"t1": {}}}


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, QDashAuthError),
        (403, QDashAuthError),
        (404, QDashNotFoundError),
        (500, QDashApiError),
    ],
)
def test_errors_are_translated(status: int, error: type[QDashApiError]) -> None:
    server = Server({("GET", CONFIG): [httpx.Response(status, json={"detail": "nope"})]})
    config = server.config().model_copy(update={"read_attempts": 1})
    with pytest.raises(error, match="nope") as raised:
        QDash(config, http_client=server.http_client()).metrics.config()
    assert raised.value.status_code == status


def test_a_connection_failure_is_a_transport_error() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    server = Server()
    config = server.config().model_copy(update={"read_attempts": 1})
    qdash = QDash(config, http_client=httpx.Client(transport=httpx.MockTransport(refuse)))
    with pytest.raises(QDashTransportError):
        qdash.metrics.config()


@pytest.mark.parametrize("payload", [b"[1, 2]", b'"config"', b"null"])
def test_a_payload_that_is_not_an_object_is_a_transport_error(payload: bytes) -> None:
    response = httpx.Response(200, content=payload, headers={"content-type": "application/json"})
    server = Server({("GET", CONFIG): [response]})
    with pytest.raises(QDashTransportError) as raised:
        server.session().metrics.config()
    assert raised.value.status_code == 200


def test_config_retries_transient_statuses_within_read_attempts() -> None:
    server = Server(
        {
            ("GET", CONFIG): [
                httpx.Response(503, headers={"retry-after-ms": "1"}),
                httpx.Response(200, json=config_body()),
            ]
        }
    )
    assert len(server.session().metrics.config().qubit_metrics) == 2
    assert len(server.requests) == 2

    server = Server({("GET", CONFIG): [httpx.Response(503, headers={"retry-after-ms": "1"})]})
    config = server.config().model_copy(update={"read_attempts": 1})
    with pytest.raises(QDashApiError):
        QDash(config, http_client=server.http_client()).metrics.config()
    assert len(server.requests) == 1

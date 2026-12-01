"""In-process HTTP client for driving the QDash SDK against the API app in tests."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from fastapi.testclient import TestClient
from typing_extensions import override

if TYPE_CHECKING:
    import httpx


class SdkTestClient(TestClient):
    """TestClient that tolerates the per-request ``timeout`` the generated SDK always sends.

    An in-process ASGI call cannot time out, and Starlette warns whenever the argument is
    passed, so it is dropped instead of being forwarded.
    """

    @override
    def request(self, method: str, url: Any, *, timeout: Any = None, **kwargs: Any) -> Any:
        return super().request(method, url, **kwargs)


def sdk_http_client(test_client: TestClient) -> httpx.Client:
    """Return an SDK-ready client answering from the same app as ``test_client``."""
    # TestClient is an httpx-compatible client that answers from the app in process.
    return cast("httpx.Client", SdkTestClient(test_client.app))

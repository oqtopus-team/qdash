"""The application ``qdash server start --server granian`` serves: the API behind trusted proxies.

uvicorn and gunicorn read ``FORWARDED_ALLOW_IPS`` themselves. Granian has no such option and
offers an ASGI wrapper instead, so its workers load :func:`create_granian_app`, which wraps the
unchanged API application. Only Granian imports this module's factory; the ``granian`` package
is imported when the factory runs.

Granian's wrapper takes ``X-Forwarded-Proto`` only from a request that also carries
``X-Forwarded-For``. Caddy sends both.
"""

from __future__ import annotations

import ipaddress
import os
from typing import TYPE_CHECKING

from qdash.runtime.server import FORWARDED_ALLOW_IPS_ENV, ServerOptionsError

if TYPE_CHECKING:
    from starlette.types import ASGIApp

DEFAULT_TRUSTED_HOSTS = "127.0.0.1"
"""The peer trusted without ``FORWARDED_ALLOW_IPS``, as with uvicorn."""


def parse_forwarded_allow_ips(value: str | None) -> list[str] | str:
    """The trusted peers ``value`` names: ``"*"``, or IP addresses and CIDR networks.

    As with uvicorn, None (unset) trusts loopback, and a value set to nothing trusts no peer.

    Granian's wrapper accepts any string and never matches one that is not an address, so a
    typing error would silently drop the proxy's headers; it is refused here instead.

    Raises:
        ServerOptionsError: An entry is empty, is neither an address nor a network, or is ``*``
            next to other entries.
    """
    if value is None:
        return DEFAULT_TRUSTED_HOSTS
    text = value.strip()
    if not text:
        return []
    if text == "*":
        return text
    hosts = [entry.strip() for entry in text.split(",")]
    for host in hosts:
        if host == "*":
            msg = f"{FORWARDED_ALLOW_IPS_ENV} cannot combine * with other entries: {text!r}"
            raise ServerOptionsError(msg)
        try:
            if "%" in host:
                msg = "an IPv6 scope is not supported"
                raise ValueError(msg)  # noqa: TRY301 - reported like the other invalid entries
            if "/" in host:
                ipaddress.ip_network(host)
            else:
                ipaddress.ip_address(host)
        except ValueError as exc:
            msg = (
                f"{FORWARDED_ALLOW_IPS_ENV} (--forwarded-allow-ips) must be * or a comma-separated "
                f"list of IP addresses and CIDR networks; {host!r} is neither: {exc}"
            )
            raise ServerOptionsError(msg) from exc
    return hosts


def create_granian_app() -> ASGIApp:
    """The QDash API with the client and scheme that trusted proxies forward.

    Each Granian worker calls this once. The application keeps its own ``root_path`` and
    lifespan: the wrapper passes lifespan events through.
    """
    from granian.utils.proxies import wrap_asgi_with_proxy_headers

    from qdash.api.app import create_app

    trusted_hosts = parse_forwarded_allow_ips(os.environ.get(FORWARDED_ALLOW_IPS_ENV))
    wrapped: ASGIApp = wrap_asgi_with_proxy_headers(create_app(), trusted_hosts=trusted_hosts)
    return wrapped

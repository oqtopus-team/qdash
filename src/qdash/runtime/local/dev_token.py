"""An API token of a disposable development instance, for scripts and agents.

The generated admin login of an instance is a file only its user can read. This module exchanges
it for the API token of that admin, and refuses every instance that is not a running, loopback,
``--dev --ephemeral`` one.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict

from qdash.runtime.instance import InstanceLayout, StateReadError, lock_is_held, read_state
from qdash.runtime.local.report import instance_urls
from qdash.runtime.processes import owns

if TYPE_CHECKING:
    from pathlib import Path

    from qdash.runtime.instance import InstanceState

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
LOGIN_TIMEOUT = 15.0


class DevTokenError(RuntimeError):
    """The instance is not one this command serves, or the sign-in failed."""


class DevToken(TypedDict):
    """The output of ``qdash server dev-token --json``."""

    access_token: str
    token_type: str
    username: str
    project_id: str | None
    url: str
    api_url: str


def _dev_instance(layout: InstanceLayout) -> InstanceState:
    """The running instance in ``layout``, once it is known to be a disposable local one."""
    try:
        state = read_state(layout.state_file)
    except StateReadError as exc:
        raise DevTokenError(str(exc)) from exc
    if state is None or not lock_is_held(layout) or not owns(state.supervisor):
        msg = f"no QDash server is running in {layout.home}"
        raise DevTokenError(msg)
    if not state.ephemeral:
        msg = f"the instance in {layout.home} is persistent; dev-token needs --ephemeral"
        raise DevTokenError(msg)
    if not state.dev:
        msg = f"the instance in {layout.home} does not run with --dev"
        raise DevTokenError(msg)
    if state.host is None:
        msg = f"{layout.state_file} does not record the interface the instance listens on"
        raise DevTokenError(msg)
    if state.host not in LOOPBACK_HOSTS:
        msg = f"the instance in {layout.home} listens on {state.host}, not only on loopback"
        raise DevTokenError(msg)
    if not state.ready:
        msg = f"the instance in {layout.home} is still starting"
        raise DevTokenError(msg)
    return state


def fetch_dev_token(home: Path) -> DevToken:
    """Sign in to the instance in ``home`` as its generated admin.

    Raises:
        DevTokenError: The instance is refused, has no generated admin, or rejects the login.
    """
    import httpx

    from qdash.runtime.bootstrap import BootstrapError, read_admin_credentials

    layout = InstanceLayout(home)
    state = _dev_instance(layout)
    urls = instance_urls(state)
    url, api_url = urls["url"], urls["api_url"]
    if url is None or api_url is None:
        msg = f"{layout.state_file} records no API port"
        raise DevTokenError(msg)
    try:
        login = read_admin_credentials(layout.admin_credentials_file)
    except (BootstrapError, OSError) as exc:
        msg = f"cannot read the admin login in {layout.admin_credentials_file}"
        raise DevTokenError(msg) from exc
    if login is None:
        msg = f"the instance in {layout.home} has no generated admin login"
        raise DevTokenError(msg)
    try:
        # trust_env=False: a proxy from the environment must not receive the password.
        with httpx.Client(trust_env=False, timeout=LOGIN_TIMEOUT) as client:
            response = client.post(
                f"{api_url}/auth/login",
                data={"username": login.username, "password": login.password},
            )
    except httpx.HTTPError as exc:
        msg = f"cannot reach the API at {api_url}: {type(exc).__name__}"
        raise DevTokenError(msg) from exc
    if response.status_code != httpx.codes.OK:
        msg = f"the API at {api_url} refused the generated login (HTTP {response.status_code})"
        raise DevTokenError(msg)
    try:
        body = response.json()
        return {
            "access_token": str(body["access_token"]),
            "token_type": str(body["token_type"]),
            "username": str(body["username"]),
            "project_id": body.get("default_project_id"),
            "url": url,
            "api_url": api_url,
        }
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        msg = f"the API at {api_url} answered the login with an unexpected body"
        raise DevTokenError(msg) from exc

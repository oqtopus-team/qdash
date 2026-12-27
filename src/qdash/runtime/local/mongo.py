"""The managed local ``mongod``: its command line, credentials, readiness, and auth setup.

The local ``mongod`` always runs with ``--auth`` on ``127.0.0.1``. QDash generates one root
user per instance and stores it in ``<home>/config/mongo-credentials.json`` with mode
``0600``; it is passed to the server, migrations, and worker through the usual
``MONGO_INITDB_ROOT_USERNAME`` and ``MONGO_INITDB_ROOT_PASSWORD`` variables and never printed.

First start: the dbpath is empty, so MongoDB's localhost exception lets a client on
``127.0.0.1`` create the first user without credentials. :func:`bootstrap_auth` creates the
root user that way, checks that it can authenticate, and records ``auth_initialized`` in the
data marker. Later starts skip the creation and only check the stored credentials. Once a
user exists the localhost exception closes, so the server is never left open.
"""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from qdash.runtime.binaries.mongod import (
    DataMarker,
    MongodError,
    read_data_marker,
    write_data_marker,
)

if TYPE_CHECKING:
    from pathlib import Path

LOCAL_USERNAME = "qdash-local"
LOOPBACK = "127.0.0.1"
SOCKET_TIMEOUT_MS = 5000


@dataclass(frozen=True)
class MongoCredentials:
    """The local root user. ``repr`` hides the password."""

    username: str
    password: str = field(repr=False)


def load_or_create_credentials(path: Path) -> MongoCredentials:
    """The credentials stored at ``path``; generate and store them (0600) when absent."""
    if path.exists():
        mode = path.stat().st_mode & 0o777
        if mode & 0o077:
            path.chmod(0o600)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return MongoCredentials(username=str(raw["username"]), password=str(raw["password"]))
        except (ValueError, KeyError, TypeError) as exc:
            msg = f"{path} is not a valid QDash credentials file"
            raise MongodError(msg) from exc
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    credentials = MongoCredentials(LOCAL_USERNAME, secrets.token_urlsafe(32))
    payload = json.dumps({"username": credentials.username, "password": credentials.password})
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(payload + "\n")
    return credentials


def mongod_argv(mongod: Path, dbpath: Path, port: int) -> list[str]:
    """The ``mongod`` command line: loopback only, access control on, no Unix socket."""
    return [
        str(mongod),
        "--dbpath",
        str(dbpath),
        "--port",
        str(port),
        "--bind_ip",
        LOOPBACK,
        "--auth",
        "--nounixsocket",
    ]


def _client(port: int, credentials: MongoCredentials | None = None) -> Any:
    from pymongo import MongoClient

    options: dict[str, Any] = {
        "directConnection": True,
        "serverSelectionTimeoutMS": 1000,
        "connectTimeoutMS": 1000,
        # Bound every read, so a mongod that accepts the connection but stalls cannot hang
        # the startup (a readiness probe or the auth bootstrap) indefinitely.
        "socketTimeoutMS": SOCKET_TIMEOUT_MS,
    }
    if credentials is not None:
        options |= {
            "username": credentials.username,
            "password": credentials.password,
            "authSource": "admin",
        }
    return MongoClient(LOOPBACK, port, **options)


def mongo_ping(port: int) -> bool:
    """Whether ``mongod`` on ``port`` answers ``ping``; it needs no authentication."""
    from pymongo.errors import PyMongoError

    client = _client(port)
    try:
        client.admin.command("ping")
    except PyMongoError:
        return False
    finally:
        client.close()
    return True


def _authenticates(port: int, credentials: MongoCredentials) -> bool:
    from pymongo.errors import OperationFailure, PyMongoError

    client = _client(port, credentials)
    try:
        client.admin.command("listDatabases", nameOnly=True)
    except OperationFailure:
        return False
    except PyMongoError as exc:
        msg = f"could not reach the local MongoDB on port {port}: {type(exc).__name__}"
        raise MongodError(msg) from exc
    finally:
        client.close()
    return True


def bootstrap_auth(
    port: int, credentials: MongoCredentials, marker_path: Path, version: str
) -> None:
    """Create the root user on first start, then require that the credentials work."""
    from pymongo.errors import OperationFailure, PyMongoError

    marker = read_data_marker(marker_path)
    if marker is None or not marker.auth_initialized:
        client = _client(port)
        try:
            client.admin.command(
                "createUser",
                credentials.username,
                pwd=credentials.password,
                roles=[{"role": "root", "db": "admin"}],
            )
        except OperationFailure as exc:
            if not _authenticates(port, credentials):
                msg = (
                    "the local MongoDB already has users, and the credentials in "
                    f"{marker_path.parent.parent.parent / 'config'} do not match them"
                )
                raise MongodError(msg) from exc
        except PyMongoError as exc:
            msg = f"could not create the local MongoDB user: {type(exc).__name__}"
            raise MongodError(msg) from exc
        finally:
            client.close()
    if not _authenticates(port, credentials):
        msg = "the local MongoDB rejected the stored QDash credentials"
        raise MongodError(msg)
    write_data_marker(marker_path, DataMarker(version=version, auth_initialized=True))

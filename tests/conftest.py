"""Root configuration for tests.

This module provides pytest fixtures for testing the QDash API.
It uses mongomock for in-memory MongoDB testing, eliminating the need
for a real MongoDB instance.
"""

import os
import sys
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

# Mock prefect module before any imports
# This is necessary because prefect has pydantic version conflicts with qubex
if "prefect" not in sys.modules:

    def _mock_decorator(*args: Any, **kwargs: Any) -> Any:
        """Mock decorator that handles both @decorator and @decorator() syntax."""
        if len(args) == 1 and callable(args[0]) and not kwargs:
            # Called as @decorator without parentheses
            return args[0]
        # Called as @decorator() with parentheses
        return lambda f: f

    prefect_mock = MagicMock()
    prefect_mock.flow = _mock_decorator
    prefect_mock.task = _mock_decorator
    prefect_mock.get_run_logger = MagicMock(return_value=MagicMock())
    sys.modules["prefect"] = prefect_mock
    sys.modules["prefect.client"] = MagicMock()
    sys.modules["prefect.client.orchestration"] = MagicMock()
    sys.modules["prefect.client.schemas"] = MagicMock()
    sys.modules["prefect.client.schemas.actions"] = MagicMock()
    sys.modules["prefect.client.schemas.filters"] = MagicMock()
    sys.modules["prefect.client.schemas.schedules"] = MagicMock()
    sys.modules["prefect.client.schemas.sorting"] = MagicMock()
    sys.modules["prefect.deployments"] = MagicMock()
    sys.modules["prefect.exceptions"] = MagicMock()
    sys.modules["prefect.states"] = MagicMock()
    sys.modules["prefect.client.schemas.objects"] = MagicMock()
    sys.modules["prefect.events"] = MagicMock()
    sys.modules["prefect.events.actions"] = MagicMock()
    sys.modules["prefect.events.schemas"] = MagicMock()
    sys.modules["prefect.events.schemas.automations"] = MagicMock()
    sys.modules["prefect.events.schemas.events"] = MagicMock()

import mongomock
import mongomock.aggregate
import pytest
from pymongo import IndexModel
from pymongo.database import Database
from pymongo.errors import OperationFailure

# Configure pytest-asyncio
pytest_plugins = ("pytest_asyncio",)

# Force test environment - override any existing value
# This must be set before importing any app modules
os.environ["ENV"] = "test"
os.environ.setdefault("CLIENT_URL", "http://localhost:3000")
os.environ.setdefault("PREFECT_API_URL", "http://localhost:4200/api")
# The qdash-slack plugin's settings: a developer's real webhook or bot must not reach tests.
for _slack_plugin_setting in (
    "QDASH_SLACK_WEBHOOK_URL",
    "QDASH_SLACK_BOT_TOKEN",
    "QDASH_SLACK_CHANNEL_ID",
    "QDASH_SLACK_AGENT_CHANNEL_ID",
    "QDASH_SLACK_EVENTS",
    "QDASH_SLACK_TIMEOUT_SECONDS",
):
    os.environ.pop(_slack_plugin_setting, None)
os.environ.setdefault("POSTGRES_DATA_PATH", "/tmp/postgres")
os.environ.setdefault("MONGO_DATA_PATH", "/tmp/mongo")
os.environ.setdefault("CALIB_DATA_PATH", "/tmp/calib")
# Tests read config/ through ConfigLoader._CONFIG_DIR, never a developer's own config tree.
os.environ.pop("QDASH_CONFIG_DIR", None)
# Nor a developer's configuration override layer.
os.environ.pop("QDASH_CONFIG_OVERRIDE_DIR", None)
# Nor a developer's QDash home, which moves the plugin data directories under it.
os.environ.pop("QDASH_HOME", None)
# Nor a developer's Qubex tree, which would win over the CONFIG_PATH a test sets.
os.environ.pop("QUBEX_CONFIG_PATH", None)
os.environ.setdefault("QPU_DATA_PATH", "/tmp/qpu")
os.environ.setdefault("OPENAI_API_KEY", "test-openai-key")
# Tests read the default Agent model files unless they select a profile.
os.environ.pop("QDASH_AGENT_PROFILE", None)

# Qubex fitting helpers call ``fig.show()`` by default. Where a browser is discoverable (a
# desktop host or an inherited ``BROWSER``), Plotly's default renderer serves the figure from
# a one-shot local HTTP server and blocks until a browser fetches it, which can stall a run
# indefinitely. Tests never display figures, so no renderer is active.
import plotly.io as _plotly_io  # noqa: E402

_plotly_io.renderers.default = ""


@pytest.fixture(autouse=True)
def _clear_lookup_caches() -> Generator[None, None, None]:
    """Keep the user and cool-down lookup caches from answering across tests."""
    from qdash.repository.lookups import clear_lookup_caches

    clear_lookup_caches()
    yield
    clear_lookup_caches()


def _patched_create_indexes(self: Any, indexes: list[IndexModel], session: Any = None) -> list[str]:
    """Create IndexModel indexes as MongoDB does, keeping ``partialFilterExpression``.

    mongomock's own ``create_indexes`` drops the partial filter, which turns a unique partial
    index into a unique index over every document.
    """
    names: list[str] = []
    for index in indexes:
        document = index.document
        options = {
            key: document[key]
            for key in ("expireAfterSeconds", "partialFilterExpression", "name")
            if key in document
        }
        names.append(
            self.create_index(
                list(document["key"].items()),
                session=session,
                unique=document.get("unique", False),
                sparse=document.get("sparse", False),
                **options,
            )
        )
    return names


_mongomock_parse = mongomock.aggregate._Parser.parse


def _parse_expression(self: Any, expression: Any) -> Any:
    """Evaluate the string operators of the task result list, which mongomock lacks.

    Like MongoDB, ``$strLenCP`` rejects a null, ``$trim`` rejects anything else that is no
    string, and ``$and`` stops at the first false operand.
    """
    if not isinstance(expression, dict) or len(expression) != 1:
        return _mongomock_parse(self, expression)
    [(operator, operand)] = expression.items()
    if operator == "$and":
        return all(self._parse_to_bool(value) for value in operand)
    if operator == "$type":
        value = self.parse(operand)
        return "string" if isinstance(value, str) else type(value).__name__
    if operator not in {"$strLenCP", "$trim"}:
        return _mongomock_parse(self, expression)
    value = self.parse(operand["input"] if operator == "$trim" else operand)
    if operator == "$trim" and value is None:
        return None
    if not isinstance(value, str):
        raise OperationFailure(f"{operator} requires a string argument, found: {type(value)}")
    return len(value) if operator == "$strLenCP" else value.strip()


@pytest.fixture
def reset_topology_config_caches() -> Generator[None, None, None]:
    """Clear topology, metrics and plugin-config caches around a test that swaps the config dir.

    ``list_topologies``, a ``load_topology`` miss and ``load_metrics_config`` read the plugin
    specs, which cache ``plugins.yaml`` from the current ``ConfigLoader`` directory. Request
    this fixture through ``pytest.mark.usefixtures`` and without ``monkeypatch``, so it is set
    up before and torn down after the ``monkeypatch`` that restores the directory, and drops
    what the temporary directory cached.
    """
    from qdash.common.config.metrics import clear_metrics_config_cache
    from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
    from qdash.common.config.topology import clear_topology_cache

    clear_topology_cache()
    clear_metrics_config_cache()
    clear_plugins_config_cache()
    yield
    clear_topology_cache()
    clear_metrics_config_cache()
    clear_plugins_config_cache()


@pytest.fixture
def init_db() -> Generator[Database[Any], None, None]:
    """Initialize the ODM with an in-memory mongomock database.

    This fixture sets up an in-memory MongoDB using mongomock,
    eliminating the need for a real MongoDB instance.

    Yields
    ------
    Database
        In-memory MongoDB database instance

    """
    import qdash.api.db.session as db_session
    from qdash.api.db.session import close_db, set_test_client

    # Reset global database reference before setting up test database
    db_session._database = None

    # Create in-memory MongoDB client using mongomock
    client: mongomock.MongoClient[dict[str, Any]] = mongomock.MongoClient()
    db_name = "qdash_test"

    with (
        patch.object(mongomock.Collection, "create_indexes", _patched_create_indexes),
        patch.object(mongomock.aggregate._Parser, "parse", _parse_expression),
    ):
        set_test_client(client, db_name=db_name)
        db = client[db_name]
        yield db

    # Clean up: drop all collections after each test
    for collection_name in db.list_collection_names():
        db.drop_collection(collection_name)
    # Closes the client and drops the module's references to it, so no later test on this
    # worker reaches a closed in-memory database through them.
    close_db()


@pytest.fixture
def test_client(init_db):
    """FastAPI test client with in-memory MongoDB.

    This fixture provides a TestClient instance that can be used
    to make requests to the API with an in-memory database.

    Parameters
    ----------
    init_db : Database
        Initialized in-memory database (automatically used via fixture dependency)

    Returns
    -------
    TestClient
        FastAPI test client

    """
    from fastapi.testclient import TestClient

    from qdash.api.main import app

    return TestClient(app)


@pytest.fixture
def isolated_config_caches() -> Generator[None, None, None]:
    """Clear the plugins.yaml and task-knowledge caches around a test that moves the config dir.

    A task-knowledge lookup reads ``plugins.yaml`` to find the enabled knowledge plugins, and
    ``load_plugins_config`` caches what it read. Under a patched config directory that would
    leave the temporary configuration cached for every later test in the worker. The metrics
    configuration, which merges the metrics enabled plugins contribute, is cleared for the
    same reason.
    """
    from qdash.common.config.metrics import clear_metrics_config_cache
    from qdash.common.config.plugins import clear_cache as clear_plugins_config_cache
    from qdash.datamodel.task_knowledge import clear_task_knowledge_cache

    clear_plugins_config_cache()
    clear_metrics_config_cache()
    clear_task_knowledge_cache()
    yield
    clear_plugins_config_cache()
    clear_metrics_config_cache()
    clear_task_knowledge_cache()

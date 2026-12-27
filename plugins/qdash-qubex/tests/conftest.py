"""Test environment of the qdash-qubex plugin, matching QDash's own test settings.

The suite runs on its own (``pytest plugins/qdash-qubex/tests``), so it does not load the
repository's ``tests/conftest.py``. Test modules import each other by file name, as
pytest's ``prepend`` import mode puts each test directory on ``sys.path``.
"""

import os
import sys
from typing import Any
from unittest.mock import MagicMock


def _passthrough_decorator(*args: Any, **kwargs: Any) -> Any:
    """Stand in for ``@flow``/``@task`` with or without arguments."""
    if len(args) == 1 and callable(args[0]) and not kwargs:
        return args[0]
    return lambda function: function


# The QDash modules the tasks import reach Prefect, which QDash's tests replace with a stub
# before anything imports it; the plugin tests do the same so both suites see one runtime.
if "prefect" not in sys.modules:
    prefect_stub = MagicMock()
    prefect_stub.flow = _passthrough_decorator
    prefect_stub.task = _passthrough_decorator
    prefect_stub.get_run_logger = MagicMock(return_value=MagicMock())
    sys.modules["prefect"] = prefect_stub
    for submodule in (
        "client",
        "client.orchestration",
        "client.schemas",
        "client.schemas.actions",
        "client.schemas.filters",
        "client.schemas.objects",
        "client.schemas.schedules",
        "client.schemas.sorting",
        "deployments",
        "events",
        "events.actions",
        "events.schemas",
        "events.schemas.automations",
        "events.schemas.events",
        "exceptions",
        "states",
    ):
        sys.modules[f"prefect.{submodule}"] = MagicMock()

# Importing qdash.workflow connects to MongoDB unless ENV=test.
os.environ["ENV"] = "test"
os.environ.setdefault("PREFECT_API_URL", "http://localhost:4200/api")
os.environ.setdefault("CALIB_DATA_PATH", "/tmp/calib")
# A developer's QDash home would move the Qubex tree to <home>/data/plugins/qubex.
os.environ.pop("QDASH_HOME", None)
# Nor a developer's Qubex tree, which would win over the CONFIG_PATH a test sets.
os.environ.pop("QUBEX_CONFIG_PATH", None)

# Qubex fitting helpers call ``fig.show()``; with a discoverable browser Plotly's default
# renderer blocks until the figure is fetched. Tests never display figures.
import plotly.io as _plotly_io  # noqa: E402

_plotly_io.renderers.default = ""

# Plugin code reaches the database and settings through the services QDash installs before
# it loads plugins; tests that call plugin code directly get the same services.
from qdash.repository.plugin_services import ensure_server_services  # noqa: E402

ensure_server_services()

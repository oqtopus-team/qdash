"""The ``qdash.plugins`` spec of ``qdash-four-file-lab``.

FROZEN FIXTURE for ``qdash-plugin-sdk`` API 1.5.0; never rewrite it to fit a core change.
QDash imports this module in the API and in every worker, so it imports only the plugin SDK.
The backend adapter and the task module are named as strings and imported only when used.
"""

from __future__ import annotations

from qdash.plugin_sdk import BackendSpec, PluginSpec

PLUGIN = PluginSpec(
    id="four-file-lab",
    name="Four-file lab",
    version="0.1.0",
    sdk_api_version="1.5.0",
    description="A simulated lab backend and one calibration task.",
    backends=(
        BackendSpec(
            name="four_file_lab",
            adapter="four_file_lab.backend:FourFileLabBackend",
            task_modules=("four_file_lab.tasks",),
        ),
    ),
)

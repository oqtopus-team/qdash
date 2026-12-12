"""Check what a piece of code imports, in a fresh interpreter."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap


def loaded_modules(code: str) -> set[str]:
    """Run ``code`` in a fresh interpreter and return the full names of the modules it loaded.

    A fresh process keeps the answer independent of what other tests imported.
    """
    script = textwrap.dedent(code) + "\nimport sys\nprint(' '.join(sys.modules))\n"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    completed = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script], capture_output=True, text=True, check=True, env=env
    )
    return set(completed.stdout.split())


def imported_modules(code: str) -> set[str]:
    """Return the top-level modules ``code`` imported, in a fresh interpreter."""
    return {name.split(".")[0] for name in loaded_modules(code)}

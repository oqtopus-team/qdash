"""Import a module in a fresh interpreter and report the forbidden packages it loads.

Used by :func:`qdash.plugin_sdk.testing.assert_plugin_entry_point_isolation`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Final

from qdash.plugin_sdk._testing_resources import fail

if TYPE_CHECKING:
    from collections.abc import Sequence

ISOLATION_TIMEOUT_SECONDS: Final = 120

# Runs in a fresh interpreter, so modules the calling test process already imported cannot
# hide an eager import. It records where each forbidden module was first imported from.
_PROBE: Final = """
import importlib
import json
import sys
import traceback

module_name, forbidden, path = sys.argv[1], tuple(json.loads(sys.argv[2])), json.loads(sys.argv[3])
sys.path[:] = path


def is_forbidden(name):
    return any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden)


first_import = {}


class Recorder:
    def find_spec(self, name, path=None, target=None):
        if is_forbidden(name) and name not in first_import:
            frames = [f for f in traceback.extract_stack()[:-1] if not f.filename.startswith("<")]
            first_import[name] = f"{frames[-1].filename}:{frames[-1].lineno}" if frames else "?"
        return None


preloaded = {name for name in sys.modules if is_forbidden(name)}
sys.meta_path.insert(0, Recorder())
importlib.import_module(module_name)
loaded = sorted(name for name in sys.modules if is_forbidden(name) and name not in preloaded)
print(json.dumps({name: first_import.get(name, "?") for name in loaded}))
"""


def forbidden_imports(module_name: str, forbidden: Sequence[str]) -> dict[str, str]:
    """Import ``module_name`` in a fresh interpreter that sees this process's ``sys.path``.

    Returns:
        Each module under ``forbidden`` the import loaded, mapped to where it was first
        imported.

    Raises:
        AssertionError: The import fails or times out.
    """
    path = [entry or str(Path.cwd()) for entry in sys.path]
    try:
        completed = subprocess.run(  # noqa: S603 - fixed interpreter and probe source
            [
                sys.executable,
                "-I",
                "-c",
                _PROBE,
                module_name,
                json.dumps(list(forbidden)),
                json.dumps(path),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=ISOLATION_TIMEOUT_SECONDS,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
    except subprocess.TimeoutExpired:
        fail(f"Importing {module_name!r} took longer than {ISOLATION_TIMEOUT_SECONDS} s")
    if completed.returncode != 0:
        fail(
            f"Importing {module_name!r} in a fresh interpreter failed:\n{completed.stderr.strip()}"
        )
    report = json.loads(completed.stdout.strip().splitlines()[-1])
    return {str(name): str(where) for name, where in report.items()}

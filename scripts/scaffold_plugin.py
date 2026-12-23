#!/usr/bin/env python3
"""Generate a new QDash backend plugin package that targets plugin SDK 1.3.0.

The generated package passes the SDK conformance kit, Ruff, and ty as generated, and runs
offline against an in-memory mock controller::

    task scaffold-plugin -- --name my-lab --output ../qdash-my-lab
    python scripts/scaffold_plugin.py --name my-lab --output ../qdash-my-lab

``--name`` is the plugin's slug, such as ``my-lab`` or ``qdash-my-lab``. It names the
distribution (``qdash-my-lab``), the import package (``qdash_my_lab``), the plugin id
(``my-lab``), the backend (``my_lab``, unless ``--backend-name`` overrides it), and the class
prefix (``MyLab``). The output is deterministic: the same arguments always write the same
bytes. The script uses only the Python standard library.
"""

from __future__ import annotations

import argparse
import keyword
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Sequence

SDK_API_VERSION: Final = "1.3.0"
_SLUG: Final = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_BACKEND_NAME: Final = re.compile(r"[a-z][a-z0-9_]*")
_VENDOR: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .&()+-]*")
_DIST_PREFIX: Final = "qdash-"
# The generated code is laid out so that Ruff's formatting does not depend on the names up to
# these lengths; tests/infra/test_scaffold_plugin.py checks both ends.
MAX_SLUG_LENGTH: Final = 32
MAX_BACKEND_NAME_LENGTH: Final = 32
MAX_VENDOR_LENGTH: Final = 40


class ScaffoldError(ValueError):
    """The arguments do not describe a plugin the scaffold can generate."""


@dataclass(frozen=True)
class PluginNames:
    """Every name the generated plugin uses, derived from its slug.

    Attributes:
        slug: The plugin's slug, such as ``my-lab``.
        distribution: The distribution name, ``qdash-<slug>``.
        package: The import package, ``qdash_<slug with underscores>``.
        plugin_id: The ``qdash.plugins`` entry point name and ``PluginSpec.id``.
        backend_name: The backend's ``name``, which tasks and results are matched by.
        class_prefix: The PascalCase prefix of the generated classes, such as ``MyLab``.
        vendor: The human-readable label of the backend.
    """

    slug: str
    distribution: str
    package: str
    plugin_id: str
    backend_name: str
    class_prefix: str
    vendor: str


def plugin_names(
    name: str, *, vendor: str | None = None, backend_name: str | None = None
) -> PluginNames:
    """Validate ``name`` and derive every name of the plugin from it.

    Raises:
        ScaffoldError: If ``name``, ``vendor``, or ``backend_name`` is not usable.
    """
    if not _SLUG.fullmatch(name):
        raise ScaffoldError(
            f"Invalid plugin name {name!r}: use lowercase letters, digits, and single hyphens, "
            "starting with a letter, such as 'my-lab' or 'qdash-my-lab'"
        )
    slug = name.removeprefix(_DIST_PREFIX) if name.startswith(_DIST_PREFIX) else name
    if not _SLUG.fullmatch(slug):
        raise ScaffoldError(
            f"Invalid plugin name {name!r}: the part after 'qdash-' must start with a letter"
        )
    if len(slug) > MAX_SLUG_LENGTH:
        raise ScaffoldError(
            f"Invalid plugin name {name!r}: the slug is {len(slug)} characters long, "
            f"more than {MAX_SLUG_LENGTH}"
        )
    underscored = slug.replace("-", "_")
    if keyword.iskeyword(underscored) or keyword.issoftkeyword(underscored):
        raise ScaffoldError(f"Invalid plugin name {name!r}: {underscored!r} is a Python keyword")
    backend = underscored if backend_name is None else backend_name
    if (
        not _BACKEND_NAME.fullmatch(backend)
        or keyword.iskeyword(backend)
        or len(backend) > MAX_BACKEND_NAME_LENGTH
    ):
        raise ScaffoldError(
            f"Invalid backend name {backend!r}: use lowercase letters, digits, and underscores, "
            f"starting with a letter, at most {MAX_BACKEND_NAME_LENGTH} characters"
        )
    label = " ".join(part.capitalize() for part in slug.split("-")) if vendor is None else vendor
    if not _VENDOR.fullmatch(label) or len(label) > MAX_VENDOR_LENGTH:
        raise ScaffoldError(
            f"Invalid vendor {label!r}: use letters, digits, spaces, and . & ( ) + -, "
            f"starting with a letter or digit, at most {MAX_VENDOR_LENGTH} characters"
        )
    return PluginNames(
        slug=slug,
        distribution=f"{_DIST_PREFIX}{slug}",
        package=f"qdash_{underscored}",
        plugin_id=slug,
        backend_name=backend,
        class_prefix="".join(part.capitalize() for part in slug.split("-")),
        vendor=label,
    )


def render_files(names: PluginNames) -> dict[str, str]:
    """Return the generated files, keyed by their POSIX path relative to the output."""
    replacements = {
        "{{dist}}": names.distribution,
        "{{pkg}}": names.package,
        "{{plugin_id}}": names.plugin_id,
        "{{backend}}": names.backend_name,
        "{{cls}}": names.class_prefix,
        "{{vendor}}": names.vendor,
        "{{sdk_api_version}}": SDK_API_VERSION,
    }
    files: dict[str, str] = {}
    for template_path, template in _TEMPLATES.items():
        path = template_path.replace("{{pkg}}", names.package)
        content = template.lstrip("\n")
        for token, value in replacements.items():
            content = content.replace(token, value)
        files[path] = content
    return dict(sorted(files.items()))


def scaffold_plugin(
    name: str,
    output: Path,
    *,
    vendor: str | None = None,
    backend_name: str | None = None,
    force: bool = False,
) -> list[Path]:
    """Write a new plugin package to ``output`` and return the files written.

    An existing, non-empty ``output`` is refused unless ``force`` is set; then the generated
    files are overwritten and any other file there is left as it is.

    Raises:
        ScaffoldError: If the names are invalid, ``output`` is not a directory, or it is not
            empty and ``force`` is not set.
    """
    names = plugin_names(name, vendor=vendor, backend_name=backend_name)
    if output.exists() and not output.is_dir():
        raise ScaffoldError(f"Output {output} exists and is not a directory")
    if output.is_dir() and any(output.iterdir()) and not force:
        raise ScaffoldError(
            f"Output directory {output} is not empty; pass --force to overwrite the generated files"
        )
    written: list[Path] = []
    for relative, content in render_files(names).items():
        path = output / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        written.append(path)
    return written


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=f"Generate a QDash backend plugin package for plugin SDK {SDK_API_VERSION}."
    )
    parser.add_argument("--name", required=True, help="Plugin slug, such as my-lab or qdash-my-lab")
    parser.add_argument("--output", required=True, type=Path, help="Directory to write to")
    parser.add_argument("--vendor", help="Human-readable backend label (default: from the name)")
    parser.add_argument("--backend-name", help="Backend name (default: the slug with underscores)")
    parser.add_argument(
        "--force", action="store_true", help="Overwrite the generated files in a non-empty output"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the scaffold command line; return its exit status."""
    args = _parser().parse_args(argv)
    try:
        written = scaffold_plugin(
            args.name,
            args.output,
            vendor=args.vendor,
            backend_name=args.backend_name,
            force=args.force,
        )
    except ScaffoldError as err:
        sys.stderr.write(f"error: {err}\n")
        return 2
    names = plugin_names(args.name, vendor=args.vendor, backend_name=args.backend_name)
    sys.stdout.write(
        f"Generated {names.distribution} ({len(written)} files) in {args.output}\n"
        f"Next: cd {args.output} && pytest\n"
    )
    return 0


_PYPROJECT: Final = """
[project]
name = "{{dist}}"
version = "0.1.0"
description = "QDash backend plugin for {{vendor}} control software"
readme = "README.md"
license = "Apache-2.0"
requires-python = ">=3.11,<3.14"
# The plugin imports only qdash.plugin_sdk from QDash, and PLUGIN declares the SDK contract it
# needs (sdk_api_version {{sdk_api_version}}). The QDash worker that loads the plugin ships the
# same package, so the plugin's tasks register with the worker's task registry; keep the
# requirement loose enough to accept the SDK the QDash images install.
dependencies = [
    "qdash-plugin-sdk",
    "typing-extensions>=4.6.0",
]

[project.optional-dependencies]
test = ["pytest>=8"]

# The entry point name is the plugin id; QDash loads the PluginSpec it names.
[project.entry-points."qdash.plugins"]
{{plugin_id}} = "{{pkg}}.plugin:PLUGIN"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/{{pkg}}"]

[tool.ruff]
line-length = 100
target-version = "py311"
src = ["src", "tests"]

[tool.ruff.lint]
select = [
    "A", "ANN", "B", "C4", "E", "ERA", "F", "G", "I", "N", "PERF", "PIE", "PT", "PTH",
    "RET", "RUF", "S", "SIM", "T20", "TC", "TRY", "UP", "W",
]
ignore = ["E501", "TRY003"]

[tool.ruff.lint.per-file-ignores]
"tests/**" = ["ANN", "S101"]

[tool.ruff.lint.isort]
known-first-party = ["{{pkg}}"]

[tool.pytest.ini_options]
pythonpath = ["src"]
testpaths = ["tests"]

# `ty check src tests` resolves the package from src/, as an editable install would.
[tool.ty.environment]
python-version = "3.11"
extra-paths = ["src"]

[tool.ty.rules]
all = "error"
"""

_README: Final = """
# {{dist}}

A QDash backend plugin for {{vendor}}, generated against `qdash-plugin-sdk` contract
{{sdk_api_version}}. It runs offline against an in-memory mock controller until you wire in
your own control software.

## Layout

| Path | Purpose |
| --- | --- |
| `src/{{pkg}}/plugin.py` | The `qdash.plugins` entry point: `PLUGIN`, `MANIFEST`, and `REQUIRED_SDK_API_VERSION`. It imports only the plugin SDK and the standard library. |
| `src/{{pkg}}/backend/config.py` | `{{cls}}Config`, the typed configuration read from the session config and its `backend_options`. |
| `src/{{pkg}}/backend/session.py` | `{{cls}}Session`, the mock controller, and `{{cls}}Lease`, which claims the controller for each measurement through `ResourceLease`. |
| `src/{{pkg}}/backend/adapter.py` | `{{cls}}Backend`, the `BaseBackend` QDash drives, and its calibration note capability. |
| `src/{{pkg}}/tasks/base.py` | `{{cls}}Task`, the base class of the backend's tasks. |
| `src/{{pkg}}/tasks/registry.py` | `ALL_TASKS`, every task grouped by category; `tasks/__init__.py` publishes it as `TASK_CATALOG`. |
| `src/{{pkg}}/tasks/one_qubit_coarse/check_t1.py` | `CheckT1`, a complete measurement task. |
| `tests/test_plugin_conformance.py` | The SDK conformance kit and the plugin's own tests. |

Replace `MockController` in `backend/session.py` with the client of your control software,
and set the `controller` backend option to its address; a `mock://` address keeps the mock.

## Backend options

Set them under the backend's `options` in QDash's `config/app/plugins.yaml`:

| Option | Default | Meaning |
| --- | --- | --- |
| `controller` | `mock://{{plugin_id}}` | Address of the controller. |
| `lock_dir` | none | Shared directory for cross-process lock files. Without it, the lease locks only within one worker process. |
| `lock_timeout_s` | `60` | Seconds a measurement waits for the controller before it fails. |

## Test

Install the plugin next to the QDash plugin SDK and run its tests:

```bash
pip install -e '.[test]'
pytest
```

## Install next to QDash

Install the package into the QDash API and worker environments, then check that QDash
finds the plugin and can import its modules:

```bash
pip install -e /path/to/{{dist}}
python -m qdash.common.plugins doctor --check-modules
```
"""

_INIT: Final = '''
"""QDash backend plugin for {{vendor}}.

``{{pkg}}.plugin:PLUGIN`` is the ``qdash.plugins`` spec. It names
``{{pkg}}.backend.adapter:{{cls}}Backend`` as the backend adapter and ``{{pkg}}.tasks`` as
the task module.
"""

__version__ = "0.1.0"
'''

_PLUGIN: Final = '''
"""The ``qdash.plugins`` spec of ``{{dist}}``.

QDash imports this module in the API and in every worker, so it imports only the plugin SDK
and the standard library. The worker imports the adapter and the task module the spec names
only when it builds the backend and loads its tasks, and the API imports the task module only
when it lists the tasks of the declared catalog.
"""

from __future__ import annotations

from typing import Final

from qdash.plugin_sdk import BackendManifest, BackendSpec, PluginSpec

__all__ = ["BACKEND_NAME", "MANIFEST", "PLUGIN", "REQUIRED_SDK_API_VERSION"]

REQUIRED_SDK_API_VERSION: Final[str] = "{{sdk_api_version}}"
"""The ``qdash-plugin-sdk`` contract this plugin was built against, as a literal.

Raise it only when the plugin adopts a newer contract. Its backends and manifests inherit it.
"""

BACKEND_NAME: Final = "{{backend}}"
"""The backend's name; QDash matches tasks and results to the backend by it."""

MANIFEST: Final = BackendManifest(
    name=BACKEND_NAME,
    label="{{vendor}}",
)
"""What the QDash API may assume about the backend; no capability, so chips are database-only."""

PLUGIN: Final = PluginSpec(
    id="{{plugin_id}}",
    name="{{vendor}} backend",
    version="0.1.0",
    sdk_api_version=REQUIRED_SDK_API_VERSION,
    description="QDash backend and calibration tasks for {{vendor}} control software.",
    backends=(
        BackendSpec(
            name=BACKEND_NAME,
            adapter="{{pkg}}.backend.adapter:{{cls}}Backend",
            manifest=MANIFEST,
            task_modules=("{{pkg}}.tasks",),
            task_catalog="{{pkg}}.tasks:TASK_CATALOG",
        ),
    ),
)
'''

_BACKEND_INIT: Final = '''
"""The ``{{backend}}`` backend: its configuration, controller session, and adapter.

QDash imports these modules only when it builds the backend, never from the plugin spec.
"""
'''

_CONFIG: Final = '''
"""Typed configuration of the ``{{backend}}`` backend, read from its session config."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Self

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk import BackendSessionConfig

MOCK_SCHEME: Final = "mock://"
DEFAULT_CONTROLLER: Final = f"{MOCK_SCHEME}{{plugin_id}}"
DEFAULT_LOCK_TIMEOUT_S: Final = 60.0


@dataclass(frozen=True)
class {{cls}}Config:
    """What one backend instance needs, read from ``chip_id`` and its ``backend_options``.

    Attributes:
        chip_id: The chip the execution calibrates.
        controller: Address of the controller; a ``mock://`` address runs the in-memory mock.
        lock_dir: Shared directory for cross-process lock files, or ``None`` to lock only
            within this process.
        lock_timeout_s: Seconds a measurement waits for the controller before it fails.
    """

    chip_id: str
    controller: str = DEFAULT_CONTROLLER
    lock_dir: Path | None = None
    lock_timeout_s: float = DEFAULT_LOCK_TIMEOUT_S

    def __post_init__(self) -> None:
        """Check every field.

        Raises:
            ValueError: If ``chip_id`` or ``controller`` is empty, or the lock timeout is
                not a finite non-negative number.
        """
        if not self.chip_id:
            raise ValueError("The backend needs a chip_id")
        if not self.controller:
            raise ValueError("The backend needs a controller address")
        timeout = self.lock_timeout_s
        if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout < 0:
            raise ValueError(f"lock_timeout_s must be a finite non-negative number: {timeout!r}")

    @property
    def is_mock(self) -> bool:
        """Whether the backend drives the in-memory mock controller."""
        return self.controller.startswith(MOCK_SCHEME)

    @classmethod
    def from_session(cls, config: BackendSessionConfig) -> Self:
        """Read the configuration from a session config.

        Options this backend does not know, such as the ``muxes`` QDash adds, are ignored.

        Raises:
            TypeError: If an option has the wrong type.
            ValueError: If an option has an invalid value.
        """
        options: Mapping[str, Any] = config.get("backend_options") or {}
        controller = options.get("controller", DEFAULT_CONTROLLER)
        if not isinstance(controller, str):
            raise TypeError(f"controller must be a string: {controller!r}")
        lock_dir = options.get("lock_dir")
        if lock_dir is not None and not isinstance(lock_dir, str | Path):
            raise TypeError(f"lock_dir must be a path: {lock_dir!r}")
        timeout = options.get("lock_timeout_s", DEFAULT_LOCK_TIMEOUT_S)
        if isinstance(timeout, bool) or not isinstance(timeout, int | float):
            raise TypeError(f"lock_timeout_s must be a number: {timeout!r}")
        return cls(
            chip_id=config["chip_id"],
            controller=controller,
            lock_dir=None if lock_dir is None else Path(lock_dir),
            lock_timeout_s=float(timeout),
        )
'''

_SESSION: Final = '''
"""The controller session of the ``{{backend}}`` backend and the lease that guards it.

Instruments behind one controller are shared, and only one measurement may drive them at a
time. :class:`{{cls}}Lease` claims the controller through the SDK's
:class:`~qdash.plugin_sdk.ResourceLease` for the length of one measurement, so backends built
concurrently, as ``parallel_by_mux`` builds them, connect freely and wait only for each
other's measurements. With a ``lock_dir`` on a shared filesystem, workers on other hosts wait
too.

:class:`MockController` stands in for the vendor's client; replace it with yours.
"""

from __future__ import annotations

import math
import threading
from typing import TYPE_CHECKING, Final, Self

from qdash.plugin_sdk import ResourceBusyError, ResourceLease

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path
    from types import TracebackType

    from {{pkg}}.backend.config import (
        {{cls}}Config,
    )

LOCK_NAMESPACE: Final = "{{dist}}"
"""Prefix of the controller's lock files and scope of its in-process locks."""


class {{cls}}BusyError(ResourceBusyError):
    """The controller stayed claimed by another measurement for longer than the timeout."""


class {{cls}}Lease:
    """An exclusive claim on one controller, held for one measurement.

    Args:
        controller: The controller address, used as the lease key.
        timeout_s: How long :meth:`acquire` waits for the controller.
        lock_dir: Shared directory for the lock file, or ``None`` to lock only in-process.
    """

    def __init__(self, controller: str, *, timeout_s: float, lock_dir: Path | None) -> None:
        """Prepare a claim on ``controller``; nothing is locked until :meth:`acquire`."""
        self.controller = controller
        self._lease = ResourceLease(
            controller, timeout_s=timeout_s, lock_dir=lock_dir, namespace=LOCK_NAMESPACE
        )

    @property
    def lock_file(self) -> Path | None:
        """The controller's lock file, or ``None`` without a ``lock_dir``."""
        if self._lease.lock_dir is None:
            return None
        return self._lease.lock_file_path(self.controller)

    @property
    def held(self) -> bool:
        """Whether this lease holds the controller."""
        return self._lease.held

    def acquire(self) -> None:
        """Claim the controller.

        Raises:
            {{cls}}BusyError: If the controller stays claimed for the whole timeout.
        """
        try:
            self._lease.acquire()
        except ResourceBusyError as err:
            raise {{cls}}BusyError(
                err.key, err.waited_s, holder=err.holder, what=f"controller {self.controller}"
            ) from err

    def release(self) -> None:
        """Release the controller; releasing a lease that is not held does nothing."""
        self._lease.release()

    def __enter__(self) -> Self:
        """Acquire the lease."""
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Release the lease."""
        self.release()


class MockController:
    """Synthetic qubits with fixed parameters, so every measurement is deterministic."""

    def t1_us(self, qid: str) -> float:
        """The energy relaxation time of qubit ``qid`` in μs."""
        return 40.0 + 5.0 * (int(qid) if qid.isdigit() else 0)

    def measure_t1(self, qid: str, delays_us: Sequence[float], *, shots: int) -> list[float]:
        """Excited population after each delay, with a small deterministic ripple."""
        t1 = self.t1_us(qid)
        ripple = 0.02 / math.sqrt(shots)
        return [
            0.05 + 0.9 * math.exp(-delay / t1) + ripple * math.sin(3.0 * index)
            for index, delay in enumerate(delays_us)
        ]


class {{cls}}Session:
    """One open connection to the controller, used by one backend instance."""

    def __init__(self, config: {{cls}}Config) -> None:
        """Prepare a session for ``config``; nothing connects until :meth:`open`."""
        self.config = config
        self._controller: MockController | None = None
        self._state = threading.Lock()

    @property
    def is_open(self) -> bool:
        """Whether the session is connected to its controller."""
        return self._controller is not None

    def open(self) -> None:
        """Connect to the controller; opening an open session does nothing.

        Raises:
            NotImplementedError: If the controller is not a ``mock://`` address and no
                vendor client is wired in yet.
        """
        with self._state:
            if self._controller is not None:
                return
            if not self.config.is_mock:
                raise NotImplementedError(
                    f"Connect to {self.config.controller} with your controller client here"
                )
            self._controller = MockController()

    def close(self) -> None:
        """Disconnect from the controller; closing a closed session does nothing."""
        with self._state:
            self._controller = None

    def lease(self) -> {{cls}}Lease:
        """A new, unacquired lease on this session's controller."""
        return {{cls}}Lease(
            self.config.controller,
            timeout_s=self.config.lock_timeout_s,
            lock_dir=self.config.lock_dir,
        )

    def measure_t1(self, qid: str, delays_us: Sequence[float], *, shots: int) -> list[float]:
        """Measure qubit ``qid``'s relaxation while holding the controller lease.

        Raises:
            RuntimeError: If the session is not open.
            {{cls}}BusyError: If another measurement holds the controller too long.
        """
        controller = self._controller
        if controller is None:
            raise RuntimeError("The session is not open; connect the backend first")
        with self.lease():
            return controller.measure_t1(qid, delays_us, shots=shots)
'''

_ADAPTER: Final = '''
"""The ``{{backend}}`` backend QDash builds from the session config of each execution."""

from __future__ import annotations

import copy
import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from qdash.plugin_sdk import BaseBackend, CalibrationNoteCapability
from typing_extensions import override

from {{pkg}} import __version__
from {{pkg}}.backend.config import (
    {{cls}}Config,
)
from {{pkg}}.backend.session import (
    {{cls}}Session,
)
from {{pkg}}.plugin import BACKEND_NAME

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qdash.plugin_sdk import BackendCapability, BackendSessionConfig


class {{cls}}Backend(BaseBackend):
    """Backend QDash builds for each calibration execution.

    Every instance owns its session and note, so backends built and connected concurrently
    on worker threads share no mutable state.
    """

    name = BACKEND_NAME

    def __init__(self, config: BackendSessionConfig) -> None:
        """Read the configuration; nothing connects until :meth:`connect`."""
        self._config = {{cls}}Config.from_session(config)
        self._session: {{cls}}Session | None = None
        self._note: dict[str, dict[str, Any]] = {}
        self._state = threading.Lock()

    @property
    def config(self) -> {{cls}}Config:
        """The backend's configuration."""
        return self._config

    @override
    def connect(self) -> None:
        self._open_session()

    @override
    def disconnect(self) -> None:
        with self._state:
            session, self._session = self._session, None
        if session is not None:
            session.close()

    @property
    @override
    def is_connected(self) -> bool:
        return self._session is not None

    @override
    def version(self) -> str:
        return f"{BACKEND_NAME} {__version__}"

    @override
    def get_instance(self) -> {{cls}}Session:
        return self._open_session()

    def _open_session(self) -> {{cls}}Session:
        with self._state:
            if self._session is None:
                session = {{cls}}Session(self._config)
                session.open()
                self._session = session
            return self._session

    @override
    def get_capabilities(self) -> tuple[BackendCapability, ...]:
        notes = {{cls}}CalibrationNotes(backend=self)
        return (*self.capabilities, notes)

    def record_note(self, qid: str, entries: Mapping[str, Any]) -> None:
        """Add ``entries`` to qubit ``qid``'s part of the calibration note."""
        with self._state:
            self._note.setdefault(qid, {}).update(entries)

    def get_note(self) -> dict[str, dict[str, Any]]:
        """A copy of the calibration note, keyed by qid."""
        with self._state:
            return copy.deepcopy(self._note)

    def save_note(self, path: Path) -> Path:
        """Write the calibration note to ``path`` as JSON and return ``path``."""
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self.get_note(), indent=2, sort_keys=True)
        path.write_text(f"{text}\\n", encoding="utf-8")
        return path


def note_path(calib_dir: str, task_manager_id: str) -> Path:
    """Where an execution's calibration note is written."""
    return Path(calib_dir) / "calib_note" / f"{task_manager_id}.json"


@dataclass(frozen=True)
class {{cls}}CalibrationNotes(CalibrationNoteCapability):
    """Writes the backend's calibration note where QDash expects it."""

    backend: {{cls}}Backend

    @override
    def save_note(
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str | None = None,
    ) -> None:
        self.backend.save_note(note_path(calib_dir, task_manager_id))

    @override
    def update_note(
        self,
        username: str,
        chip_id: str,
        calib_dir: str,
        execution_id: str,
        task_manager_id: str,
        project_id: str | None = None,
        qid: str | None = None,
    ) -> None:
        self.backend.save_note(note_path(calib_dir, task_manager_id))
'''

_TASKS_INIT: Final = '''
"""Calibration tasks of the ``{{backend}}`` backend.

This package is the backend's task module in the plugin spec. Importing it imports
:mod:`~{{pkg}}.tasks.registry`, which registers every task. The plugin names
:data:`TASK_CATALOG` as the backend's declared ``task_catalog``, so the
QDash API lists the live task classes instead of parsing source files. The API imports this
module only when it lists the backend's tasks.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from {{pkg}}.tasks.one_qubit_coarse import CheckT1
from {{pkg}}.tasks.registry import (
    ALL_TASKS,
    ONE_QUBIT_COARSE_TASKS,
)

if TYPE_CHECKING:
    from qdash.plugin_sdk import BaseTask

__all__ = ["ALL_TASKS", "ONE_QUBIT_COARSE_TASKS", "TASK_CATALOG", "CheckT1"]

TASK_CATALOG: tuple[type[BaseTask], ...] = ALL_TASKS
"""Every task the backend offers, in the order the QDash API lists them."""
'''

_TASKS_BASE: Final = '''
"""The base class of the ``{{backend}}`` backend's tasks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qdash.plugin_sdk import BaseBackend, BaseTask
from typing_extensions import override

from {{pkg}}.backend.adapter import (
    {{cls}}Backend,
)
from {{pkg}}.plugin import BACKEND_NAME

if TYPE_CHECKING:
    from {{pkg}}.backend.config import (
        {{cls}}Config,
    )
    from {{pkg}}.backend.session import (
        {{cls}}Session,
    )


class {{cls}}Task(BaseTask):
    """Base class of the ``{{backend}}`` tasks; registers no task itself.

    Tasks keep the SDK's default ``preprocess``, which resolves each ``input_spec``
    declaration from the qubit's stored calibration. A subclass checks its resolved inputs
    and run parameters in :meth:`validate_run`, which runs before anything is measured.
    """

    backend: str = BACKEND_NAME
    name: str = ""

    @staticmethod
    def lab_backend(backend: BaseBackend) -> {{cls}}Backend:
        """Return ``backend`` as the backend these tasks need.

        Raises:
            TypeError: If the task runs on another backend.
        """
        if not isinstance(backend, {{cls}}Backend):
            msg = f"{BACKEND_NAME} tasks need their own backend, got {type(backend).__name__}"
            raise TypeError(msg)
        return backend

    def session(self, backend: BaseBackend) -> {{cls}}Session:
        """The connected controller session of ``backend``."""
        return self.lab_backend(backend).get_instance()

    @override
    def prepare_run(self, backend: BaseBackend, qid: str) -> None:
        """Check the run against the backend configuration before it is measured.

        It reads only the configuration: it never connects the backend or claims the
        controller, so an invalid run fails before it waits for hardware.
        """
        self.validate_run(self.lab_backend(backend).config, qid)

    def validate_run(self, config: {{cls}}Config, qid: str) -> None:
        """Raise ``ValueError`` if the resolved inputs and run parameters cannot run.

        The default accepts every run.
        """
'''

_ONE_QUBIT_INIT: Final = '''
"""Single-qubit coarse calibration tasks."""

from {{pkg}}.tasks.one_qubit_coarse.check_t1 import CheckT1

__all__ = ["CheckT1"]
'''

_TASKS_REGISTRY: Final = '''
"""Every task of the ``{{backend}}`` backend, grouped by category.

Importing this module imports each category package, and defining a task class registers it
under its backend in ``BaseTask.registry``. A new category adds its package import and its
tuple here and joins ``ALL_TASKS``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from {{pkg}}.tasks.one_qubit_coarse import CheckT1

if TYPE_CHECKING:
    from {{pkg}}.tasks.base import (
        {{cls}}Task,
    )

# In the order a new qubit is brought up: each task may read what the ones before it stored.
ONE_QUBIT_COARSE_TASKS: Final[tuple[type[{{cls}}Task], ...]] = (CheckT1,)

ALL_TASKS: Final[tuple[type[{{cls}}Task], ...]] = ONE_QUBIT_COARSE_TASKS

__all__ = ["ALL_TASKS", "ONE_QUBIT_COARSE_TASKS"]
'''

_CHECK_T1: Final = '''
"""``CheckT1``: the energy relaxation time from an exponential decay.

The task shows the SDK {{sdk_api_version}} idioms: declarative ``input_spec``, ``run_spec``,
and ``output_spec`` with units; the typed accessors ``run_sweep``, ``run_int``, and
``input_float``; raw data saved from ``extract_raw_data`` before the fit; and ``accept`` or
``reject`` with figures and quality metrics. The fit uses only the standard library.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Final

from qdash.plugin_sdk import (
    FigureArtifact,
    InputParameterSpec,
    OutputParameterSpec,
    RawDataFile,
    RunParameterSpec,
    RunResult,
    TaskDocumentation,
    Unit,
)
from typing_extensions import override

from {{pkg}}.tasks.base import (
    {{cls}}Task,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from qdash.plugin_sdk import BaseBackend, PostProcessResult

    from {{pkg}}.backend.config import (
        {{cls}}Config,
    )

_FIT_GRID_POINTS: Final = 400
MIN_DELAY_POINTS: Final = 3


@dataclass(frozen=True)
class DecayFit:
    """A fit of ``amplitude * exp(-t / t1) + offset`` to a decay.

    Attributes:
        t1_us: The fitted relaxation time in μs, or ``None`` when the fit hit the edge of
            the searched range.
        amplitude: The fitted amplitude.
        offset: The fitted offset.
        r2: The coefficient of determination, 0 for a flat signal.
    """

    t1_us: float | None
    amplitude: float
    offset: float
    r2: float

    def model(self, delays_us: Sequence[float]) -> list[float]:
        """The fitted curve at ``delays_us``."""
        if self.t1_us is None:
            return [self.offset for _ in delays_us]
        t1 = self.t1_us
        return [self.amplitude * math.exp(-delay / t1) + self.offset for delay in delays_us]


def _linear_fit(x: Sequence[float], y: Sequence[float]) -> tuple[float, float, float]:
    """Least squares ``y = slope * x + intercept``; return slope, intercept, and the SSE."""
    n = len(x)
    mean_x = sum(x) / n
    mean_y = sum(y) / n
    sxx = sum((xi - mean_x) ** 2 for xi in x)
    slope = (
        0.0
        if sxx == 0
        else sum((xi - mean_x) * (yi - mean_y) for xi, yi in zip(x, y, strict=True)) / sxx
    )
    intercept = mean_y - slope * mean_x
    sse = sum((yi - slope * xi - intercept) ** 2 for xi, yi in zip(x, y, strict=True))
    return slope, intercept, sse


def fit_decay(delays_us: Sequence[float], signal: Sequence[float]) -> DecayFit:
    """Fit an exponential decay by a log-spaced search over T1, linear in the rest."""
    mean = sum(signal) / len(signal)
    total = sum((value - mean) ** 2 for value in signal)
    span = max(delays_us) - min(delays_us)
    if span <= 0 or total == 0:
        return DecayFit(t1_us=None, amplitude=0.0, offset=mean, r2=0.0)
    lowest = span / 100.0
    log_range = math.log(1000.0)
    best: tuple[int, float, float, float, float] | None = None
    for step in range(_FIT_GRID_POINTS):
        t1 = lowest * math.exp(log_range * step / (_FIT_GRID_POINTS - 1))
        basis = [math.exp(-delay / t1) for delay in delays_us]
        amplitude, offset, sse = _linear_fit(basis, signal)
        if amplitude > 0 and (best is None or sse < best[4]):
            best = (step, t1, amplitude, offset, sse)
    if best is None:
        return DecayFit(t1_us=None, amplitude=0.0, offset=mean, r2=0.0)
    step, t1, amplitude, offset, sse = best
    # A best fit at the edge of the searched range has no minimum: T1 is out of reach.
    at_edge = step in {0, _FIT_GRID_POINTS - 1}
    return DecayFit(
        t1_us=None if at_edge else t1,
        amplitude=amplitude,
        offset=offset,
        r2=max(0.0, 1.0 - sse / total),
    )


def decay_figure(
    qid: str, delays_us: Sequence[float], signal: Sequence[float], fit: DecayFit
) -> FigureArtifact:
    """The measured decay and its fit, as Plotly JSON QDash saves without Plotly installed."""
    return FigureArtifact(
        plotly_json={
            "data": [
                {
                    "type": "scatter",
                    "mode": "markers",
                    "name": "data",
                    "x": list(delays_us),
                    "y": list(signal),
                },
                {
                    "type": "scatter",
                    "mode": "lines",
                    "name": "fit",
                    "x": list(delays_us),
                    "y": fit.model(delays_us),
                },
            ],
            "layout": {
                "title": {"text": f"Q{qid} T1"},
                "xaxis": {"title": {"text": "Delay (μs)"}},
                "yaxis": {"title": {"text": "Excited population"}},
            },
        }
    )


class CheckT1({{cls}}Task):
    """Measure the energy relaxation time T1."""

    name: str = "CheckT1"
    task_type: str = "qubit"
    documentation: ClassVar[TaskDocumentation | None] = TaskDocumentation(
        description="Sweeps the delay after a pi pulse and fits the exponential decay.",
        when_to_use="Run it after the qubit frequency and pi pulse are calibrated.",
    )
    input_spec: ClassVar[Mapping[str, InputParameterSpec]] = {
        "qubit_frequency": InputParameterSpec.database_or_default(
            default=5.0, unit=Unit.GHz, description="Qubit frequency"
        ),
    }
    run_spec: ClassVar[Mapping[str, RunParameterSpec]] = {
        "delays": RunParameterSpec(
            unit=Unit.us,
            value_type="np.linspace",
            default=(0.0, 200.0, 41),
            description="Delays after the pi pulse",
        ),
        "shots": RunParameterSpec(value_type="int", default=1024, description="Shots per delay"),
    }
    output_spec: ClassVar[Mapping[str, OutputParameterSpec]] = {
        "t1": OutputParameterSpec(unit=Unit.us, description="Energy relaxation time"),
    }

    @override
    def validate_run(self, config: {{cls}}Config, qid: str) -> None:
        delays = self.run_sweep("delays")
        if len(delays) < MIN_DELAY_POINTS:
            raise ValueError(
                f"{self.name} needs at least {MIN_DELAY_POINTS} delays, got {len(delays)}"
            )
        if min(delays) < 0 or any(b <= a for a, b in itertools.pairwise(delays)):
            raise ValueError(f"{self.name} delays must be non-negative and increasing")
        if self.run_int("shots") <= 0:
            raise ValueError(f"{self.name} needs a positive number of shots")
        frequency = self.input_float("qubit_frequency", unit=Unit.GHz)
        if frequency is None or frequency <= 0:
            raise ValueError(f"{self.name} needs a positive qubit_frequency, got {frequency!r}")

    @override
    def run(self, backend: BaseBackend, qid: str) -> RunResult:
        delays = self.run_sweep("delays")
        shots = self.run_int("shots")
        signal = self.session(backend).measure_t1(qid, delays, shots=shots)
        return RunResult(
            raw_result={"qid": qid, "delays_us": list(delays), "signal": signal, "shots": shots}
        )

    @override
    def extract_raw_data(self, run_result: RunResult) -> list[Any]:
        """Save the measured decay before the fit, so a rejected fit keeps its data."""
        return [RawDataFile.from_json(run_result.raw_result)]

    @override
    def postprocess(
        self, backend: BaseBackend, execution_id: str, run_result: RunResult, qid: str
    ) -> PostProcessResult:
        delays = run_result.raw_result["delays_us"]
        signal = run_result.raw_result["signal"]
        fit = fit_decay(delays, signal)
        figure = decay_figure(qid, delays, signal, fit)
        metrics = {"r2": fit.r2}
        if fit.t1_us is None or self.r2_is_lower_than_threshold(fit.r2):
            return self.reject(
                f"T1 fit is poor (R² = {fit.r2:.3f}); widen the delay sweep or add shots",
                figures=[figure],
                quality_metrics=metrics,
            )
        t1 = round(fit.t1_us, 3)
        self.lab_backend(backend).record_note(qid, {"t1": t1})
        return self.accept(outputs={"t1": t1}, figures=[figure], quality_metrics=metrics)
'''

_TEST_CONFORMANCE: Final = '''
"""The plugin passes the qdash-plugin-sdk conformance kit, and its tasks behave as documented."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

import pytest
from qdash.plugin_sdk import ResourceBusyError, RunResult
from qdash.plugin_sdk.testing import isolated_task_registry, run_plugin_conformance

from {{pkg}}.backend.adapter import (
    {{cls}}Backend as Backend,
)
from {{pkg}}.backend.session import (
    {{cls}}BusyError as BusyError,
)
from {{pkg}}.backend.session import (
    {{cls}}Lease as Lease,
)
from {{pkg}}.plugin import BACKEND_NAME, PLUGIN

if TYPE_CHECKING:
    from pathlib import Path

ENTRY_POINT = "{{pkg}}.plugin:PLUGIN"
# Add your control software's packages so the spec module never imports them.
FORBIDDEN = (
    "numpy",
    "{{pkg}}.backend",
    "{{pkg}}.tasks",
)


def make_backend() -> Backend:
    return Backend({"chip_id": "conformance-chip"})


def test_plugin_conforms() -> None:
    with isolated_task_registry("{{pkg}}"):
        report = run_plugin_conformance(
            PLUGIN,
            entry_point=ENTRY_POINT,
            backend_factories={BACKEND_NAME: make_backend},
            extra_forbidden_prefixes=FORBIDDEN,
            check_references=True,
            # Every task measures, so each must save its data before postprocessing.
            require_raw_data=True,
        )

    assert report.backends == (BACKEND_NAME,)
    assert report.tasks == ((BACKEND_NAME, "CheckT1"),)
    assert report.catalog_tasks == ((BACKEND_NAME, "CheckT1"),)


def test_prepare_run_neither_connects_nor_claims_the_controller(tmp_path: Path) -> None:
    backend = Backend(
        {
            "chip_id": "chip",
            "backend_options": {"controller": "mock://prepare-run", "lock_dir": str(tmp_path)},
        }
    )
    with isolated_task_registry("{{pkg}}.tasks"):
        task = importlib.import_module("{{pkg}}.tasks").CheckT1()
        task.preprocess(backend, "0")
        task.resolve_run_parameters(backend, "0")
        task.prepare_run(backend, "0")

    assert not backend.is_connected
    # The controller is free: a lease that does not wait still gets it.
    with Lease("mock://prepare-run", timeout_s=0.0, lock_dir=tmp_path) as lease:
        assert lease.held


def test_prepare_run_rejects_an_invalid_sweep() -> None:
    backend = make_backend()
    with isolated_task_registry("{{pkg}}.tasks"):
        task = importlib.import_module("{{pkg}}.tasks").CheckT1()
        task.run_parameters["delays"].value = (100.0, 0.0, 11)
        with pytest.raises(ValueError, match="increasing"):
            task.prepare_run(backend, "0")

    assert not backend.is_connected


def test_check_t1_rejects_a_poor_fit() -> None:
    backend = make_backend()
    delays = [float(delay) for delay in range(0, 100, 10)]
    flat = [0.5 + (0.1 if index % 2 else -0.1) for index in range(len(delays))]
    with isolated_task_registry("{{pkg}}.tasks"):
        task = importlib.import_module("{{pkg}}.tasks").CheckT1()
        post = task.postprocess(
            backend, "execution", RunResult(raw_result={"delays_us": delays, "signal": flat}), "0"
        )

    assert post.validation_error is not None
    assert post.validation_error.startswith("T1 fit is poor")
    assert post.output_parameters == {}
    assert set(post.quality_metrics) == {"r2"}
    assert post.quality_metrics["r2"] < task.r2_threshold
    assert len(post.figures) == 1
    assert backend.get_note() == {}


def test_lease_contention_raises_the_busy_error(tmp_path: Path) -> None:
    controller = "mock://contention"
    first = Lease(controller, timeout_s=0.0, lock_dir=tmp_path)
    second = Lease(controller, timeout_s=0.0, lock_dir=tmp_path)

    with first:
        assert first.lock_file is not None
        assert first.lock_file.parent == tmp_path
        with pytest.raises(BusyError, match=controller) as caught:
            second.acquire()

    assert isinstance(caught.value, ResourceBusyError)
    assert not second.held
    with second:
        assert second.held


def test_backend_options_are_validated() -> None:
    with pytest.raises(TypeError, match="lock_timeout_s"):
        Backend({"chip_id": "chip", "backend_options": {"lock_timeout_s": "soon"}})
    with pytest.raises(ValueError, match="lock_timeout_s"):
        Backend({"chip_id": "chip", "backend_options": {"lock_timeout_s": -1}})


def test_a_real_controller_must_be_wired_in() -> None:
    backend = Backend(
        {"chip_id": "chip", "backend_options": {"controller": "tcp://192.0.2.1:5000"}}
    )
    with pytest.raises(NotImplementedError, match="controller client"):
        backend.connect()
    assert not backend.is_connected
'''

_TEMPLATES: Final[dict[str, str]] = {
    "pyproject.toml": _PYPROJECT,
    "README.md": _README,
    "src/{{pkg}}/__init__.py": _INIT,
    "src/{{pkg}}/plugin.py": _PLUGIN,
    "src/{{pkg}}/backend/__init__.py": _BACKEND_INIT,
    "src/{{pkg}}/backend/config.py": _CONFIG,
    "src/{{pkg}}/backend/session.py": _SESSION,
    "src/{{pkg}}/backend/adapter.py": _ADAPTER,
    "src/{{pkg}}/tasks/__init__.py": _TASKS_INIT,
    "src/{{pkg}}/tasks/base.py": _TASKS_BASE,
    "src/{{pkg}}/tasks/registry.py": _TASKS_REGISTRY,
    "src/{{pkg}}/tasks/one_qubit_coarse/__init__.py": _ONE_QUBIT_INIT,
    "src/{{pkg}}/tasks/one_qubit_coarse/check_t1.py": _CHECK_T1,
    "tests/test_plugin_conformance.py": _TEST_CONFORMANCE,
}


if __name__ == "__main__":
    sys.exit(main())

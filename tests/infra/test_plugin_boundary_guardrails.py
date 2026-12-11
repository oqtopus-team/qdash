"""Static import guardrails for the boundary between QDash core and its workspace plugins.

Core (`src/qdash/`) should reach plugins only through entry points, so a core module that
imports a plugin package ties the API and worker images to that plugin's dependencies. The
core-to-plugin check is a ratchet: a per-file baseline records today's imports, and the test
fails when a file adds one and when a file drops below its entry, so the baseline is lowered
or deleted in the same change.

`qdash-qibocal-emulator` is the reference out-of-tree plugin: it imports nothing from QDash
except `qdash.plugin_sdk`, which proves the SDK is enough to write a backend and its tasks.
`qdash-slack` is the reference external integration and is held to the same rule, which proves
the SDK is enough to write an event hook.
`qdash-qubex` and `qdash-qubex-emulator` still import QDash internals; a second per-file ratchet
keeps those imports from growing until both plugins reach the SDK alone.

Both checks parse sources with `ast`, so imports inside functions and `if TYPE_CHECKING:`
blocks count like top-level ones. Imports by string (`importlib`, entry point values) are not
seen; those are the intended way for core to load a plugin.
"""

import ast
import json
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from qdash.api.lib.backend_manifest import list_registered_backend_manifests
from qdash.api.schemas.flow import FlowTemplate
from qdash.api.services.flow.templates import TEMPLATES_INDEX_FILENAME

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGINS_DIR = REPO_ROOT / "plugins"
CORE_ROOT = REPO_ROOT / "src/qdash"
SDK_REFERENCE_PLUGIN_SRC = PLUGINS_DIR / "qdash-qibocal-emulator/src"
SLACK_PLUGIN_SRC = PLUGINS_DIR / "qdash-slack/src"
RATCHETED_PLUGIN_SRCS = (
    PLUGINS_DIR / "qdash-qubex/src",
    PLUGINS_DIR / "qdash-qubex-emulator/src",
)
# Flow template sources a plugin publishes through `flow_templates_dir_resolver`. QDash copies
# them into user flows that the worker runs, so they are written against the flow API
# (`qdash.workflow`, `qdash.calibration`) like the core templates, not against the plugin SDK.
FLOW_TEMPLATE_DIRS = (
    PLUGINS_DIR / "qdash-qubex/src/qdash_qubex/templates",
    PLUGINS_DIR / "qdash-qubex-emulator/src/qdash_qubex_emulator/templates",
)

# Packages known today. Discovery must find each of them, so a pyproject layout change cannot
# silently empty the plugin set and turn the ratchet into a no-op.
_KNOWN_PLUGIN_PACKAGES = frozenset(
    {"qdash_qubex", "qdash_qubex_emulator", "qdash_qibocal_emulator", "qdash_slack"}
)

# Current plugin imports per core file, counted as one per `import` alias or `from` statement.
# Lower an entry when you remove an import and delete it at zero; never raise one or add a file.
_CORE_TO_PLUGIN_IMPORT_BASELINE: dict[str, int] = {}

# Current non-SDK `qdash` imports per plugin file, counted like `_non_sdk_qdash_imports`.
# Lower an entry when you replace an import with the SDK and delete it at zero; never raise one
# or add a file.
_PLUGIN_NON_SDK_IMPORT_BASELINE: dict[str, int] = {
    "plugins/qdash-qubex/src/qdash_qubex/backend/adapter.py": 7,
    "plugins/qdash-qubex/src/qdash_qubex/backend/labels.py": 1,
    "plugins/qdash-qubex/src/qdash_qubex/config/params_updater.py": 1,
    "plugins/qdash-qubex/src/qdash_qubex/config/paths.py": 2,
    "plugins/qdash-qubex/src/qdash_qubex/tasks/cw/_mapping/candidates.py": 1,
    "plugins/qdash-qubex/src/qdash_qubex/tasks/cw/_mapping/measurement.py": 1,
    "plugins/qdash-qubex/src/qdash_qubex/tasks/cw/_mapping/readout_retry.py": 1,
    "plugins/qdash-qubex/src/qdash_qubex/tasks/cw/_mapping/results.py": 1,
    "plugins/qdash-qubex/src/qdash_qubex/tasks/cw/_mapping/windows.py": 1,
    "plugins/qdash-qubex/src/qdash_qubex/tasks/cw/_qubit_spectroscopy/analysis.py": 1,
    "plugins/qdash-qubex/src/qdash_qubex/tasks/cw/check_qubit_frequency_window.py": 1,
    "plugins/qdash-qubex/src/qdash_qubex/tasks/cw/check_qubit_spectroscopy.py": 1,
    "plugins/qdash-qubex/src/qdash_qubex/tasks/cw/check_resonator_qubit_mapping.py": 2,
    "plugins/qdash-qubex/src/qdash_qubex/tasks/cw/check_resonator_spectroscopy.py": 1,
    "plugins/qdash-qubex-emulator/src/qdash_qubex_emulator/tasks/__init__.py": 2,
}

_SDK_PACKAGE = "qdash.plugin_sdk"


@dataclass(frozen=True)
class _ImportRef:
    """One imported module: an `import` alias, or a `from` statement and the names it takes."""

    line: int
    module: str
    names: tuple[str, ...] = ()


def _relative(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def _package_of(path: Path, src_root: Path) -> str:
    """Dotted package a file under ``src_root`` resolves its relative imports against."""
    return ".".join(path.relative_to(src_root).with_suffix("").parts[:-1])


def _iter_imports(source: str, package: str) -> Iterator[_ImportRef]:
    """Yield every import in a module in line order, nested ones included.

    Relative imports are resolved against ``package``.
    """
    nodes = (n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Import | ast.ImportFrom))
    for node in sorted(nodes, key=lambda n: (n.lineno, n.col_offset)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield _ImportRef(node.lineno, alias.name)
            continue
        if node.level == 0:
            module = node.module or ""
        else:
            package_parts = package.split(".")
            anchor = package_parts[: len(package_parts) - (node.level - 1)]
            module = ".".join([*anchor, *([node.module] if node.module is not None else [])])
        yield _ImportRef(node.lineno, module, tuple(alias.name for alias in node.names))


def _is_within(module: str, package: str) -> bool:
    return module == package or module.startswith(f"{package}.")


def _discover_plugin_packages() -> frozenset[str]:
    """Return the top-level packages the workspace plugins ship, read from their wheel config."""
    packages: set[str] = set()
    for pyproject in sorted(PLUGINS_DIR.glob("*/pyproject.toml")):
        config = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        wheel = config.get("tool", {}).get("hatch", {}).get("build", {}).get("targets", {})
        for entry in wheel.get("wheel", {}).get("packages", []):
            packages.add(Path(entry).name)
    return frozenset(packages)


def _plugin_imports(source: str, package: str, plugins: frozenset[str]) -> list[_ImportRef]:
    return [
        ref
        for ref in _iter_imports(source, package)
        if any(_is_within(ref.module, plugin) for plugin in plugins)
    ]


def _non_sdk_qdash_imports(source: str, package: str) -> list[str]:
    """Return each `qdash` import in a source that does not name `qdash.plugin_sdk` itself.

    `import qdash` and `from qdash import ...` are rejected even for `plugin_sdk`: the SDK is
    imported by its full module path, so the allowed form is easy to read and to grep for.
    """
    return [
        f"{ref.line}: {ref.module}"
        for ref in _iter_imports(source, package)
        if _is_within(ref.module, "qdash") and not _is_within(ref.module, _SDK_PACKAGE)
    ]


def test_plugin_package_discovery_finds_known_plugins() -> None:
    discovered = _discover_plugin_packages()

    missing = sorted(_KNOWN_PLUGIN_PACKAGES - discovered)
    assert not missing, (
        "Plugin packages are read from `[tool.hatch.build.targets.wheel] packages` in "
        "plugins/*/pyproject.toml. Update `_discover_plugin_packages` if that layout changed. "
        f"Missing: {', '.join(missing)}"
    )


def test_core_imports_of_plugin_packages_do_not_grow() -> None:
    """Core modules add no plugin imports and lower the baseline when they remove one."""
    plugins = _discover_plugin_packages() | _KNOWN_PLUGIN_PACKAGES
    counts: dict[str, int] = {}
    details: dict[str, list[str]] = {}
    for path in sorted(CORE_ROOT.rglob("*.py")):
        refs = _plugin_imports(
            path.read_text(encoding="utf-8"), _package_of(path, REPO_ROOT / "src"), plugins
        )
        if refs:
            rel = _relative(path)
            counts[rel] = len(refs)
            details[rel] = [f"{ref.line}: {ref.module}" for ref in refs]

    grown = [
        f"{rel}: {count} plugin imports (baseline {_CORE_TO_PLUGIN_IMPORT_BASELINE.get(rel, 0)})\n"
        + "\n".join(f"    {detail}" for detail in details[rel])
        for rel, count in sorted(counts.items())
        if count > _CORE_TO_PLUGIN_IMPORT_BASELINE.get(rel, 0)
    ]
    assert not grown, (
        "Core QDash must not import workspace plugin packages; the API and worker would then "
        "require the plugin and its dependencies. Load the plugin through its entry point, or "
        "move the shared code into qdash.plugin_sdk or the core module that owns it:\n"
        + "\n".join(grown)
    )

    stale = [
        f"{rel}: {counts.get(rel, 0)} plugin imports (baseline {allowed})"
        for rel, allowed in sorted(_CORE_TO_PLUGIN_IMPORT_BASELINE.items())
        if counts.get(rel, 0) < allowed
    ]
    assert not stale, (
        "These files import fewer plugin packages than their baseline. Lower the entry in "
        "`_CORE_TO_PLUGIN_IMPORT_BASELINE`, or delete it at zero, so the ratchet stays tight:\n"
        + "\n".join(stale)
    )


def test_sdk_reference_plugin_imports_only_plugin_sdk() -> None:
    """`qdash-qibocal-emulator` reaches QDash only through `qdash.plugin_sdk`."""
    violations = [
        f"{_relative(path)}:{violation}"
        for path in sorted(SDK_REFERENCE_PLUGIN_SRC.rglob("*.py"))
        for violation in _non_sdk_qdash_imports(
            path.read_text(encoding="utf-8"), _package_of(path, SDK_REFERENCE_PLUGIN_SRC)
        )
    ]

    assert not violations, (
        "qdash-qibocal-emulator is the out-of-tree plugin that shows the SDK is sufficient. "
        "Import QDash APIs as `import qdash.plugin_sdk[.sub]` or "
        "`from qdash.plugin_sdk[.sub] import ...` only, never `from qdash import ...`; if the "
        "SDK lacks something, add it to "
        "the SDK instead of importing QDash internals:\n" + "\n".join(violations)
    )


def test_slack_plugin_imports_only_plugin_sdk() -> None:
    """`qdash-slack` reaches QDash only through `qdash.plugin_sdk`, with no baseline."""
    sources = sorted(SLACK_PLUGIN_SRC.rglob("*.py"))
    violations = [
        f"{_relative(path)}:{violation}"
        for path in sources
        for violation in _non_sdk_qdash_imports(
            path.read_text(encoding="utf-8"), _package_of(path, SLACK_PLUGIN_SRC)
        )
    ]

    assert sources, f"Update SLACK_PLUGIN_SRC; no sources under {_relative(SLACK_PLUGIN_SRC)}"
    assert not violations, (
        "qdash-slack is the reference event hook plugin and imports QDash only through "
        "`qdash.plugin_sdk`. If the SDK lacks something the hook needs, add it to the SDK:\n"
        + "\n".join(violations)
    )


# Third-party packages only a plugin may import. Core posts to these services through plugin
# hooks, so the API and worker images never need the client library.
_PLUGIN_ONLY_PACKAGES = ("slack_sdk",)


def test_core_never_imports_plugin_only_packages() -> None:
    """Core QDash never imports `slack_sdk`; Slack lives in the `qdash-slack` plugin."""
    violations = [
        f"{_relative(path)}:{ref.line}: {ref.module}"
        for path in sorted(CORE_ROOT.rglob("*.py"))
        for ref in _iter_imports(
            path.read_text(encoding="utf-8"), _package_of(path, REPO_ROOT / "src")
        )
        if any(_is_within(ref.module, package) for package in _PLUGIN_ONLY_PACKAGES)
    ]

    assert not violations, (
        "Core QDash must not import a client library that belongs to a plugin. Emit a plugin "
        "event (`qdash.common.plugins.emit_event`) and let the plugin's hook call the "
        "service:\n" + "\n".join(violations)
    )


def test_core_does_not_depend_on_plugin_only_packages() -> None:
    """No core package declares a plugin-only package as a direct dependency."""
    offenders = []
    for pyproject in (
        REPO_ROOT / "pyproject.toml",
        CORE_ROOT / "api/pyproject.toml",
        CORE_ROOT / "workflow/pyproject.toml",
    ):
        dependencies = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"].get(
            "dependencies", []
        )
        for dependency in dependencies:
            name = dependency.split(";")[0].strip()
            for separator in ("[", "=", "<", ">", "!", "~", " "):
                name = name.split(separator)[0]
            if name.replace("-", "_").lower() in _PLUGIN_ONLY_PACKAGES:
                offenders.append(f"{_relative(pyproject)}: {dependency}")

    assert not offenders, (
        "Install a plugin's client library through the plugin's own dependencies or extras, "
        "not core's:\n" + "\n".join(offenders)
    )


def test_flow_template_dirs_are_registered_template_indexes() -> None:
    """Each excluded directory must be a template index a registered backend publishes.

    A moved or renamed template directory, or an entry that is not a backend's
    `flow_templates_dir_resolver` result, must not silently widen the exclusion.
    """
    published = {
        directory.resolve(): name
        for name, manifest in list_registered_backend_manifests().items()
        if (directory := manifest.resolve_flow_templates_dir()) is not None
    }
    for directory in FLOW_TEMPLATE_DIRS:
        relative = _relative(directory)
        assert directory.is_dir(), f"Update FLOW_TEMPLATE_DIRS; missing: {relative}"
        assert directory.resolve() in published, (
            f"{relative} is no registered backend's flow_templates_dir_resolver result; "
            "remove it from FLOW_TEMPLATE_DIRS"
        )
        index_file = directory / TEMPLATES_INDEX_FILENAME
        assert index_file.is_file(), f"{relative} has no {TEMPLATES_INDEX_FILENAME}"
        entries = json.loads(index_file.read_text(encoding="utf-8"))
        assert isinstance(entries, list), f"{_relative(index_file)} must hold a JSON list"
        assert entries, f"{_relative(index_file)} lists no templates"
        for entry in entries:
            template = FlowTemplate.model_validate(entry)
            assert (directory / template.filename).is_file(), (
                f"{_relative(index_file)} names a missing file: {template.filename}"
            )


def test_qubex_plugin_imports_of_qdash_internals_do_not_grow() -> None:
    """The qubex plugins add no non-SDK `qdash` imports and lower the baseline on removal."""
    counts: dict[str, int] = {}
    details: dict[str, list[str]] = {}
    for src_root in RATCHETED_PLUGIN_SRCS:
        for path in sorted(src_root.rglob("*.py")):
            if any(path.is_relative_to(directory) for directory in FLOW_TEMPLATE_DIRS):
                continue
            violations = _non_sdk_qdash_imports(
                path.read_text(encoding="utf-8"), _package_of(path, src_root)
            )
            if violations:
                rel = _relative(path)
                counts[rel] = len(violations)
                details[rel] = violations

    grown = [
        f"{rel}: {count} non-SDK qdash imports "
        f"(baseline {_PLUGIN_NON_SDK_IMPORT_BASELINE.get(rel, 0)})\n"
        + "\n".join(f"    {detail}" for detail in details[rel])
        for rel, count in sorted(counts.items())
        if count > _PLUGIN_NON_SDK_IMPORT_BASELINE.get(rel, 0)
    ]
    assert not grown, (
        "qdash-qubex and qdash-qubex-emulator are moving to `qdash.plugin_sdk` only. Import "
        "QDash APIs as `import qdash.plugin_sdk[.sub]` or `from qdash.plugin_sdk[.sub] import "
        "...`; if the SDK lacks something, add it to the SDK instead of importing QDash "
        "internals:\n" + "\n".join(grown)
    )

    stale = [
        f"{rel}: {counts.get(rel, 0)} non-SDK qdash imports (baseline {allowed})"
        for rel, allowed in sorted(_PLUGIN_NON_SDK_IMPORT_BASELINE.items())
        if counts.get(rel, 0) < allowed
    ]
    assert not stale, (
        "These files import fewer QDash internals than their baseline. Lower the entry in "
        "`_PLUGIN_NON_SDK_IMPORT_BASELINE`, or delete it at zero, so the ratchet stays tight:\n"
        + "\n".join(stale)
    )


_PLUGINS = frozenset({"qdash_qubex"})


def test_scanner_finds_top_level_from_and_nested_imports() -> None:
    source = (
        "from typing import TYPE_CHECKING\n"
        "import qdash_qubex\n"
        "from qdash_qubex.config import paths\n"
        "import qdash_qubex_extra\n"
        "if TYPE_CHECKING:\n"
        "    from qdash_qubex.backend import QubexBackend\n"
        "def load() -> None:\n"
        "    import qdash_qubex.tasks as tasks\n"
        "class Holder:\n"
        "    def method(self) -> None:\n"
        "        from qdash_qubex import device\n"
    )

    found = [(ref.line, ref.module) for ref in _plugin_imports(source, "qdash.api", _PLUGINS)]

    assert sorted(found) == [
        (2, "qdash_qubex"),
        (3, "qdash_qubex.config"),
        (6, "qdash_qubex.backend"),
        (8, "qdash_qubex.tasks"),
        (11, "qdash_qubex"),
    ]


def test_scanner_resolves_relative_imports_within_own_package() -> None:
    source = "from . import sibling\nfrom ..config import paths\n"

    modules = [ref.module for ref in _iter_imports(source, "qdash_qubex.backend")]

    assert modules == ["qdash_qubex.backend", "qdash_qubex.config"]
    assert _plugin_imports(source, "qdash.api.services", _PLUGINS) == []


def test_sdk_isolation_allows_only_plugin_sdk() -> None:
    allowed = (
        "import qdash.plugin_sdk\n"
        "from qdash.plugin_sdk import ParameterDef\n"
        "import qdash.plugin_sdk.units as units\n"
        "from qdash.plugin_sdk.units import Unit\n"
        "from .tasks import base\n"
    )
    forbidden = (
        "from qdash import plugin_sdk\n"
        "from qdash import dbmodel\n"
        "def run() -> None:\n"
        "    from qdash.workflow.engine import Engine\n"
        "import qdash\n"
        "import qdash.plugin_sdk_extra\n"
        "from qdash.plugin_sdk_extra import thing\n"
    )

    assert _non_sdk_qdash_imports(allowed, "qdash_qibocal_emulator") == []
    assert _non_sdk_qdash_imports(forbidden, "qdash_qibocal_emulator") == [
        "1: qdash",
        "2: qdash",
        "4: qdash.workflow.engine",
        "5: qdash",
        "6: qdash.plugin_sdk_extra",
        "7: qdash.plugin_sdk_extra",
    ]

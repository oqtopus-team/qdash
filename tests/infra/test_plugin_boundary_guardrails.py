"""Static import guardrails for the boundary between QDash core and its workspace plugins.

Core (`src/qdash/`) should reach plugins only through entry points, so a core module that
imports a plugin package ties the API and worker images to that plugin's dependencies. The
core-to-plugin check is a ratchet: a per-file baseline records today's imports, and the test
fails when a file adds one and when a file drops below its entry, so the baseline is lowered
or deleted in the same change.

Every plugin under `plugins/`, and every example plugin under `examples/`, imports nothing
from QDash except `qdash.plugin_sdk`, which proves the SDK is enough to write a backend, its
tasks, its API-side manifest, and an event hook. The flow templates a plugin publishes are the one exception: they are user flows written
against the flow API.

Every plugin also pins the SDK contract it requires as a literal `REQUIRED_SDK_API_VERSION`,
never as the installed SDK's own `PLUGIN_SDK_API_VERSION`, so the version handshake can still
reject it after an incompatible SDK release.

The checks parse sources with `ast`, so imports inside functions and `if TYPE_CHECKING:`
blocks count like top-level ones. Imports by string (`importlib`, entry point values) are not
seen; those are the intended way for core to load a plugin.
"""

import ast
import importlib
import json
import sys
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from qdash.api.lib.backend_manifest import list_registered_backend_manifests
from qdash.api.schemas.flow import FlowTemplate
from qdash.api.services.flow.templates import TEMPLATES_INDEX_FILENAME
from qdash.plugin_sdk import PluginSpec

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGINS_DIR = REPO_ROOT / "plugins"
# Copy-paste starter plugins; they are not workspace members but follow the same boundary.
EXAMPLES_DIR = REPO_ROOT / "examples"
CORE_ROOT = REPO_ROOT / "src/qdash"
# Flow template sources a plugin publishes through `flow_templates_dir_resolver`. QDash copies
# them into user flows that the worker runs, so they are written against the flow API
# (`qdash.workflow`, `qdash.calibration`) like the core templates, not against the plugin SDK.
FLOW_TEMPLATE_DIRS = (
    PLUGINS_DIR / "qdash-qubex/src/qdash_qubex/templates",
    PLUGINS_DIR / "qdash-qubex-emulator/src/qdash_qubex_emulator/templates",
    PLUGINS_DIR / "qdash-qibocal-emulator/src/qdash_qibocal_emulator/templates",
    PLUGINS_DIR / "qdash-tergite-emulator/src/qdash_tergite_emulator/templates",
    PLUGINS_DIR / "qdash-qm/src/qdash_qm/templates",
    PLUGINS_DIR / "qdash-laboneq/src/qdash_laboneq/templates",
    PLUGINS_DIR / "qdash-qblox/src/qdash_qblox/templates",
    EXAMPLES_DIR / "minimal-backend-plugin/src/qdash_minimal_lab/templates",
)

# Packages known today. Discovery must find each of them, so a pyproject layout change cannot
# silently empty the plugin set and turn the ratchet into a no-op.
_KNOWN_PLUGIN_PACKAGES = frozenset(
    {
        "qdash_qubex",
        "qdash_qubex_emulator",
        "qdash_qibocal_emulator",
        "qdash_tergite_emulator",
        "qdash_qm",
        "qdash_laboneq",
        "qdash_qblox",
        "qdash_slack",
    }
)

# Current plugin imports per core file, counted as one per `import` alias or `from` statement.
# Lower an entry when you remove an import and delete it at zero; never raise one or add a file.
_CORE_TO_PLUGIN_IMPORT_BASELINE: dict[str, int] = {}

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


def _plugin_source_roots() -> list[Path]:
    return sorted(
        path
        for directory in (PLUGINS_DIR, EXAMPLES_DIR)
        for path in directory.glob("*/src")
        if path.is_dir()
    )


def test_plugin_source_roots_cover_known_plugins() -> None:
    roots = {root.parent.name for root in _plugin_source_roots()}

    assert {
        "qdash-qubex",
        "qdash-qubex-emulator",
        "qdash-qibocal-emulator",
        "qdash-tergite-emulator",
        "qdash-qm",
        "qdash-laboneq",
        "qdash-qblox",
        "qdash-slack",
        "minimal-backend-plugin",
    } <= roots, (
        "Update _plugin_source_roots; plugins/*/src and examples/*/src no longer find every plugin"
    )


def test_plugins_import_only_plugin_sdk() -> None:
    """Every plugin reaches QDash only through `qdash.plugin_sdk`, with no baseline."""
    violations = [
        f"{_relative(path)}:{violation}"
        for src_root in _plugin_source_roots()
        for path in sorted(src_root.rglob("*.py"))
        if not any(path.is_relative_to(directory) for directory in FLOW_TEMPLATE_DIRS)
        for violation in _non_sdk_qdash_imports(
            path.read_text(encoding="utf-8"), _package_of(path, src_root)
        )
    ]

    assert not violations, (
        "Plugins import QDash APIs as `import qdash.plugin_sdk[.sub]` or "
        "`from qdash.plugin_sdk[.sub] import ...` only, never `from qdash import ...`. If the "
        "SDK lacks something, add a contract to the SDK, or a service to "
        "`qdash.plugin_sdk.QDashServices`, instead of importing QDash internals:\n"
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
    """No core package declares a plugin-only package as a direct dependency.

    The root ``qdash`` distribution is core's only project; any project file added under
    ``src/qdash`` is checked too.
    """
    offenders = []
    for pyproject in (REPO_ROOT / "pyproject.toml", *sorted(CORE_ROOT.rglob("pyproject.toml"))):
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


def _uninstalled_plugin_template_dirs(plugin_root: Path) -> set[Path]:
    """Return the flow template directories the plugin at ``plugin_root`` publishes.

    For a plugin outside the uv workspace, which ``uv sync`` does not install, so its entry
    point is not registered. Each ``qdash.plugins`` entry point its ``pyproject.toml`` declares
    is imported from its ``src/``, and ``sys.path`` and ``sys.modules`` are restored after.
    """
    config = tomllib.loads((plugin_root / "pyproject.toml").read_text(encoding="utf-8"))
    entry_points = config["project"].get("entry-points", {}).get("qdash.plugins", {})
    assert entry_points, f"{_relative(plugin_root)} declares no qdash.plugins entry point"
    src = str(plugin_root / "src")
    saved_path = list(sys.path)
    saved_modules = set(sys.modules)
    directories: set[Path] = set()
    try:
        sys.path.insert(0, src)
        for value in entry_points.values():
            module_name, _, attribute = value.partition(":")
            spec = getattr(importlib.import_module(module_name), attribute)
            assert isinstance(spec, PluginSpec), f"{value} is not a PluginSpec"
            directories.update(
                directory.resolve()
                for backend in spec.backends
                if backend.manifest is not None
                and (directory := backend.manifest.resolve_flow_templates_dir()) is not None
            )
    finally:
        sys.path[:] = saved_path
        for name in set(sys.modules) - saved_modules:
            del sys.modules[name]
    return directories


def test_flow_template_dirs_are_registered_template_indexes() -> None:
    """Each excluded directory must be a template index a backend plugin publishes.

    A moved or renamed template directory, or an entry that is not a backend's
    `flow_templates_dir_resolver` result, must not silently widen the exclusion. A plugin
    outside the uv workspace is not installed, so its own `qdash.plugins` spec is checked.
    """
    published = {
        directory.resolve()
        for manifest in list_registered_backend_manifests().values()
        if (directory := manifest.resolve_flow_templates_dir()) is not None
    }
    for directory in FLOW_TEMPLATE_DIRS:
        relative = _relative(directory)
        assert directory.is_dir(), f"Update FLOW_TEMPLATE_DIRS; missing: {relative}"
        if directory.resolve() not in published:
            # Each directory is <plugin root>/src/<package>/templates.
            plugin_root = directory.parents[2]
            published |= _uninstalled_plugin_template_dirs(plugin_root)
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
        "    from qdash.workflow.execution import ExecutionRunner\n"
        "import qdash\n"
        "import qdash.plugin_sdk_extra\n"
        "from qdash.plugin_sdk_extra import thing\n"
    )

    assert _non_sdk_qdash_imports(allowed, "qdash_qibocal_emulator") == []
    assert _non_sdk_qdash_imports(forbidden, "qdash_qibocal_emulator") == [
        "1: qdash",
        "2: qdash",
        "4: qdash.workflow.execution",
        "5: qdash",
        "6: qdash.plugin_sdk_extra",
        "7: qdash.plugin_sdk_extra",
    ]


_LIVE_SDK_VERSION = "PLUGIN_SDK_API_VERSION"


def _references_live_sdk_version(node: ast.AST) -> bool:
    return any(
        (isinstance(child, ast.Name) and child.id == _LIVE_SDK_VERSION)
        or (isinstance(child, ast.Attribute) and child.attr == _LIVE_SDK_VERSION)
        for child in ast.walk(node)
    )


def _is_sdk_api_version_target(target: ast.expr) -> bool:
    return (isinstance(target, ast.Name) and target.id == "sdk_api_version") or (
        isinstance(target, ast.Attribute) and target.attr == "sdk_api_version"
    )


def _live_sdk_version_pins(source: str) -> list[str]:
    """Lines where a plugin pins ``sdk_api_version`` to, or imports, the SDK's own version.

    A plugin that copies :data:`qdash.plugin_sdk.PLUGIN_SDK_API_VERSION` claims every contract
    the installed SDK offers, so the handshake can never reject it; it must pin the contract it
    was built against as a literal instead.
    """
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and any(
            alias.name == _LIVE_SDK_VERSION for alias in node.names
        ):
            found.append(f"{node.lineno}: imports {_LIVE_SDK_VERSION}")
        elif isinstance(node, ast.keyword) and node.arg == "sdk_api_version":
            if _references_live_sdk_version(node.value):
                found.append(f"{node.value.lineno}: sdk_api_version={_LIVE_SDK_VERSION}")
        elif isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(_is_sdk_api_version_target(t) for t in targets) and (
                _references_live_sdk_version(node.value)
            ):
                found.append(f"{node.lineno}: sdk_api_version = {_LIVE_SDK_VERSION}")
    return sorted(set(found), key=lambda entry: int(entry.split(":", 1)[0]))


def test_plugins_pin_a_literal_sdk_api_version() -> None:
    """No plugin declares the installed SDK's version as the contract it requires."""
    violations = [
        f"{_relative(path)}:{violation}"
        for src_root in _plugin_source_roots()
        for path in sorted(src_root.rglob("*.py"))
        for violation in _live_sdk_version_pins(path.read_text(encoding="utf-8"))
    ]

    assert not violations, (
        "Plugins pass their PluginSpec a literal `REQUIRED_SDK_API_VERSION` declared in their "
        "plugin module, never `qdash.plugin_sdk.PLUGIN_SDK_API_VERSION`, which always matches "
        "the installed SDK and so disables the compatibility check:\n" + "\n".join(violations)
    )


def test_live_sdk_version_scanner_finds_every_pin() -> None:
    source = (
        "from qdash.plugin_sdk import PLUGIN_SDK_API_VERSION\n"
        "import qdash.plugin_sdk as sdk\n"
        "SPEC = PluginSpec(id='x', sdk_api_version=PLUGIN_SDK_API_VERSION)\n"
        "class Backend:\n"
        "    sdk_api_version: ClassVar[str | None] = sdk.PLUGIN_SDK_API_VERSION\n"
        "    other = PLUGIN_SDK_API_VERSION\n"
        "Backend.sdk_api_version = PLUGIN_SDK_API_VERSION\n"
        "OK = PluginSpec(id='y', sdk_api_version=REQUIRED_SDK_API_VERSION)\n"
        "class Fine:\n"
        "    sdk_api_version = '1.0.0'\n"
    )

    assert _live_sdk_version_pins(source) == [
        "1: imports PLUGIN_SDK_API_VERSION",
        "3: sdk_api_version=PLUGIN_SDK_API_VERSION",
        "5: sdk_api_version = PLUGIN_SDK_API_VERSION",
        "7: sdk_api_version = PLUGIN_SDK_API_VERSION",
    ]

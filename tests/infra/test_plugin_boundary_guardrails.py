"""Static import guardrails for the boundary between QDash core and its workspace plugins.

Core (`src/qdash/`) should reach plugins only through entry points, so a core module that
imports a plugin package ties the API and worker images to that plugin's dependencies. The
core-to-plugin check is a ratchet: a per-file baseline records today's imports, and the test
fails when a file adds one and when a file drops below its entry, so the baseline is lowered
or deleted in the same change.

`qdash-qibocal-emulator` is the reference out-of-tree plugin: it imports nothing from QDash
except `qdash.plugin_sdk`, which proves the SDK is enough to write a backend and its tasks.

Both checks parse sources with `ast`, so imports inside functions and `if TYPE_CHECKING:`
blocks count like top-level ones. Imports by string (`importlib`, entry point values) are not
seen; those are the intended way for core to load a plugin.
"""

import ast
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGINS_DIR = REPO_ROOT / "plugins"
CORE_ROOT = REPO_ROOT / "src/qdash"
SDK_REFERENCE_PLUGIN_SRC = PLUGINS_DIR / "qdash-qibocal-emulator/src"

# Packages known today. Discovery must find each of them, so a pyproject layout change cannot
# silently empty the plugin set and turn the ratchet into a no-op.
_KNOWN_PLUGIN_PACKAGES = frozenset(
    {"qdash_qubex", "qdash_qubex_emulator", "qdash_qibocal_emulator"}
)

# Current plugin imports per core file, counted as one per `import` alias or `from` statement.
# Lower an entry when you remove an import and delete it at zero; never raise one or add a file.
_CORE_TO_PLUGIN_IMPORT_BASELINE: dict[str, int] = {
    "src/qdash/api/services/calibration_github_service.py": 2,
    "src/qdash/api/services/chip/config_scaffold.py": 1,
    "src/qdash/api/services/file_service.py": 1,
    "src/qdash/api/services/manual_update_service.py": 2,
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

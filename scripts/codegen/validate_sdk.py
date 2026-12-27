#!/usr/bin/env python3
"""Check the generated Python and TypeScript SDKs for naming and dependency defects.

    uv run python scripts/codegen/validate_sdk.py --check

Three rules, each reported with the file and symbol it concerns:

1. **Collision suffixes.** No generated type is named with a meaningless numeric suffix, the
   way a code generator tells two inline types apart (``ExecutionMode1``, ``StepId2``), and
   ``_authoring.py`` defines no ``RootModel`` subclass. A name is flagged when it ends in a
   lowercase letter followed by digits, or when it is another top-level type of the same file
   followed by digits (``API`` and ``API1``). Domain names such as ``T1``, ``X90``, ``CheckZX90``,
   or ``ApiV2`` end in an uppercase letter or a digit run after one, so they pass.
2. **Public exports.** No ``__all__`` of a public SDK module lists a private name or a name
   that breaks rule 1.
3. **Legacy client isolation.** Neither SDK nor its generator imports the qdash-client
   packages or their generator.

The script needs only the standard library.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

REPO_ROOT = Path(__file__).resolve().parents[2]
PYTHON_GENERATED = Path("sdks/python/src/qdash/sdk/_generated")
TYPESCRIPT_GENERATED = Path("sdks/typescript/src/_generated")
AUTHORING_MODULE = "_authoring.py"
PUBLIC_EXPORT_MODULES = (
    Path("sdks/python/src/qdash/sdk/__init__.py"),
    Path("sdks/python/src/qdash/sdk/calibration_spec.py"),
    Path("sdks/python/src/qdash/sdk/dashboard.py"),
    Path("sdks/python/src/qdash/sdk/types.py"),
    Path("sdks/python/src/qdash/sdk/calibration.py"),
    Path("sdks/python/src/qdash/sdk/errors.py"),
    Path("sdks/python/src/qdash/sdk/sweep.py"),
    Path("sdks/python/src/qdash/sdk/_generated/types/__init__.py"),
    Path("sdks/python/src/qdash/calibration/__init__.py"),
)
PYTHON_ISOLATED_SOURCES = (
    Path("scripts/generate_python_sdk.py"),
    Path("scripts/codegen"),
    Path("sdks/python/src"),
)
TYPESCRIPT_ISOLATED_SOURCES = (
    Path("sdks/typescript/scripts/generate.mjs"),
    Path("sdks/typescript/src"),
)

# Generated type names that end in digits for a real reason a future schema may need. Each
# entry needs a comment naming the schema; keep it empty until one does.
ALLOWED_NUMERIC_TYPE_NAMES: frozenset[str] = frozenset()
# Public names that start with an underscore by convention.
ALLOWED_PRIVATE_EXPORTS = frozenset({"__version__"})

_LOWERCASE_THEN_DIGITS = re.compile(r"(?P<base>.*[a-z])(?P<digits>[0-9]+)$")
_TRAILING_DIGITS = re.compile(r"(?P<base>[A-Za-z_][A-Za-z0-9_]*?)(?P<digits>[0-9]+)$")
_TYPESCRIPT_DECLARATION = re.compile(
    r"^\s*export\s+(?:declare\s+)?(?:abstract\s+)?(?:const\s+enum|interface|type|class|const|enum)"
    r"\s+(?P<name>[A-Za-z_$][A-Za-z0-9_$]*)",
    re.MULTILINE,
)
_TYPESCRIPT_SPECIFIER = re.compile(
    r"""(?:\bfrom\s*|\bimport\s*\(\s*|\brequire\s*\(\s*|^\s*import\s+)(?P<quote>['"])"""
    r"""(?P<specifier>[^'"]+)(?P=quote)""",
    re.MULTILINE,
)
_PYTHON_LEGACY_MODULES = ("generate_python_client_models", "qdash.client")
_LEGACY_PATH_FRAGMENTS = ("clients/python", "clients/typescript")
_TYPESCRIPT_LEGACY_PACKAGE = "@oqtopus-team/qdash-client"
# Calls that load a module from a name or path given as a string.
_DYNAMIC_IMPORTS = frozenset({"import_module", "__import__", "spec_from_file_location", "run_path"})


@dataclasses.dataclass(frozen=True, order=True)
class Violation:
    """One defect, located by the file and symbol it concerns."""

    path: str
    symbol: str
    rule: str
    detail: str

    def __str__(self) -> str:
        return f"{self.path}: {self.symbol}: [{self.rule}] {self.detail}"


# Rule 1: collision suffixes.


def collision_suffix(name: str, siblings: Iterable[str] = ()) -> str | None:
    """Why ``name`` looks like a numbered collision, or ``None`` when it does not.

    ``siblings`` are the other top-level type names of the same file or namespace.
    """
    if name in ALLOWED_NUMERIC_TYPE_NAMES:
        return None
    if _LOWERCASE_THEN_DIGITS.fullmatch(name):
        return "ends in a lowercase letter followed by a numeric suffix"
    match = _TRAILING_DIGITS.fullmatch(name)
    if match and match["base"] in set(siblings):
        return f"is {match['base']!r} with a numeric suffix"
    return None


def _is_type_alias_assignment(node: ast.stmt) -> list[str]:
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        annotation = ast.unparse(node.annotation)
        if annotation.rsplit(".", 1)[-1] == "TypeAlias":
            return [node.target.id]
    if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
        func = ast.unparse(node.value.func)
        if func.rsplit(".", 1)[-1] == "TypeAliasType":
            return [target.id for target in node.targets if isinstance(target, ast.Name)]
    return []


def python_type_names(tree: ast.Module) -> list[str]:
    """Top-level classes and type aliases (PEP 695, ``TypeAlias``, ``TypeAliasType``)."""
    names: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            names.append(node.name)
        elif sys.version_info >= (3, 12) and isinstance(node, ast.TypeAlias):
            names.append(ast.unparse(node.name))
        else:
            names.extend(_is_type_alias_assignment(node))
    return names


def _root_model_classes(tree: ast.Module) -> list[str]:
    return [
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and any(
            ast.unparse(base.value if isinstance(base, ast.Subscript) else base).rsplit(".", 1)[-1]
            == "RootModel"
            for base in node.bases
        )
    ]


def _suffix_violations(path: str, names: list[str]) -> list[Violation]:
    found = []
    for name in names:
        reason = collision_suffix(name, (other for other in names if other != name))
        if reason is not None:
            found.append(Violation(path, name, "collision-suffix", reason))
    return found


def validate_python_source(path: str, source: str | bytes) -> list[Violation]:
    """Rule 1 for one generated Python module; ``path`` is relative to the package."""
    try:
        tree = ast.parse(source)
    except SyntaxError as err:
        return [Violation(path, "<module>", "syntax-error", str(err))]
    found = _suffix_violations(path, python_type_names(tree))
    if Path(path).name == AUTHORING_MODULE:
        found += [
            Violation(path, name, "root-model", "authoring models must not define RootModel types")
            for name in _root_model_classes(tree)
        ]
    return found


def validate_python_sdk_files(files: Mapping[str, bytes]) -> list[Violation]:
    """Rule 1 for a generated Python package given as ``{relative path: content}``."""
    found: list[Violation] = []
    for path, content in sorted(files.items()):
        if path.endswith(".py"):
            found += validate_python_source(path, content)
    return sorted(found)


def typescript_type_names(source: str) -> list[str]:
    """Exported interfaces, types, classes, constants, and enums of a TypeScript module."""
    return [match["name"] for match in _TYPESCRIPT_DECLARATION.finditer(source)]


def validate_typescript_source(path: str, source: str) -> list[Violation]:
    """Rule 1 for one generated TypeScript module."""
    return _suffix_violations(path, sorted(set(typescript_type_names(source))))


# Rule 2: public exports.


def module_exports(tree: ast.Module) -> list[str] | None:
    """The string entries of a module's top-level ``__all__``, or ``None`` without one."""
    for node in tree.body:
        target: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign):
            target = node.target
        if not (isinstance(target, ast.Name) and target.id == "__all__"):
            continue
        value = node.value
        if isinstance(value, ast.List | ast.Tuple):
            return [
                element.value
                for element in value.elts
                if isinstance(element, ast.Constant) and isinstance(element.value, str)
            ]
    return None


def public_definitions(tree: ast.Module) -> list[str]:
    """Top-level classes, functions, and assignments of a module without a literal ``__all__``."""
    names: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            names.append(node.name)
        elif isinstance(node, ast.Assign):
            names += [target.id for target in node.targets if isinstance(target, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.append(node.target.id)
    return [name for name in names if not name.startswith("_")]


def validate_exports(path: str, source: str) -> list[Violation]:
    """Rule 2 for one public module.

    A module whose ``__all__`` is not a literal list (or that has none) is judged by its
    public top-level definitions, since those are what ``import *`` and readers see.
    """
    tree = ast.parse(source)
    exports = module_exports(tree)
    if exports is None:
        return _suffix_violations(path, public_definitions(tree))
    found = [
        Violation(path, name, "private-export", "a public __all__ lists a private name")
        for name in exports
        if name.startswith("_") and name not in ALLOWED_PRIVATE_EXPORTS
    ]
    found += _suffix_violations(path, exports)
    return found


# Rule 3: legacy client isolation.


def _is_legacy_module(module: str) -> bool:
    parts = module.split(".")
    return (
        "generate_python_client_models" in parts
        or module == "qdash.client"
        or module.startswith("qdash.client.")
    )


def _call_name(node: ast.Call) -> str:
    return ast.unparse(node.func).rsplit(".", 1)[-1]


def validate_python_isolation(path: str, source: str) -> list[Violation]:
    """Rule 3 for one Python module: imports and string module or path loads."""
    found = []
    for node in ast.walk(ast.parse(source)):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module is not None and node.level == 0:
            modules = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
        elif isinstance(node, ast.Call) and _call_name(node) in _DYNAMIC_IMPORTS:
            modules = [
                arg.value
                for arg in node.args
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
            ]
        for module in modules:
            legacy_path = any(fragment in module for fragment in _LEGACY_PATH_FRAGMENTS)
            if _is_legacy_module(module) or legacy_path:
                found.append(
                    Violation(path, module, "legacy-client-import", "imports the legacy client")
                )
                break
    return found


def validate_typescript_isolation(path: str, source: str) -> list[Violation]:
    """Rule 3 for one TypeScript or JavaScript module: its import specifiers."""
    found = []
    for match in _TYPESCRIPT_SPECIFIER.finditer(source):
        specifier = match["specifier"]
        legacy_package = specifier == _TYPESCRIPT_LEGACY_PACKAGE or specifier.startswith(
            f"{_TYPESCRIPT_LEGACY_PACKAGE}/"
        )
        if legacy_package or "clients/typescript" in specifier:
            found.append(
                Violation(path, specifier, "legacy-client-import", "imports the legacy client")
            )
    return found


# Repository scan.


def _files(root: Path, sources: Iterable[Path], suffixes: tuple[str, ...]) -> list[Path]:
    found: list[Path] = []
    for source in sources:
        path = root / source
        if path.is_file():
            found.append(path)
        elif path.is_dir():
            found += [
                child
                for child in path.rglob("*")
                if child.is_file()
                and child.suffix in suffixes
                and "__pycache__" not in child.parts
                and "node_modules" not in child.parts
            ]
    return sorted(found)


def _relative(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def validate_repo(root: Path = REPO_ROOT) -> list[Violation]:
    """Every violation of the three rules in the repository at ``root``."""
    found: list[Violation] = []
    python_generated = root / PYTHON_GENERATED
    if not python_generated.is_dir():
        found.append(Violation(PYTHON_GENERATED.as_posix(), "<package>", "missing", "not found"))
    else:
        files = {
            _relative(python_generated, path): path.read_bytes()
            for path in _files(root, [PYTHON_GENERATED], (".py",))
        }
        found += [
            dataclasses.replace(violation, path=f"{PYTHON_GENERATED.as_posix()}/{violation.path}")
            for violation in validate_python_sdk_files(files)
        ]
    for path in _files(root, [TYPESCRIPT_GENERATED], (".ts",)):
        found += validate_typescript_source(_relative(root, path), path.read_text("utf-8"))
    for module in PUBLIC_EXPORT_MODULES:
        path = root / module
        if not path.is_file():
            found.append(Violation(module.as_posix(), "<module>", "missing", "not found"))
            continue
        found += validate_exports(module.as_posix(), path.read_text("utf-8"))
    for path in _files(root, PYTHON_ISOLATED_SOURCES, (".py",)):
        found += validate_python_isolation(_relative(root, path), path.read_text("utf-8"))
    for path in _files(root, TYPESCRIPT_ISOLATED_SOURCES, (".ts", ".mts", ".mjs", ".js")):
        found += validate_typescript_isolation(_relative(root, path), path.read_text("utf-8"))
    return sorted(found)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check",
        action="store_true",
        help="check the repository and exit 1 on any violation (the default)",
    )
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    violations = validate_repo(args.repo_root)
    if violations:
        lines = [
            f"validate_sdk: {len(violations)} SDK codegen violation(s):",
            *(f"  - {violation}" for violation in violations),
        ]
        sys.stderr.write("\n".join(lines) + "\n")
        return 1
    sys.stdout.write(
        "validate_sdk: generated SDK names, public exports, and legacy client isolation are clean\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

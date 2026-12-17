"""Find the module paths plugins name without importing them, for plugin diagnostics.

Module paths are resolved the way the task catalog resolves them: only the top-level package
goes through ``importlib.util.find_spec``, and the rest of the dotted name is looked up on the
file system and in zip archives, so no plugin module is executed. A package that a custom,
non-file-system importer serves is assumed to hold its submodules.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import keyword
import zipfile
import zipimport
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

from qdash.common.plugins.errors import describe_error

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

_MODULE_SUFFIXES: Final = tuple(importlib.machinery.all_suffixes())
"""Source, bytecode, and extension suffixes of a module or a package's ``__init__``."""

_ZIP_SUFFIXES: Final = (".py", ".pyc")
"""Suffixes ``zipimport`` loads; it cannot load extension modules."""

_FILE_LOADERS: Final = (
    importlib.machinery.SourceFileLoader,
    importlib.machinery.SourcelessFileLoader,
    importlib.machinery.ExtensionFileLoader,
    importlib.machinery.NamespaceLoader,
)


@dataclass(frozen=True)
class _ModuleRef:
    """A module path a plugin names: a ``"<module>:<attribute>"`` reference or a module.

    ``plugin_id`` is the plugin that names it, or ``None`` for ``plugins.yaml``.
    """

    value: str
    source: str
    kind: Literal["reference", "module"]
    plugin_id: str | None = None


@dataclass(frozen=True)
class _ModuleProblem:
    """A module reference that is malformed, missing, or could not be checked.

    ``code`` is the diagnostic code; ``module`` is the missing module for
    ``module_not_found`` and empty otherwise.
    """

    code: Literal["invalid_reference", "module_check_error", "module_not_found"]
    message: str
    ref: _ModuleRef
    module: str = ""


def is_dotted_identifier(path: object) -> bool:
    """Whether ``path`` is a dotted module path, such as ``"my_lab.tasks"``.

    Takes any object so plugin-supplied values that are not strings are rejected
    instead of raising.
    """
    if not isinstance(path, str):
        return False
    return bool(path) and all(
        part.isidentifier() and not keyword.iskeyword(part) for part in path.split(".")
    )


def _referenced_module(ref: _ModuleRef) -> str | None:
    """Return the module ``ref`` names, or ``None`` when ``ref`` is malformed for its kind."""
    if ref.kind == "module":
        return ref.value if is_dotted_identifier(ref.value) else None
    module, sep, attribute = ref.value.partition(":")
    if not sep or not is_dotted_identifier(module) or not is_dotted_identifier(attribute):
        return None
    return module


class _Unknown(Exception):
    """A search location is served by a custom importer, so nothing is decided."""


_Kind = Literal["package", "module", "namespace", "missing"]


@dataclass(frozen=True)
class _ZipIndex:
    """The entries of one zip archive, read once per diagnostics run."""

    files: frozenset[str]
    directories: frozenset[str]


class _ModuleResolver:
    """Find module paths without importing them, caching each zip archive's listing."""

    def __init__(self) -> None:
        self._zip_indexes: dict[Path, _ZipIndex | None] = {}

    def is_resolvable(self, module: str) -> bool:
        """Whether ``module`` can be found, importing at most its top-level package's finder.

        Submodules are looked up in the package's directories and zip archives. A package a
        custom, non-file-system importer serves is assumed to hold its submodules.

        Raises:
            Exception: ``importlib.util.find_spec`` failed in an unexpected way.
        """
        top_level, *rest = module.split(".")
        try:
            spec = importlib.util.find_spec(top_level)
        except (ImportError, ValueError):
            return False
        if spec is None:
            return False
        if not rest:
            return True
        if spec.submodule_search_locations is None:
            return False
        on_file_system = isinstance(spec.loader, (*_FILE_LOADERS, zipimport.zipimporter))
        locations = [str(location) for location in spec.submodule_search_locations]
        try:
            for depth, part in enumerate(rest):
                child = self._child(locations, part, on_file_system=on_file_system)
                if child is False:
                    return False
                if child is True:
                    return depth == len(rest) - 1
                locations = child
        except (_Unknown, OSError, zipfile.BadZipFile):
            return True
        return True

    def _child(self, locations: list[str], part: str, *, on_file_system: bool) -> list[str] | bool:
        """Resolve submodule ``part`` across a package's locations, as the path finder does.

        Returns the search locations of a package, ``True`` for a plain module, and ``False``
        when no location holds ``part``.

        Raises:
            _Unknown: A location is neither a directory nor inside a zip archive, and the
                package is not served from the file system.
        """
        portions: list[str] = []
        for location in locations:
            base = Path(location)
            if base.is_dir():
                kind = _kind_in_directory(base, part)
            else:
                kind = self._kind_in_zip(location, part, on_file_system=on_file_system)
            child = f"{location}/{part}"
            if kind == "package":
                return [child]
            if kind == "module":
                return True
            if kind == "namespace":
                portions.append(child)
        return portions or False

    def _kind_in_zip(self, location: str, part: str, *, on_file_system: bool) -> _Kind:
        found = self._zip_index(location)
        if found is None:
            # A file-system location that does not exist holds nothing.
            if on_file_system:
                return "missing"
            raise _Unknown(location)
        index, inner = found
        prefix = f"{inner}/{part}" if inner else part
        if any(f"{prefix}/__init__{suffix}" in index.files for suffix in _ZIP_SUFFIXES):
            return "package"
        if any(f"{prefix}{suffix}" in index.files for suffix in _ZIP_SUFFIXES):
            return "module"
        if prefix in index.directories:
            return "namespace"
        return "missing"

    def _zip_index(self, location: str) -> tuple[_ZipIndex, str] | None:
        """Return the listing of the zip archive holding ``location`` and the path inside it."""
        path = Path(location)
        for archive in (path, *path.parents):
            if not archive.is_file():
                continue
            if archive not in self._zip_indexes:
                self._zip_indexes[archive] = _read_zip_index(archive)
            index = self._zip_indexes[archive]
            if index is None:
                return None
            inner = path.relative_to(archive).as_posix()
            return index, "" if inner == "." else inner
        return None


def _read_zip_index(archive: Path) -> _ZipIndex | None:
    if not zipfile.is_zipfile(archive):
        return None
    with zipfile.ZipFile(archive) as opened:
        names = opened.namelist()
    # Only an explicit directory entry makes a namespace portion, as zipimport requires.
    directories = frozenset(name.rstrip("/") for name in names if name.endswith("/"))
    return _ZipIndex(files=frozenset(names), directories=directories)


def _kind_in_directory(base: Path, part: str) -> _Kind:
    directory = base / part
    if any((directory / f"__init__{suffix}").is_file() for suffix in _MODULE_SUFFIXES):
        return "package"
    if any((base / f"{part}{suffix}").is_file() for suffix in _MODULE_SUFFIXES):
        return "module"
    if directory.is_dir():
        return "namespace"
    return "missing"


def _check_modules(refs: Iterable[_ModuleRef]) -> Iterator[_ModuleProblem]:
    """Yield a problem for each reference that is malformed or names a module not found."""
    resolver = _ModuleResolver()
    for ref in refs:
        module = _referenced_module(ref)
        if module is None:
            expected = (
                "'<module.path>:<attribute>'" if ref.kind == "reference" else "a dotted module path"
            )
            message = f"{ref.source} names {ref.value!r}, which is not {expected}"
            yield _ModuleProblem("invalid_reference", message, ref)
            continue
        try:
            resolvable = resolver.is_resolvable(module)
        except Exception as error:
            message = (
                f"Module {module!r} named by {ref.source} cannot be checked: "
                f"{describe_error(error)}"
            )
            yield _ModuleProblem("module_check_error", message, ref)
            continue
        if not resolvable:
            message = f"Module {module!r} named by {ref.source} cannot be found"
            yield _ModuleProblem("module_not_found", message, ref, module)

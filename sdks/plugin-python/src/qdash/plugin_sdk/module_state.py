"""Undo what a failed import or ``on_tasks_loaded`` hook changed in the task modules.

Task modules stay in the import cache after a failure, so a task class that a module or hook
added to one of them before it raised would count as that module's own.

This module is internal to QDash and not part of the plugin contract.
"""

from __future__ import annotations

import sys
from contextlib import contextmanager
from types import ModuleType
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from collections.abc import Collection, Generator

_Contents = list[tuple[Any, Any]]

# What the import system keeps in a module; every other attribute may hold a plugin's tasks.
_IMPORT_ATTRIBUTES: Final = frozenset(
    {
        "__annotations__",
        "__builtins__",
        "__cached__",
        "__dict__",
        "__doc__",
        "__file__",
        "__loader__",
        "__name__",
        "__package__",
        "__path__",
        "__spec__",
    }
)


def is_within(module: str, package: str) -> bool:
    """Whether ``module`` is ``package`` or one of its submodules, by name."""
    return module == package or module.startswith(f"{package}.")


@contextmanager
def module_state_restored_on_error(
    packages: Collection[str], *, also_restored: Collection[str] = ()
) -> Generator[None]:
    """Restore the modules of ``packages`` and ``also_restored`` when the block raises.

    Restores the module attributes and the contents of the lists, dicts, and sets they hold,
    nested ones included, and forgets the modules of ``packages`` first imported inside the
    block. Changes to other objects, such as attributes of a class, stay.
    """
    modules_before = set(sys.modules)
    loaded: list[tuple[str, object]] = [*sys.modules.items()]
    namespaces = [
        (module, dict(vars(module)))
        for name, module in loaded
        if isinstance(module, ModuleType) and _is_covered(name, [*packages, *also_restored])
    ]
    contents: _Contents = []
    seen: set[int] = set()
    for _, namespace in namespaces:
        for name, value in namespace.items():
            if name not in _IMPORT_ATTRIBUTES:
                _save_contents(value, contents, seen)
    try:
        yield
    except BaseException:
        for name in set(sys.modules) - modules_before:
            if _is_covered(name, packages):
                sys.modules.pop(name, None)
        for module, namespace in namespaces:
            current = vars(module)
            for name in current.keys() - namespace.keys():
                del current[name]
            current.update(namespace)
        for container, saved in contents:
            container.clear()
            if isinstance(container, list):
                container.extend(saved)
            else:
                container.update(saved)
        raise


def _is_covered(name: str, packages: Collection[str]) -> bool:
    return any(is_within(name, package) for package in packages)


def _save_contents(value: object, contents: _Contents, seen: set[int]) -> None:
    """Append ``(container, shallow copy)`` for each container reachable through containers."""
    # A module may hold ``sys.modules`` itself, which other threads change.
    if id(value) in seen or value is sys.modules:
        return
    if isinstance(value, dict):
        children = list(value.values())
        contents.append((value, dict(value)))
    elif isinstance(value, (list, tuple, set)):
        children = list(value)
        if not isinstance(value, tuple):
            contents.append((value, children))
    else:
        return
    seen.add(id(value))
    for child in children:
        _save_contents(child, contents, seen)

#!/usr/bin/env python3
"""Generate a new QDash backend plugin package that targets plugin SDK 1.3.0.

The generated package passes the SDK conformance kit, Ruff, and ty as generated, and runs
offline against an in-memory mock controller::

    mise run scaffold-plugin -- --name my-lab --output ../qdash-my-lab
    python scripts/scaffold_plugin.py --name my-lab --output ../qdash-my-lab

``--name`` is the plugin's slug, such as ``my-lab`` or ``qdash-my-lab``. It names the
distribution (``qdash-my-lab``), the import package (``qdash_my_lab``), the plugin id
(``my-lab``), the backend (``my_lab``, unless ``--backend-name`` overrides it), and the class
prefix (``MyLab``). ``--with-calibration-note`` adds a ``CalibrationNoteCapability`` to the
backend, as the Qubex backend has; the other backends that ship with QDash have none. The
output is deterministic: the same arguments always write the same bytes. The script uses only
the Python standard library.

The generated files are rendered from the ``*.tmpl`` files under ``scripts/plugin_template/``,
which mirror the output tree. A template replaces each ``{{token}}`` with a name of the plugin,
in its path as well as its text, and keeps the lines between a ``{{#flag}}`` line and its
``{{/flag}}`` line only when the flag is set, or between ``{{^flag}}`` and ``{{/flag}}`` only
when it is not.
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
    from collections.abc import Mapping, Sequence

SDK_API_VERSION: Final = "1.3.0"
TEMPLATE_DIR: Final = Path(__file__).resolve().parent / "plugin_template"
_TEMPLATE_SUFFIX: Final = ".tmpl"
_SECTION: Final = re.compile(r"\{\{([#^/])([a-z_]+)\}\}")
CALIBRATION_NOTE_FLAG: Final = "calibration_note"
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


def render_sections(text: str, flags: Mapping[str, bool]) -> str:
    """Keep or drop the ``{{#flag}}`` and ``{{^flag}}`` sections of ``text`` by ``flags``.

    A section marker stands alone on its line, and the marker lines are always dropped.

    Raises:
        ValueError: If a marker names an unknown flag or the sections are unbalanced.
    """
    kept: list[str] = []
    # Whether each open section keeps its lines, and the flag that closes it.
    open_sections: list[tuple[str, bool]] = []
    for line in text.splitlines(keepends=True):
        marker = _SECTION.fullmatch(line.strip())
        if marker is None:
            if all(keep for _, keep in open_sections):
                kept.append(line)
            continue
        kind, flag = marker.groups()
        if flag not in flags:
            raise ValueError(f"Unknown template flag {flag!r}")
        if kind != "/":
            open_sections.append((flag, flags[flag] == (kind == "#")))
        elif not open_sections or open_sections.pop()[0] != flag:
            raise ValueError(f"Unbalanced template section {flag!r}")
    if open_sections:
        raise ValueError(f"Unclosed template section {open_sections[-1][0]!r}")
    return "".join(kept)


def render_files(names: PluginNames, *, with_calibration_note: bool = False) -> dict[str, str]:
    """Return the generated files, keyed by their POSIX path relative to the output.

    ``with_calibration_note`` adds the backend's ``CalibrationNoteCapability`` and its test.
    """
    replacements = {
        "{{dist}}": names.distribution,
        "{{pkg}}": names.package,
        "{{plugin_id}}": names.plugin_id,
        "{{backend}}": names.backend_name,
        "{{cls}}": names.class_prefix,
        "{{vendor}}": names.vendor,
        "{{sdk_api_version}}": SDK_API_VERSION,
    }
    flags = {CALIBRATION_NOTE_FLAG: with_calibration_note}
    files: dict[str, str] = {}
    for template in sorted(TEMPLATE_DIR.rglob(f"*{_TEMPLATE_SUFFIX}")):
        path = template.relative_to(TEMPLATE_DIR).as_posix().removesuffix(_TEMPLATE_SUFFIX)
        content = render_sections(template.read_text(encoding="utf-8"), flags)
        for token, value in replacements.items():
            path = path.replace(token, value)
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
    with_calibration_note: bool = False,
) -> list[Path]:
    """Write a new plugin package to ``output`` and return the files written.

    ``with_calibration_note`` adds the backend's ``CalibrationNoteCapability`` and its test.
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
    files = render_files(names, with_calibration_note=with_calibration_note)
    for relative, content in files.items():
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
    parser.add_argument(
        "--with-calibration-note",
        action="store_true",
        help="Give the backend a CalibrationNoteCapability that saves a per-execution note",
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
            with_calibration_note=args.with_calibration_note,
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


if __name__ == "__main__":
    sys.exit(main())

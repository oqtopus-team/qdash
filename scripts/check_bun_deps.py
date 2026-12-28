#!/usr/bin/env python3
"""Report Bun packages in node_modules that differ from the versions in the committed lockfile.

`scripts/ci.sh check` runs this after a failure so that a stale install, rather than the change
under test, is named as the likely cause. Stdlib only and strictly read-only: it never runs Bun
and never writes to the tree.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SAMPLE_LIMIT = 5
# Optional and peer dependencies may be absent from a correct install, so only these count.
REQUIRED_SECTIONS = ("dependencies", "devDependencies")
# Reported for a package.json that exists but yields no version, unlike a missing one.
UNREADABLE = "unreadable"


@dataclass(frozen=True)
class Scope:
    label: str
    lockfile: str
    sync_args: str


@dataclass(frozen=True)
class Mismatch:
    workspace: str
    package: str
    installed: str | None
    expected: str

    def describe(self) -> str:
        installed = self.installed or "missing"
        return f"{self.workspace}: {self.package} (installed {installed}, lockfile {self.expected})"


# The UI, runtime, pi packages, TypeScript client, and SDK are all members of this workspace.
SCOPES = (Scope("root workspace", "bun.lock", "bun install --frozen-lockfile"),)


def _block_comment_end(text: str, start: int) -> int:
    end = text.find("*/", start + 2)
    if end == -1:
        raise ValueError("unterminated block comment")
    return end + 2


def strip_jsonc(text: str) -> str:
    """Drop comments and trailing commas, leaving string literals untouched."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            start = i
            i += 1
            while i < n and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
            i += 1
            out.append(text[start:i])
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end == -1 else end
        elif text.startswith("/*", i):
            i = _block_comment_end(text, i)
            # A space keeps `1/* c */2` two tokens, so json.loads rejects it.
            out.append(" ")
        elif ch == ",":
            j = i + 1
            # A comma is trailing when only whitespace and comments precede the closer.
            while j < n:
                if text[j].isspace():
                    j += 1
                elif text.startswith("//", j):
                    end = text.find("\n", j)
                    j = n if end == -1 else end
                elif text.startswith("/*", j):
                    j = _block_comment_end(text, j)
                else:
                    break
            if j >= n or text[j] not in "}]":
                out.append(ch)
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def load_lockfile(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(strip_jsonc(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _locked_version(packages: dict[str, Any], ws_name: str | None, dep: str) -> str | None:
    entry = packages.get(f"{ws_name}/{dep}") if ws_name is not None else None
    if entry is None:
        entry = packages.get(dep)
    if not isinstance(entry, list) or not entry or not isinstance(entry[0], str):
        return None
    ident = entry[0]
    at = ident.rfind("@")
    version = ident[at + 1 :] if at > 0 else ""
    # Git, file, and tarball specs carry no plain version after the name.
    if not version or ":" in version or "/" in version:
        return None
    return version


def _installed_version(project_root: Path, ws_dir: Path, dep: str) -> str | None:
    cur = ws_dir
    while True:
        manifest = cur / "node_modules" / dep / "package.json"
        if manifest.is_file():
            try:
                version = json.loads(manifest.read_text(encoding="utf-8")).get("version")
            except (OSError, UnicodeDecodeError, ValueError, AttributeError):
                return UNREADABLE
            return version if isinstance(version, str) else UNREADABLE
        if cur == project_root or cur.parent == cur:
            return None
        cur = cur.parent


def find_mismatches(project_root: Path, lock: dict[str, Any], prefix: str = "") -> list[Mismatch]:
    """Compare required dependencies with node_modules; ``prefix`` labels the lockfile's dir."""
    workspaces = lock.get("workspaces")
    packages = lock.get("packages")
    if not isinstance(workspaces, dict) or not isinstance(packages, dict):
        return []
    found: list[Mismatch] = []
    for ws_rel, ws_info in workspaces.items():
        if not isinstance(ws_info, dict):
            continue
        ws_name = ws_info.get("name")
        ws_dir = project_root / ws_rel if ws_rel else project_root
        # A package listed in both sections is installed once, so it is checked once.
        seen: set[str] = set()
        for section in REQUIRED_SECTIONS:
            deps = ws_info.get(section)
            if not isinstance(deps, dict):
                continue
            for dep, spec in deps.items():
                if dep in seen or (isinstance(spec, str) and spec.startswith("workspace:")):
                    continue
                seen.add(dep)
                expected = _locked_version(
                    packages, ws_name if isinstance(ws_name, str) else None, dep
                )
                if expected is None:
                    continue
                installed = _installed_version(project_root, ws_dir, dep)
                if installed != expected:
                    label = "/".join(part for part in (prefix, ws_rel) if part) or "."
                    found.append(Mismatch(label, dep, installed, expected))
    return found


def check_scopes(root: Path) -> list[tuple[Scope, list[Mismatch]]]:
    results: list[tuple[Scope, list[Mismatch]]] = []
    for scope in SCOPES:
        lockfile = root / scope.lockfile
        lock = load_lockfile(lockfile)
        if lock is None:
            continue
        prefix = Path(scope.lockfile).parent.as_posix()
        mismatches = find_mismatches(lockfile.parent, lock, "" if prefix == "." else prefix)
        if mismatches:
            results.append((scope, mismatches))
    return results


def format_guidance(stale: list[tuple[Scope, list[Mismatch]]], in_devcontainer: bool) -> str:
    prefix = "" if in_devcontainer else "mise exec -- "
    check = "./scripts/ci.sh check" if in_devcontainer else "mise run check"
    lines = ["Installed Bun dependencies differ from the committed lockfile:"]
    for scope, mismatches in stale:
        lines.append(f"  {scope.label} ({scope.lockfile}):")
        lines.extend(f"    {m.describe()}" for m in mismatches[:SAMPLE_LIMIT])
        if len(mismatches) > SAMPLE_LIMIT:
            lines.append(f"    ... and {len(mismatches) - SAMPLE_LIMIT} more")
    lines.append("Sync them with the lockfile, then rerun the check:")
    lines.extend(f"  {prefix}{scope.sync_args}" for scope, _ in stale)
    lines.append(f"  {check}")
    if not in_devcontainer:
        lines.append(
            "Inside the DevContainer, drop the 'mise exec --' prefix and run "
            "'./scripts/ci.sh check'."
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="repository root (default: the parent of scripts/)",
    )
    parser.add_argument(
        "--hint-only",
        action="store_true",
        help="print guidance when dependencies are stale but always exit 0",
    )
    args = parser.parse_args(argv)

    stale = check_scopes(args.root.resolve())
    if not stale:
        return 0
    in_devcontainer = os.environ.get("QDASH_DEV_HOST") == "devcontainer"
    print(format_guidance(stale, in_devcontainer), file=sys.stderr)
    return 0 if args.hint_only else 1


if __name__ == "__main__":
    sys.exit(main())

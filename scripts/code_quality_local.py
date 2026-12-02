#!/usr/bin/env python3
"""Run the GitHub Code Quality CodeQL suites locally and summarize the findings.

The databases are built from a copy of the files Git would see (tracked plus untracked,
non-ignored files), so local virtualenvs, node_modules, and build output are not analyzed,
matching what GitHub checks out. Results go to .cache/codeql/ (ignored by .gitignore).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

LANGUAGES = {
    "python": ("python", "codeql/python-queries:codeql-suites/python-code-quality{suffix}.qls"),
    "javascript": (
        "javascript-typescript",
        "codeql/javascript-queries:codeql-suites/javascript-code-quality{suffix}.qls",
    ),
}

# Generated code must not be hand-edited (see AGENTS.md), so its findings are not actionable.
GENERATED_PREFIXES = (
    "ui/src/client/",
    "ui/src/schemas/",
    "clients/typescript/src/generated/",
    "sdks/python/src/qdash/sdk/_generated/",
    "sdks/typescript/src/_generated/",
    "docs/oas/openapi.json",
)

HINT = "Run via: nix develop .#codeql -c task code-quality-local"


def run(cmd: list[str]) -> None:
    print("+ " + " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)  # noqa: S603


def _is_contained(repo_root: Path, resolved_root: Path, rel: str) -> bool:
    """Reject paths that are, or pass through, a symlink, or resolve outside the repository."""
    current = repo_root
    for part in Path(rel).parts:
        current = current / part
        if current.is_symlink():
            return False
    return current.resolve().is_relative_to(resolved_root)


def snapshot_source(repo_root: Path, dest: Path) -> int:
    """Copy the files Git would check out (including local edits) into dest."""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],  # noqa: S607
        cwd=repo_root,
        check=True,
        capture_output=True,
    ).stdout.split(b"\0")
    resolved_root = repo_root.resolve()
    count = 0
    for raw in listed:
        if not raw:
            continue
        rel = os.fsdecode(raw)
        src = repo_root / rel
        # Skip deleted-but-tracked files and submodule directories.
        if not src.is_file() or not _is_contained(repo_root, resolved_root, rel):
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        count += 1
    return count


def summarize(sarif_path: Path, show_generated: bool) -> tuple[int, int]:
    data = json.loads(sarif_path.read_text())
    by_rule: dict[str, list[tuple[str, int, str]]] = defaultdict(list)
    generated = 0
    for run_ in data.get("runs", []):
        for result in run_.get("results", []):
            rule = result.get("ruleId") or result.get("rule", {}).get("id", "?")
            # A result may lack a location (for example, a database-wide diagnostic).
            locations = result.get("locations") or [{}]
            loc = locations[0].get("physicalLocation") or {}
            uri = (loc.get("artifactLocation") or {}).get("uri", "?")
            line = (loc.get("region") or {}).get("startLine", 0)
            message = " ".join(result.get("message", {}).get("text", "").split())
            if uri.startswith(GENERATED_PREFIXES):
                generated += 1
                if not show_generated:
                    continue
            by_rule[rule].append((uri, line, message))

    total = sum(len(v) for v in by_rule.values())
    for rule in sorted(by_rule, key=lambda r: (-len(by_rule[r]), r)):
        items = sorted(by_rule[rule])
        print(f"\n{rule} ({len(items)})")
        for uri, line, message in items:
            shown = message if len(message) <= 160 else message[:157] + "..."
            print(f"  {uri}:{line}  {shown}")
    return total, generated


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--languages",
        default="python,javascript",
        help="Comma-separated subset of: python, javascript (default: both)",
    )
    parser.add_argument(
        "--extended",
        action="store_true",
        help="Use the *-code-quality-extended suites instead of the GitHub default",
    )
    parser.add_argument(
        "--show-generated", action="store_true", help="Also list findings in generated code"
    )
    parser.add_argument("--threads", default="0", help="CodeQL --threads (0 = one per core)")
    args = parser.parse_args()

    languages = [lang.strip() for lang in args.languages.split(",") if lang.strip()]
    unknown = [lang for lang in languages if lang not in LANGUAGES]
    if unknown or not languages:
        parser.error(f"unknown language(s): {', '.join(unknown) or '(none)'}")

    codeql = shutil.which("codeql")
    if codeql is None:
        print(f"codeql is not on PATH. {HINT}", file=sys.stderr)
        return 1

    repo_root = Path(
        subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )
    work = repo_root / ".cache" / "codeql"
    source = work / "src"
    results_dir = work / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    (work / "db").mkdir(parents=True, exist_ok=True)

    started = time.monotonic()
    copied = snapshot_source(repo_root, source)
    print(f"Copied {copied} files to {source.relative_to(repo_root)}", flush=True)

    suffix = "-extended" if args.extended else ""
    summary: list[tuple[str, int, int, float]] = []
    for lang in languages:
        codeql_lang, suite = LANGUAGES[lang]
        lang_started = time.monotonic()
        db = work / "db" / lang
        sarif = results_dir / f"{lang}.sarif"
        run(
            [
                codeql,
                "database",
                "create",
                str(db),
                f"--language={codeql_lang}",
                "--build-mode=none",
                f"--source-root={source}",
                f"--threads={args.threads}",
                "--overwrite",
            ]
        )
        run(
            [
                codeql,
                "database",
                "analyze",
                str(db),
                suite.format(suffix=suffix),
                "--format=sarif-latest",
                f"--output={sarif}",
                f"--sarif-category=/language:{lang}",
                f"--threads={args.threads}",
            ]
        )
        print(f"\n=== {lang}: {sarif.relative_to(repo_root)} ===")
        total, generated = summarize(sarif, args.show_generated)
        summary.append((lang, total, generated, time.monotonic() - lang_started))

    print("\n=== Summary ===")
    for lang, total, generated, elapsed in summary:
        skipped = "" if args.show_generated else f", {generated} in generated code hidden"
        print(f"{lang}: {total} findings{skipped} ({elapsed:.0f}s)")
    print(f"Total time: {time.monotonic() - started:.0f}s")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as exc:
        print(f"Command failed with exit status {exc.returncode}", file=sys.stderr)
        sys.exit(exc.returncode)

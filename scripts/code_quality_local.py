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
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import quote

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

LOCAL_COMMAND = "python3 scripts/code_quality_local.py"
HINT = (
    "Install the GitHub CodeQL CLI bundle "
    "(codeql-bundle-* from https://github.com/github/codeql-action/releases), put its codeql "
    f"directory on PATH, and run: {LOCAL_COMMAND}"
)

# High-volume rules whose findings are mostly intentional in this codebase (re-exports,
# docstring-style expressions, module-level constants read by other tools). The weekly report
# counts them separately so the actionable list stays short.
NOISY_RULES = frozenset(
    {"py/ineffectual-statement", "py/unused-import", "py/unused-global-variable"}
)
SEVERITY_ORDER = {"error": 0, "warning": 1, "note": 2, "none": 3}
MESSAGE_LIMIT = 160
# GitHub rejects issue bodies over 65,536 characters; stay well below it.
MAX_ISSUE_BODY_CHARS = 55_000
_MORE_LINE_RESERVE = 40
REPORT_MARKER = "<!-- code-quality-weekly-report -->"
TRUNCATION_NOTE = (
    "> [!NOTE]\n> The finding list was truncated to fit the issue size limit. "
    "Download the SARIF artifact from the workflow run or run the local command for the "
    "full list.\n"
)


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


@dataclass(frozen=True)
class Finding:
    rule: str
    level: str
    uri: str
    line: int
    message: str


def _rule_metadata(run_: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """Map rule id to (default level, short description) from the driver and its extensions."""
    tool = run_.get("tool") or {}
    components = [tool.get("driver") or {}, *(tool.get("extensions") or [])]
    metadata: dict[str, tuple[str, str]] = {}
    for component in components:
        for rule in component.get("rules") or []:
            rule_id = rule.get("id")
            if not rule_id:
                continue
            level = (rule.get("defaultConfiguration") or {}).get("level", "warning")
            description = (rule.get("shortDescription") or {}).get("text", "")
            metadata[rule_id] = (level, " ".join(description.split()))
    return metadata


def load_findings(sarif_path: Path) -> tuple[list[Finding], dict[str, str]]:
    """Return every result in a SARIF file and the short description of each rule seen."""
    data = json.loads(sarif_path.read_text())
    findings: list[Finding] = []
    descriptions: dict[str, str] = {}
    for run_ in data.get("runs") or []:
        metadata = _rule_metadata(run_)
        for result in run_.get("results") or []:
            rule = result.get("ruleId") or (result.get("rule") or {}).get("id") or "?"
            default_level, description = metadata.get(rule, ("warning", ""))
            if description:
                descriptions.setdefault(rule, description)
            # A result may lack a location (for example, a database-wide diagnostic).
            locations = result.get("locations") or [{}]
            loc = locations[0].get("physicalLocation") or {}
            uri = (loc.get("artifactLocation") or {}).get("uri", "?")
            line = (loc.get("region") or {}).get("startLine", 0)
            message = " ".join((result.get("message") or {}).get("text", "").split())
            level = result.get("level") or default_level
            findings.append(Finding(rule, level, uri, line, message))
    return findings, descriptions


def is_generated(uri: str) -> bool:
    return uri.startswith(GENERATED_PREFIXES)


def summarize(sarif_path: Path, show_generated: bool) -> tuple[int, int]:
    findings, _ = load_findings(sarif_path)
    by_rule: dict[str, list[tuple[str, int, str]]] = defaultdict(list)
    generated = 0
    for finding in findings:
        if is_generated(finding.uri):
            generated += 1
            if not show_generated:
                continue
        by_rule[finding.rule].append((finding.uri, finding.line, finding.message))

    total = sum(len(v) for v in by_rule.values())
    for rule in sorted(by_rule, key=lambda r: (-len(by_rule[r]), r)):
        items = sorted(by_rule[rule])
        print(f"\n{rule} ({len(items)})")
        for uri, line, message in items:
            print(f"  {uri}:{line}  {_clip(message)}")
    return total, generated


def _clip(text: str) -> str:
    return text if len(text) <= MESSAGE_LIMIT else text[: MESSAGE_LIMIT - 3] + "..."


@dataclass(frozen=True)
class ReportContext:
    """Where the analyzed commit and workflow run live, for links in the issue body."""

    sha: str = ""
    server_url: str = ""
    repository: str = ""
    run_id: str = ""

    @classmethod
    def from_env(cls) -> ReportContext:
        return cls(
            sha=os.environ.get("GITHUB_SHA", ""),
            server_url=os.environ.get("GITHUB_SERVER_URL", ""),
            repository=os.environ.get("GITHUB_REPOSITORY", ""),
            run_id=os.environ.get("GITHUB_RUN_ID", ""),
        )

    @property
    def repo_url(self) -> str:
        if not (self.server_url and self.repository):
            return ""
        return f"{self.server_url.rstrip('/')}/{self.repository}"

    def run_url(self) -> str:
        return (
            f"{self.repo_url}/actions/runs/{self.run_id}" if self.repo_url and self.run_id else ""
        )

    def blob_url(self, uri: str, line: int) -> str:
        if not (self.repo_url and self.sha) or uri == "?":
            return ""
        anchor = f"#L{line}" if line > 0 else ""
        return f"{self.repo_url}/blob/{self.sha}/{quote(uri)}{anchor}"


@dataclass
class Report:
    actionable: list[Finding] = field(default_factory=list)
    noisy: list[Finding] = field(default_factory=list)
    generated: int = 0
    descriptions: dict[str, str] = field(default_factory=dict)
    sarif_files: list[str] = field(default_factory=list)


def build_report(sarif_dir: Path) -> Report:
    """Classify every result under sarif_dir as actionable, noisy, or generated code."""
    report = Report()
    for sarif_path in sorted(sarif_dir.rglob("*.sarif")):
        report.sarif_files.append(sarif_path.relative_to(sarif_dir).as_posix())
        findings, descriptions = load_findings(sarif_path)
        for rule, description in descriptions.items():
            report.descriptions.setdefault(rule, description)
        for finding in findings:
            if is_generated(finding.uri):
                report.generated += 1
            elif finding.rule in NOISY_RULES:
                report.noisy.append(finding)
            else:
                report.actionable.append(finding)
    return report


def _code(text: str) -> str:
    """Render untrusted text inertly: a code span cannot carry markup, links, or mentions."""
    return "`" + text.replace("`", "'") + "`"


def _table_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _by_rule(findings: list[Finding]) -> dict[str, list[Finding]]:
    grouped: dict[str, list[Finding]] = defaultdict(list)
    for finding in findings:
        grouped[finding.rule].append(finding)
    return grouped


def _rule_order(grouped: dict[str, list[Finding]]) -> list[str]:
    def key(rule: str) -> tuple[int, int, str]:
        rank = min(SEVERITY_ORDER.get(f.level, len(SEVERITY_ORDER)) for f in grouped[rule])
        return (rank, -len(grouped[rule]), rule)

    return sorted(grouped, key=key)


def render_markdown_report(
    report: Report, context: ReportContext, max_chars: int = MAX_ISSUE_BODY_CHARS
) -> str:
    """Render the issue body, keeping it under max_chars by trimming per-finding detail."""
    actionable = _by_rule(report.actionable)
    count = len(report.actionable)
    commit = context.sha[:12] or "unknown"
    commit_ref = (
        f"[`{commit}`]({context.repo_url}/commit/{context.sha})"
        if context.repo_url and context.sha
        else f"`{commit}`"
    )

    head = [
        REPORT_MARKER,
        "## Weekly Code Quality report",
        "",
        f"The CodeQL `code-quality` suites found **{_plural(count, 'actionable finding')}** "
        f"on commit {commit_ref}.",
        "",
    ]
    if count:
        severities: dict[str, int] = defaultdict(int)
        for finding in report.actionable:
            severities[finding.level] += 1
        head += ["| Severity | Findings |", "| --- | ---: |"]
        for level in sorted(severities, key=lambda lv: SEVERITY_ORDER.get(lv, 99)):
            head.append(f"| {_table_cell(level)} | {severities[level]} |")
        head.append("")

    tail: list[str] = []
    noisy = _by_rule(report.noisy)
    if noisy:
        tail += [
            "### Known noisy rules",
            "",
            "<details>",
            f"<summary>{_plural(len(report.noisy), 'finding')} in "
            f"{_plural(len(noisy), 'rule')} that are not counted as actionable</summary>",
            "",
            "| Rule | Findings |",
            "| --- | ---: |",
        ]
        tail += [f"| `{rule}` | {len(noisy[rule])} |" for rule in sorted(noisy)]
        tail += ["", "</details>", ""]
    tail.append("---")
    tail.append("")
    if report.generated:
        tail.append(
            f"{_plural(report.generated, 'finding')} in generated code (for example `ui/src/client/`) "
            "are excluded because that code is regenerated, not edited."
        )
        tail.append("")
    run_url = context.run_url()
    if run_url:
        tail.append(f"Workflow run: {run_url}")
        tail.append("")
    tail.append(f"Reproduce locally: `{LOCAL_COMMAND}`")

    head_text = "\n".join(head) + "\n"
    tail_text = "\n" + "\n".join(tail) + "\n"
    budget = max_chars - len(head_text) - len(tail_text) - len(TRUNCATION_NOTE)
    middle: list[str] = []
    truncated = False

    def add(chunk: str) -> bool:
        nonlocal budget
        if len(chunk) > budget:
            return False
        middle.append(chunk)
        budget -= len(chunk)
        return True

    rules = _rule_order(actionable)
    if rules:
        add(
            "### Actionable findings by rule\n\n| Rule | Severity | Findings |\n| --- | --- | ---: |\n"
        )
        for rule in rules:
            items = actionable[rule]
            levels = sorted({f.level for f in items}, key=lambda lv: SEVERITY_ORDER.get(lv, 99))
            description = report.descriptions.get(rule, "")
            label = _table_cell(f"`{rule}`" + (f" {description}" if description else ""))
            row = f"| {label} | {_table_cell(', '.join(levels))} | {len(items)} |\n"
            if not add(row):
                truncated = True
                break
        add("\n")

    if not truncated:
        for rule in rules:
            items = sorted(actionable[rule], key=lambda f: (f.uri, f.line, f.message))
            opening = (
                f"<details>\n<summary><code>{escape(rule)}</code> ({len(items)})</summary>\n\n"
            )
            closing = "\n</details>\n\n"
            lines = [_finding_line(f, context) for f in items]
            # Reserve room for the closing tag and a "more" line so a cut block stays valid.
            reserved = len(closing) + _MORE_LINE_RESERVE
            if len(opening) + reserved + len(lines[0]) > budget:
                truncated = True
                break
            add(opening)
            budget -= reserved
            for i, line in enumerate(lines):
                if not add(line):
                    truncated = True
                    middle.append(f"- ... and {len(lines) - i} more\n")
                    break
            middle.append(closing)
            budget += _MORE_LINE_RESERVE
            if truncated:
                break

    note = TRUNCATION_NOTE if truncated else ""
    return head_text + "".join(middle) + note + tail_text


def _finding_line(finding: Finding, context: ReportContext) -> str:
    location = f"{finding.uri}:{finding.line}"
    url = context.blob_url(finding.uri, finding.line)
    where = f"[{_code(location)}]({url})" if url else _code(location)
    message = f" {_code(_clip(finding.message))}" if finding.message else ""
    return f"- {where}{message}\n"


def write_report(sarif_dir: Path, output: Path) -> int:
    """Write the issue body and return the actionable count, or -1 when no SARIF exists."""
    if not sarif_dir.is_dir():
        print(f"SARIF directory not found: {sarif_dir}", file=sys.stderr)
        return -1
    report = build_report(sarif_dir)
    if not report.sarif_files:
        print(f"No SARIF files under {sarif_dir}", file=sys.stderr)
        return -1
    output.write_text(render_markdown_report(report, ReportContext.from_env()))
    count = len(report.actionable)
    print(
        f"{count} actionable, {len(report.noisy)} noisy, {report.generated} generated "
        f"from {', '.join(report.sarif_files)}"
    )
    github_output = os.environ.get("GITHUB_OUTPUT")
    if github_output:
        with Path(github_output).open("a") as handle:
            handle.write(f"actionable={count}\n")
    return count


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
    parser.add_argument(
        "--report-from",
        type=Path,
        metavar="DIR",
        help="Skip analysis; render a Markdown issue report from the SARIF files under DIR",
    )
    parser.add_argument(
        "--report-output",
        type=Path,
        default=Path("code-quality-report.md"),
        metavar="PATH",
        help="Where --report-from writes the Markdown (default: code-quality-report.md)",
    )
    args = parser.parse_args()

    if args.report_from is not None:
        return 1 if write_report(args.report_from, args.report_output) < 0 else 0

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

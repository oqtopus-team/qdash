"""The weekly Code Quality issue body rendered from CodeQL SARIF output."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/code_quality_local.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("code_quality_local", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Dataclasses resolve string annotations through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cq = _load()

CONTEXT = cq.ReportContext(
    sha="0123456789abcdef0123456789abcdef01234567",
    server_url="https://github.com",
    repository="oqtopus-team/qdash",
    run_id="42",
)


def _result(
    rule: str, uri: str | None, line: int = 1, message: str = "msg", level: str | None = None
) -> dict[str, Any]:
    result: dict[str, Any] = {"ruleId": rule, "message": {"text": message}}
    if level is not None:
        result["level"] = level
    if uri is not None:
        result["locations"] = [
            {
                "physicalLocation": {
                    "artifactLocation": {"uri": uri},
                    "region": {"startLine": line},
                }
            }
        ]
    return result


def _write_sarif(
    path: Path, results: list[dict[str, Any]], rules: list[dict[str, Any]] | None = None
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sarif = {
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {"name": "CodeQL", "rules": []},
                    "extensions": [{"name": "codeql/python-queries", "rules": rules or []}],
                },
                "results": results,
            }
        ],
    }
    path.write_text(json.dumps(sarif))
    return path


def test_findings_are_split_into_actionable_noisy_and_generated(tmp_path: Path) -> None:
    _write_sarif(
        tmp_path / "python/python.sarif",
        [
            _result("py/unreachable-statement", "src/qdash/a.py", 3),
            _result("py/unused-import", "src/qdash/b.py", 1),
            _result("py/unused-local-variable", "sdks/python/src/qdash/sdk/_generated/c.py"),
        ],
        rules=[
            {
                "id": "py/unreachable-statement",
                "shortDescription": {"text": "Unreachable code"},
                "defaultConfiguration": {"level": "warning"},
            }
        ],
    )
    _write_sarif(
        tmp_path / "javascript/javascript.sarif",
        [
            _result("js/unused-local-variable", "ui/src/app/page.tsx", 9, level="note"),
            _result("js/useless-assignment", "ui/src/client/api.ts"),
        ],
    )

    report = cq.build_report(tmp_path)

    assert [(f.rule, f.uri) for f in report.actionable] == [
        ("js/unused-local-variable", "ui/src/app/page.tsx"),
        ("py/unreachable-statement", "src/qdash/a.py"),
    ]
    assert [f.rule for f in report.noisy] == ["py/unused-import"]
    assert report.generated == 2

    body = cq.render_markdown_report(report, CONTEXT)
    assert body.startswith(cq.REPORT_MARKER)
    assert "**2 actionable findings**" in body
    assert "| warning | 1 |" in body
    assert "| note | 1 |" in body
    assert "`py/unreachable-statement` Unreachable code" in body
    assert (
        "https://github.com/oqtopus-team/qdash/blob/"
        "0123456789abcdef0123456789abcdef01234567/src/qdash/a.py#L3"
    ) in body
    assert "### Known noisy rules" in body
    assert "| `py/unused-import` | 1 |" in body
    assert "2 findings in generated code" in body
    assert "https://github.com/oqtopus-team/qdash/actions/runs/42" in body
    assert cq.LOCAL_COMMAND in body
    assert "_generated/c.py" not in body
    assert "ui/src/client/api.ts" not in body


def test_rule_default_level_applies_when_result_omits_level(tmp_path: Path) -> None:
    path = _write_sarif(
        tmp_path / "python.sarif",
        [_result("py/call-to-non-callable", "src/x.py")],
        rules=[{"id": "py/call-to-non-callable", "defaultConfiguration": {"level": "error"}}],
    )

    findings, _ = cq.load_findings(path)

    assert [f.level for f in findings] == ["error"]


def test_zero_actionable_findings_write_zero_to_github_output(
    tmp_path: Path, monkeypatch: Any
) -> None:
    sarif_dir = tmp_path / "sarif"
    _write_sarif(sarif_dir / "python.sarif", [_result("py/unused-import", "src/a.py")])
    github_output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(github_output))
    output = tmp_path / "report.md"

    assert cq.write_report(sarif_dir, output) == 0

    assert github_output.read_text() == "actionable=0\n"
    body = output.read_text()
    assert "**0 actionable findings**" in body
    assert "### Actionable findings by rule" not in body
    assert "| Severity |" not in body


def test_missing_or_empty_sarif_directory_fails_instead_of_reporting_zero(tmp_path: Path) -> None:
    output = tmp_path / "report.md"

    assert cq.write_report(tmp_path / "missing", output) == -1
    assert cq.write_report(tmp_path, output) == -1
    assert not output.exists()

    completed = subprocess.run(  # noqa: S603 - the repository's own script
        [sys.executable, str(SCRIPT), "--report-from", str(tmp_path), "--report-output", "x.md"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1


def test_results_without_locations_or_messages_are_reported(tmp_path: Path) -> None:
    _write_sarif(
        tmp_path / "python.sarif",
        [
            _result("py/no-location", None, message=""),
            {"ruleId": "py/empty-location", "locations": [{}]},
            {"rule": {"id": "py/rule-object"}, "locations": [{"physicalLocation": {}}]},
        ],
    )

    report = cq.build_report(tmp_path)
    body = cq.render_markdown_report(report, CONTEXT)

    assert sorted(f.rule for f in report.actionable) == [
        "py/empty-location",
        "py/no-location",
        "py/rule-object",
    ]
    assert all((f.uri, f.line) == ("?", 0) for f in report.actionable)
    assert "- `?:0`\n" in body
    assert "/blob/" not in body


def test_untrusted_message_text_is_rendered_inert(tmp_path: Path) -> None:
    _write_sarif(
        tmp_path / "python.sarif",
        [_result("py/x", "src/a.py", message="see `@octocat` <img src=x> [link](https://e.x)")],
    )

    body = cq.render_markdown_report(cq.build_report(tmp_path), CONTEXT)

    assert "`see '@octocat' <img src=x> [link](https://e.x)`" in body


def test_huge_reports_are_truncated_below_the_issue_limit(tmp_path: Path) -> None:
    results = [
        _result(f"py/rule-{i % 40}", f"src/qdash/module_{i}.py", i, message="x" * 300)
        for i in range(5000)
    ]
    results += [_result("py/unused-import", f"src/n{i}.py") for i in range(500)]
    _write_sarif(tmp_path / "python.sarif", results)
    report = cq.build_report(tmp_path)
    report.generated = 7

    body = cq.render_markdown_report(report, CONTEXT)

    assert len(body) <= cq.MAX_ISSUE_BODY_CHARS < 65_536
    assert cq.TRUNCATION_NOTE in body
    assert "**5000 actionable findings**" in body
    assert body.count("<details>") == body.count("</details>")
    assert "more\n" in body
    assert "| `py/unused-import` | 500 |" in body
    assert "7 findings in generated code" in body
    assert body.rstrip().endswith(f"`{cq.LOCAL_COMMAND}`")


def test_truncation_holds_for_a_tight_limit_with_many_rules(tmp_path: Path) -> None:
    _write_sarif(
        tmp_path / "python.sarif",
        [_result(f"py/rule-{i}", f"src/{i}.py") for i in range(3000)],
    )

    body = cq.render_markdown_report(cq.build_report(tmp_path), CONTEXT, max_chars=20_000)

    assert len(body) <= 20_000
    assert cq.TRUNCATION_NOTE in body
    assert body.count("<details>") == body.count("</details>")

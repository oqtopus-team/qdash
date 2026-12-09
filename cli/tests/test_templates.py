from __future__ import annotations

from pathlib import Path

from qdash_cli.infra.templates import compose_template, env_template

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
HINT = "run `uv run python cli/scripts/sync_templates.py`"


def test_compose_template_matches_deploy():
    assert compose_template() == (DEPLOY / "compose.yaml").read_text(encoding="utf-8"), HINT


def test_env_template_matches_deploy():
    assert env_template() == (DEPLOY / ".env.example").read_text(encoding="utf-8"), HINT

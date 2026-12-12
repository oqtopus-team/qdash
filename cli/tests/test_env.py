from __future__ import annotations

import shutil

import pytest

from qdash_cli.domain.env import (
    compose_profiles,
    expand,
    format_value,
    generate_secret,
    literal_quote,
    parse_env,
    parse_port,
    placeholder_keys,
    resolve_env,
    update_env_text,
)
from qdash_cli.infra.runner import SubprocessRunner

SAMPLE = """# Release
QDASH_VERSION=latest
# QDASH_IMAGE_REGISTRY=ghcr.io/oqtopus-team

ENV="qdash"
export UI_PORT=5714 # published
CLIENT_URL=http://localhost:${UI_PORT}
QDASH_ADMIN_PASSWORD="change-me"
MONGO_VERSION=9.0.8
SINGLE='a b'
ESCAPED="say \\"hi\\""
EMPTY=
"""


def test_parse_env_reads_quotes_comments_and_export():
    env = parse_env(SAMPLE)
    assert env["QDASH_VERSION"] == "latest"
    assert env["ENV"] == "qdash"
    assert env["UI_PORT"] == "5714"
    assert env["CLIENT_URL"] == "http://localhost:${UI_PORT}"
    assert env["SINGLE"] == "a b"
    assert env["ESCAPED"] == 'say "hi"'
    assert env["EMPTY"] == ""
    assert "QDASH_IMAGE_REGISTRY" not in env


def test_parse_env_keeps_hash_inside_quotes():
    assert parse_env('A="x # y"\nB=x#y\n') == {"A": "x # y", "B": "x#y"}


def test_update_env_text_replaces_in_place_and_preserves_other_lines():
    updated = update_env_text(SAMPLE, {"QDASH_VERSION": "1.2.3", "ENV": "lab"})
    before, after = SAMPLE.splitlines(), updated.splitlines()
    assert len(before) == len(after)
    changed = [(old, new) for old, new in zip(before, after, strict=True) if old != new]
    assert changed == [
        ("QDASH_VERSION=latest", "QDASH_VERSION=1.2.3"),
        ('ENV="qdash"', 'ENV="lab"'),
    ]
    assert parse_env(updated)["MONGO_VERSION"] == "9.0.8"


def test_update_env_text_keeps_export_prefix():
    assert "export UI_PORT=8080 # published" not in update_env_text(SAMPLE, {"UI_PORT": "8080"})
    assert "export UI_PORT=8080\n" in update_env_text(SAMPLE, {"UI_PORT": "8080"})


def test_update_env_text_uncomments_then_appends():
    updated = update_env_text(SAMPLE.rstrip("\n"), {"QDASH_IMAGE_REGISTRY": "r.io", "NEW": "v"})
    assert "QDASH_IMAGE_REGISTRY=r.io\n" in updated
    assert "# QDASH_IMAGE_REGISTRY" not in updated
    assert updated.endswith("EMPTY=\nNEW=v\n")


def test_format_value_quotes_only_when_needed():
    assert format_value("plain-value_1") == "plain-value_1"
    assert format_value("has space") == '"has space"'
    assert format_value('a"b') == '"a\\"b"'
    assert parse_env(f"K={format_value('x # $y')}")["K"] == "x # $y"


def test_expand_handles_defaults():
    env = {"UI_PORT": "8080", "EMPTY": ""}
    assert expand("http://localhost:${UI_PORT}", env) == "http://localhost:8080"
    assert expand("${EMPTY:-5714}", env) == "5714"
    assert expand("${MISSING}", env) == ""


def test_generate_secret_is_random_and_url_safe():
    first, second = generate_secret(), generate_secret()
    assert first != second
    assert len(first) >= 32
    assert format_value(first) == first


def test_placeholder_keys():
    assert placeholder_keys(parse_env(SAMPLE)) == ["QDASH_ADMIN_PASSWORD"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("5714", 5714),
        ("1", 1),
        ("65535", 65535),
        ("0", None),
        ("65536", None),
        ("x", None),
        ("", None),
    ],
)
def test_parse_port(value, expected):
    assert parse_port(value) == expected


def test_compose_profiles():
    assert compose_profiles({"COMPOSE_PROFILES": "agent, tunnel,"}) == ["agent", "tunnel"]
    assert compose_profiles({}) == []


def test_update_env_text_updates_every_duplicate_assignment():
    text = "QDASH_VERSION=1.0.0\nMONGO_VERSION=9.0.8\n# QDASH_VERSION=0.9\nQDASH_VERSION=1.1.0\n"
    updated = update_env_text(text, {"QDASH_VERSION": "2.0.0"})
    assert (
        updated
        == "QDASH_VERSION=2.0.0\nMONGO_VERSION=9.0.8\n# QDASH_VERSION=0.9\nQDASH_VERSION=2.0.0\n"
    )
    assert parse_env(updated)["QDASH_VERSION"] == "2.0.0"


@pytest.mark.parametrize("value", ["C:\\", "a\\\\", 'x\\"', '\\"q"\\', "plain\\"])
def test_format_value_round_trips_backslashes(value):
    assert parse_env(f"K={format_value(value)}\nNEXT=1\n") == {"K": value, "NEXT": "1"}


def test_expand_dash_default_applies_only_when_unset():
    env = {"SET_EMPTY": "", "SET": "v"}
    assert expand("${SET_EMPTY-fallback}", env) == ""
    assert expand("${SET_EMPTY:-fallback}", env) == "fallback"
    assert expand("${UNSET-fallback}", env) == "fallback"
    assert expand("${UNSET:-fallback}", env) == "fallback"
    assert expand("${SET-fallback}", env) == "v"


@pytest.mark.parametrize(
    "value", ["\u00b2", "5714\u00b2", "\u0665\u0667\u0661\u0664", "\uff11\uff12\uff13"]
)
def test_parse_port_rejects_non_ascii_digits(value):
    assert parse_port(value) is None


# Each case was checked against `docker compose config --environment` (Compose v5.5).
COMPOSE_ENV = """\
QDASH_T_ROOT=/file
QDASH_T_BRACED=${QDASH_T_ROOT}/data
QDASH_T_BARE=$QDASH_T_ROOT/data
QDASH_T_LONGER_NAME=$QDASH_T_ROOT_X/y
QDASH_T_DOLLARS=a$$b
QDASH_T_LONE=cost$
QDASH_T_DOUBLE="o'neil/\\$QDASH_T_ROOT/$$x"
QDASH_T_BACKSLASH="x\\\\$QDASH_T_ROOT"
QDASH_T_UNQUOTED_BACKSLASH=x\\$QDASH_T_ROOT
QDASH_T_SINGLE='$QDASH_T_ROOT $$'
QDASH_T_DEFAULT=${QDASH_T_UNSET:-$QDASH_T_ROOT/default}
QDASH_T_HOME=/fallback
QDASH_T_NESTED=${QDASH_T_OUTER:-${QDASH_T_HOME}/mongo}
QDASH_T_NESTED_TAIL=${QDASH_T_OUTER:-${QDASH_T_HOME}/mongo}/tail
QDASH_T_NESTED_DASH=${QDASH_T_UNSET-${QDASH_T_UNSET2:-$QDASH_T_HOME/x}/y}
QDASH_T_BRACES=${QDASH_T_UNSET:-{x}}
"""
EXPECTED_WITHOUT_SHELL = {
    "QDASH_T_ROOT": "/file",
    "QDASH_T_BRACED": "/file/data",
    "QDASH_T_BARE": "/file/data",
    "QDASH_T_LONGER_NAME": "/y",
    "QDASH_T_DOLLARS": "a$b",
    "QDASH_T_LONE": "cost$",
    "QDASH_T_DOUBLE": "o'neil/$QDASH_T_ROOT/$x",
    "QDASH_T_BACKSLASH": "x\\/file",
    "QDASH_T_UNQUOTED_BACKSLASH": "x\\/file",
    "QDASH_T_SINGLE": "$QDASH_T_ROOT $$",
    "QDASH_T_DEFAULT": "/file/default",
    "QDASH_T_HOME": "/fallback",
    "QDASH_T_NESTED": "/fallback/mongo",
    "QDASH_T_NESTED_TAIL": "/fallback/mongo/tail",
    "QDASH_T_NESTED_DASH": "/fallback/x/y",
    # Compose counts every brace, not only those of ${.
    "QDASH_T_BRACES": "{x}",
}
SHELL = {"QDASH_T_ROOT": "/shell", "QDASH_T_OUTER": "/srv/site"}


def test_resolve_env_follows_compose():
    assert resolve_env(COMPOSE_ENV, {}) == EXPECTED_WITHOUT_SHELL


def test_resolve_env_prefers_the_shell_over_earlier_assignments():
    resolved = resolve_env(COMPOSE_ENV, SHELL)
    assert resolved["QDASH_T_BRACED"] == "/shell/data"
    assert resolved["QDASH_T_BARE"] == "/shell/data"
    assert resolved["QDASH_T_DEFAULT"] == "/shell/default"
    # A set outer name wins over the whole nested default.
    assert resolved["QDASH_T_NESTED"] == "/srv/site"
    assert resolved["QDASH_T_NESTED_TAIL"] == "/srv/site/tail"


@pytest.mark.parametrize(
    "value",
    ["/plain", "a b", "/srv/$HOME/x", "/review/o'neil/$QDASH_T_ROOT/data", 'q"$x\\y'],
)
def test_literal_values_read_back_unchanged(value):
    line = f"KEY={format_value(value, literal_quote(value))}\n"
    assert resolve_env(line, {"QDASH_T_ROOT": "/shell", "HOME": "/home"})["KEY"] == value
    assert parse_env(line)["KEY"] == value


def _compose_environment(tmp_path, text, shell):
    """The interpolation environment Docker Compose reads from ``text`` as .env."""
    runner = SubprocessRunner()
    if runner.which("docker") is None or not runner.run(["docker", "compose", "version"]).ok:
        pytest.skip("docker compose is not installed")
    if "--environment" not in runner.run(["docker", "compose", "config", "--help"]).stdout:
        pytest.skip("this docker compose cannot print its interpolation environment")
    (tmp_path / "compose.yaml").write_text("services:\n  t:\n    image: alpine\n")
    (tmp_path / ".env").write_text(text)
    exports = [f"{key}={value}" for key, value in shell.items()]
    result = runner.run(
        ["env", *exports, "docker", "compose", "config", "--environment"], cwd=tmp_path
    )
    assert result.ok, result.stderr
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


@pytest.mark.skipif(shutil.which("docker") is None, reason="docker is not installed")
@pytest.mark.parametrize("shell", [{}, SHELL], ids=["no-export", "export"])
def test_resolve_env_matches_docker_compose(tmp_path, shell):
    literals = {
        "QDASH_T_LITERAL_QUOTE_DOLLAR": "/review/o'neil/$QDASH_T_ROOT/data",
        "QDASH_T_LITERAL_DOLLAR": "/srv/$QDASH_T_ROOT",
    }
    text = COMPOSE_ENV + "".join(
        f"{key}={format_value(value, literal_quote(value))}\n" for key, value in literals.items()
    )
    compose = _compose_environment(tmp_path, text, shell)
    resolved = resolve_env(text, shell)
    for key in [*EXPECTED_WITHOUT_SHELL, *literals]:
        if key in shell:
            continue
        assert resolved[key] == compose[key], key
    for key, value in literals.items():
        assert compose[key] == value

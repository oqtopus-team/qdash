"""Credentials never reach a stored diagnostic."""

import pytest
from typing_extensions import override

from qdash.common.utils.redaction import error_diagnostic, redact_secrets


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("clone https://bot:pw@git.example/x failed", "clone https://***@git.example/x failed"),
        ("clone https://u:p@git.example/x failed", "clone https://***@git.example/x failed"),
        ("https://u:p/a@ss@git.example/x", "https://***@git.example/x"),
        ("mongodb u:p@db:27017 refused", "mongodb ***@db:27017 refused"),
        ("GET http://host/a?token=abc&x=1", "GET http://host/a?***"),
        ("Authorization: Bearer abcdef0123456789", "Authorization: ***"),
        ("Authorization: Basic dTpw", "Authorization: ***"),
        ("header Basic dTpw rejected", "header Basic *** rejected"),
        ('{"password": "two words"}', '{"password": ***}'),
        ("signature=abc/def+1 invalid", "signature=*** invalid"),
        ("GET /a?token=abc&x=1", "GET /a?token=***&x=***"),
        # A quoted value ends at its closing quote, not at an escaped one.
        (r'{"password": "s3c\"r3t", "qid": "1"}', '{"password": ***, "qid": "1"}'),
        (r"{'secret': 's3c\'r3t', 'qid': 1}", "{'secret': ***, 'qid': 1}"),
        (r"{\"token\": \"s3c\\\"r3t\", \"qid\": 1}", r"{\"token\": ***, \"qid\": 1}"),
        ('{"password": "s3c r3t', '{"password": ***'),
        (r'password=s3c"r3t failed', "password=*** failed"),
        ("[('password', 's3c r3t')]", "[('password', ***)]"),
        # Credential headers are hidden as a whole.
        ("Cookie: lang=en; session=s3cr3t", "Cookie: ***"),
        ('Cookie: lang="en"; session=s3cr3t', "Cookie: ***"),
        ("password=b4d", "password=***"),
        ("Set-Cookie: session=s3cr3t; Path=/\nHost: a", "Set-Cookie: ***\nHost: a"),
        ("{'cookie': 'lang=en; session=s3cr3t', 'qid': 1}", "{'cookie': ***, 'qid': 1}"),
        ("[(b'cookie', b'lang=en; session=s3cr3t')]", "[(b'cookie', b***)]"),
        ("Authorization: Digest username=u, response=s3cr3t", "Authorization: ***"),
        # So are the query and the fragment of a URL, with or without parameter names.
        ("GET https://host/path#opaque-secret failed", "GET https://host/path#*** failed"),
        ("GET https://host/path?opaque-secret failed", "GET https://host/path?*** failed"),
        ("GET https://host/path?c2VjcmV0==#frag", "GET https://host/path?***"),
        ("{'https://host/a?s3cr3t', 'https://host/b'}", "{'https://host/a?***', 'https://host/b'}"),
        ("GET https://host/a?x='s3cr3t", "GET https://host/a?***"),
        ("key AKIAABCDEFGHIJKLMNOP", "key ***"),
        ("rejected ghp_abcdefghij0123456789", "rejected ***"),
        ("{'api_key': 'abc def'}", "{'api_key': ***}"),
        ("Q00: expected 5.0, got 4.9", "Q00: expected 5.0, got 4.9"),
        ("/app/config/params/a.yaml is read-only", "/app/config/params/a.yaml is read-only"),
    ],
)
def test_redact_secrets(text: str, expected: str) -> None:
    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    "name",
    [
        "token",
        "access_token",
        "sig",
        "Signature",
        "X-Amz-Signature",
        "X-Amz-Credential",
        "X-Amz-Security-Token",
        "api_key",
        "key",
        "secret",
        "password",
        "se",
    ],
)
def test_signed_url_parameters_are_hidden(name: str) -> None:
    redacted = redact_secrets(f"PUT https://host/a.yaml?part=1&{name}=Zm9v%2Fb+r==#{name}=Zm9v")

    assert "Zm9v" not in redacted
    assert redacted == "PUT https://host/a.yaml?***"


def test_redaction_is_stable_and_leaves_long_text_fast() -> None:
    text = "https://u:p@host/a?sig=abc password=abc Basic dTpw {'cookie': 'a=b', 'qid': 1}"
    once = redact_secrets(text)

    assert redact_secrets(once) == once
    assert redact_secrets("x" * 200_000) == "x" * 200_000


def test_an_error_that_cannot_be_formatted_is_still_named() -> None:
    class BrokenError(RuntimeError):
        @override
        def __str__(self) -> str:
            raise ValueError("no message")

    assert error_diagnostic(BrokenError()) == "BrokenError: <message unavailable>"


def test_values_of_secret_variables_are_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEVICE_ACCESS_KEY", "s3cr3t-value")

    assert redact_secrets("denied for s3cr3t-value") == "denied for ***"


def test_diagnostics_name_the_error_type_and_stay_short() -> None:
    assert error_diagnostic(OSError("read-only")) == "OSError: read-only"
    assert len(error_diagnostic(ValueError("x" * 10_000))) == 500

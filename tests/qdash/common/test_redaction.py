"""Credentials never reach a stored diagnostic."""

import re
import time

import pytest
from typing_extensions import override

from qdash.common.utils.redaction import error_diagnostic, redact_secrets, safe_text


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
        ("password=p@ss failed", "password=*** failed"),
        ("error:password=p@ss failed", "***@*** failed"),
        ("token:p@ss failed", "***@*** failed"),
        ("password :s3cr3t@s3cr3t failed", "password ***@*** failed"),
        ("Bearer my-token : s3cr3t failed", "Bearer *** failed"),
        # An "@" in the path of an address does not keep its userinfo.
        ("user:pw@host/path/@", "***@host/path/@"),
        ("user:pw@host/@:id", "***@host/@:id"),
        (
            "//alice:DemoCanary@host/packages/@/manifest",
            "***@host/packages/@/manifest",
        ),
        ("connect (user:p@w@host/@) failed", "connect ***@host/@) failed"),
        # Nor does a password that looks like a parameter or a credential of its own.
        ("user:demoPIN&x=1@db", "***@db"),
        ("user:demoPIN;x=x@host", "***@host"),
        ("u:demoPIN+password=x@host", "***@host"),
        ("u:demoPIN,password=p@ss", "***@***"),
        # A quoted credential right after a URL or an address is hidden up to its closing quote.
        (
            'https://example.test/search?email=qa@example.test,password="test DemoCanary" failed',
            "https://***@*** failed",
        ),
        (
            "https://example.test/search?email=qa@example.test,secret='test DemoCanary' failed",
            "https://***@*** failed",
        ),
        ('https://h/a?b=c,password="s3 cr3t" failed', "https://h/a?*** failed"),
        ('https://u:p@h/a,password="s3 @cr3t" failed', "https://***@h/a,password=*** failed"),
        ("u:p@h,token='s3 cr3t' failed", "***@h,token=*** failed"),
        ('{"url":"https://h/a?q=x@y","token":"s3 cr3t","id":"1"}', None),
        ('password="token="s3 cr3t" failed', "password=*** failed"),
        ("https://my-token:'s3 cr3t'@h/a failed", "https://***@h/a failed"),
        # A hidden text that ends with the name of a credential hides its value too.
        ("https://h/?a@password= s3cr3t failed", "https://***@*** failed"),
        ('token:@x"s3cr3t failed', "***@*** failed"),
        ("Bearer a;Bearer s3cr3t failed", "Bearer *** failed"),
        ("sig=abc;password: s3cr3t failed", "sig=*** failed"),
        ("redis://:s3cr3t@db:6379/0", "redis://***@db:6379/0"),
        ("https://u:s3?cr3t@host/x", "https://***@***"),
        ("https://host/a?email=x@y&sig=s3cr3t", "https://***@***"),
        ("['https://a/x', 'https://u:p@b/y']", "['https://a/x', 'https://***@b/y']"),
        ("jwt eyJhbGc.eyJzdWI.c2ln failed", "jwt *** failed"),
        ("mail a@b.example, http://localhost:8080/x", "mail a@b.example, http://localhost:8080/x"),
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
def test_redact_secrets(text: str, expected: str | None) -> None:
    redacted = redact_secrets(text)

    assert not re.search("s3|cr3t|canary", redacted, re.IGNORECASE)
    if expected is not None:
        assert redacted == expected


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


@pytest.mark.parametrize(
    "unit",
    [
        "https://a/",
        "https://a/ ",
        "https://u:p@a/",
        "https://a?b#",
        "://",
        "k:v,",
        "a:b@",
        "a:b@/",
        "@/",
        "[(<{",
        "a:password=b,",
        "eyJa-",
        "eyJa.",
        "password",
        "password=",
        'password="',
        'password="a@b=" ',
        'https://a/?b@c,token="',
        "cookie ",
        "&a",
        '\\"',
        " ",
    ],
)
@pytest.mark.parametrize("suffix", ["", "@host", ":pw@host", "= ***"])
@pytest.mark.parametrize("prefix", ["", "password=", "u:"])
def test_redaction_time_is_linear_in_the_text(prefix: str, unit: str, suffix: str) -> None:
    text = f"{prefix}{unit * (64_000 // len(unit))}{suffix}"

    started = time.perf_counter()
    redact_secrets(text)

    assert time.perf_counter() - started < 0.5


def test_many_adjacent_urls_are_redacted_quickly() -> None:
    urls = "https://a/" * 3200
    secrets = f"{urls}https://u:pw@b/c?sig=s3cr3t#frag {urls} https://b/c?s3cr3t#frag"

    started = time.perf_counter()
    assert redact_secrets(urls) == urls
    redacted = redact_secrets(secrets)

    assert time.perf_counter() - started < 0.5
    assert redacted == f"https://***@b/c?*** {urls} https://b/c?***"


def test_huge_diagnostics_are_bounded_without_exposing_a_cut_credential() -> None:
    started = time.perf_counter()
    # The credential straddles the point where a long text stops being searched.
    for padding in range(16_300, 16_400):
        # Redacting the URL leaves little text, so what follows it would be kept.
        head = f"https://a/?{'x' * padding}"
        for secret in ("https://user:s3cr3t@host/", 'password="s3cr3t s3cr3t"', "s3cr3t" * 9):
            stored = safe_text(f"{head} {secret} {'y' * 100_000}")
            if not secret.startswith("s3cr3t"):
                assert "s3cr3t" not in stored
            assert len(stored) <= 500
    assert time.perf_counter() - started < 5
    assert safe_text("z" * 1_000_000) == "…"


def test_text_of_the_maximum_length_is_not_shortened() -> None:
    assert safe_text("x" * 500) == "x" * 500
    assert safe_text("x" * 501) == "x" * 499 + "…"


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

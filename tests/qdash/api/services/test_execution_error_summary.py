"""Tests for summarizing a flow run's Prefect error logs into an execution message."""

from __future__ import annotations

import pytest

from qdash.api.services.execution_reconciliation import extract_error_summary

_ROOT_CAUSE = (
    "ImportError: OneQubitCheck was removed in pipeline spec v3 (QDash 1.12.0). "
    "Use the Qubex plugin task instead."
)

_PREFECT_LOAD_FAILURE = f"""Unexpected exception encountered when trying to load flow
Traceback (most recent call last):
  File "<frozen importlib._bootstrap_external>", line 995, in exec_module
  File "<frozen importlib._bootstrap>", line 488, in _call_with_frames_removed
  File "/tmp/tmpabc/ONE.py", line 17, in <module>
    from qdash.calibration import (
{_ROOT_CAUSE}

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "/usr/local/lib/python3.12/site-packages/prefect/engine.py", line 112, in <module>
    flow: "Flow[..., Any]" = load_flow(flow_run)
                             ^^^^^^^^^^^^^^^^^^^
prefect.exceptions.ScriptError: Script at 'ONE.py' encountered an exception: ImportError('...')
"""


def test_a_chained_prefect_load_failure_reports_the_root_cause() -> None:
    summary = extract_error_summary(
        ["Reported flow run as crashed: exit code 1", _PREFECT_LOAD_FAILURE]
    )

    assert summary == _ROOT_CAUSE


def test_an_exception_raised_while_handling_another_reports_the_first() -> None:
    message = (
        "Traceback (most recent call last):\n"
        '  File "a.py", line 1, in <module>\n'
        "KeyError: 'qubit'\n\n"
        "During handling of the above exception, another exception occurred:\n\n"
        "Traceback (most recent call last):\n"
        '  File "a.py", line 3, in <module>\n'
        "RuntimeError: cleanup failed\n"
    )

    assert extract_error_summary([message]) == "KeyError: 'qubit'"


def test_a_single_traceback_reports_its_exception_line() -> None:
    message = (
        "Encountered exception during execution:\n"
        "Traceback (most recent call last):\n"
        '  File "flow.py", line 10, in run\n'
        "    calibrate()\n"
        "ValueError: frequency out of range\n"
    )

    assert extract_error_summary([message]) == "ValueError: frequency out of range"


def test_a_multiline_exception_message_is_collapsed_to_one_line() -> None:
    message = (
        "Traceback (most recent call last):\n"
        '  File "flow.py", line 10, in run\n'
        "ValueError: frequency out of range\n"
        "  expected 4-6 GHz,\n"
        "  got 9 GHz\n"
    )

    assert extract_error_summary([message]) == (
        "ValueError: frequency out of range expected 4-6 GHz, got 9 GHz"
    )


def test_a_plain_error_log_is_reported_as_is() -> None:
    summary = extract_error_summary(["  Worker   lost the\n  connection to the API  ", "older"])

    assert summary == "Worker lost the connection to the API"


@pytest.mark.parametrize("messages", [[], [""], ["   ", "\n\t"]])
def test_blank_logs_have_no_summary(messages: list[str]) -> None:
    assert extract_error_summary(messages) is None


@pytest.mark.parametrize(
    ("message", "secret"),
    [
        ("Could not reach https://admin:hunter2@db.internal:5432/qdash", "hunter2"),
        ("Request failed with Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc", "eyJhbGciOi"),
        ("Login refused: password=s3cr3t-pass user=alice", "s3cr3t-pass"),
        ("Bad config token: tok_live_1234567", "tok_live_1234567"),
        ("upload failed api_key=AKIA1234 secret=xyz789", "AKIA1234"),
        ("upload failed api_key=AKIA1234 secret=xyz789", "xyz789"),
        ("aws access_key=AKIAEXAMPLE rejected", "AKIAEXAMPLE"),
        ("aws apikey: k-998877 rejected", "k-998877"),
    ],
)
def test_credentials_in_a_plain_log_are_redacted(message: str, secret: str) -> None:
    summary = extract_error_summary([message])

    assert summary is not None
    assert secret not in summary
    assert "[redacted]" in summary


def test_a_url_keeps_its_user_and_host_when_its_password_is_redacted() -> None:
    summary = extract_error_summary(["Could not reach https://admin:hunter2@db.internal/qdash"])

    assert summary == "Could not reach https://admin:[redacted]@db.internal/qdash"


def test_credentials_in_an_exception_message_are_redacted() -> None:
    message = (
        "Traceback (most recent call last):\n"
        '  File "flow.py", line 3, in <module>\n'
        "ConnectionError: cannot connect to postgresql://qdash:pw-123@db/qdash with token=abc\n"
    )

    summary = extract_error_summary([message])

    assert summary == (
        "ConnectionError: cannot connect to postgresql://qdash:[redacted]@db/qdash "
        "with token=[redacted]"
    )


def test_an_incomplete_traceback_does_not_quote_its_source_lines() -> None:
    message = (
        "Unexpected exception encountered when trying to load flow\n"
        "Traceback (most recent call last):\n"
        '  File "/tmp/ONE.py", line 4, in <module>\n'
        '    client = connect(password="pw-in-source")\n'
    )

    summary = extract_error_summary([message])

    assert summary == "Unexpected exception encountered when trying to load flow"


def test_an_incomplete_traceback_without_a_lead_has_no_summary() -> None:
    message = (
        "Traceback (most recent call last):\n"
        '  File "/tmp/ONE.py", line 4, in <module>\n'
        "    API_TOKEN = 'raw-secret'\n"
    )

    assert extract_error_summary([message]) is None


def test_redaction_happens_before_truncation() -> None:
    summary = extract_error_summary(["password=" + "s" * 100], max_length=30)

    assert summary == "password=[redacted]"


@pytest.mark.parametrize(
    ("max_length", "expected"), [(0, None), (-1, None), (1, "a"), (2, "ab"), (3, "abc")]
)
def test_a_tiny_max_length_is_never_exceeded(max_length: int, expected: str | None) -> None:
    assert extract_error_summary(["abcdef"], max_length=max_length) == expected


def test_a_summary_one_past_the_ellipsis_room_ends_with_an_ellipsis() -> None:
    assert extract_error_summary(["abcdef"], max_length=4) == "a..."


def test_a_long_summary_is_truncated_with_an_ellipsis() -> None:
    summary = extract_error_summary(["x" * 100], max_length=20)

    assert summary == "x" * 17 + "..."
    assert len(summary) == 20


def test_a_summary_within_the_limit_is_not_truncated() -> None:
    assert extract_error_summary(["x" * 20], max_length=20) == "x" * 20

"""Errors reported to the user."""


class CliError(Exception):
    """A failure reported as ``error: <message>`` with exit status 1."""

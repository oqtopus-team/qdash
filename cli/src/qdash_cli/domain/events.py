"""Progress messages a use case emits while it runs; the CLI layer decides how to show them."""

from typing import Protocol


class Events(Protocol):
    """Receives progress messages from a use case."""

    def info(self, message: str) -> None:
        """Report progress."""
        ...

    def warning(self, message: str) -> None:
        """Report something the user should notice."""
        ...


class NullEvents:
    """Discards every message."""

    def info(self, message: str) -> None:
        """Discard ``message``."""

    def warning(self, message: str) -> None:
        """Discard ``message``."""

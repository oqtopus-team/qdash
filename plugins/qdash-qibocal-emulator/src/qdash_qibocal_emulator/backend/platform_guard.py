"""Serialize Qibolab platform construction and let it run on worker threads.

Qibolab's ``Platform.__post_init__`` installs SIGTERM and SIGINT handlers with
``signal.signal``, which Python allows only on the main thread. QDash connects the backend on
worker threads when it runs one-qubit targets in parallel (``parallel_by_mux``), so building a
platform there raised ``ValueError: signal only works in main thread of the main interpreter``.

:func:`platform_construction` holds one process-wide lock while a platform is built, which also
serializes the ``$QIBOLAB_PLATFORMS`` changes the runtime makes while loading one. On a worker
thread it replaces ``signal.signal`` for the duration: a call from a worker thread installs
nothing and returns the current handler, while a call from the main thread, which may happen
concurrently, still installs its handler. On the main thread nothing is replaced, so Qibolab
installs its handlers as before.

This module imports only the standard library, so it is testable without Qibolab.
"""

from __future__ import annotations

import signal
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Generator

_PLATFORM_LOCK = threading.RLock()
"""Held while a platform is built; reentrant because loading nests inside a session's build."""


def _main_thread_only(original: Any) -> Any:
    def install(signalnum: int, handler: Any) -> Any:
        if threading.current_thread() is threading.main_thread():
            return original(signalnum, handler)
        return signal.getsignal(signalnum)

    return install


@contextmanager
def platform_construction() -> Generator[None, None, None]:
    """Build a Qibolab platform inside this block, from the main thread or a worker thread."""
    with _PLATFORM_LOCK:
        if threading.current_thread() is threading.main_thread():
            yield
            return
        original = signal.signal
        signal.signal = _main_thread_only(original)
        try:
            yield
        finally:
            signal.signal = original

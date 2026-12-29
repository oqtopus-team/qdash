"""A forked child can use the event bus whatever the parent's threads were doing."""

from __future__ import annotations

import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs os.fork")

# Runs in a fresh interpreter, so no thread of the test runner takes part in the fork. The child
# exits with SIGALRM (a negative status) when it hangs.
_SCRIPT = """
import os, signal, threading, warnings

from qdash.common.plugins import get_event_bus, registry
from qdash.dbmodel import plugin_hook_policy
from qdash.plugin_sdk import TaskCompletedEvent

warnings.simplefilter("ignore", DeprecationWarning)
bus = get_event_bus()
received = []
bus.register_hook("kept", received.append)
bus._loaded[("hook", "lab", "notify", "lab:hook")] = object()
bus._loading[("hook", "lab", "slow", "lab:slow")] = threading.Event()
held, release = threading.Event(), threading.Event()


def hold():
    with bus._lock, plugin_hook_policy._cache._lock, registry._registry_lock:
        held.set()
        release.wait()


threading.Thread(target=hold, daemon=True).start()
held.wait()
pid = os.fork()
if pid == 0:
    signal.alarm(10)
    plugin_hook_policy.install_hook_delivery_policy()
    ok = (
        bus._hook_filter is plugin_hook_policy.allows_hook_delivery
        and not bus._loaded
        and not bus._loading
    )
    bus.emit(TaskCompletedEvent())
    os._exit(0 if ok and len(received) == 1 else 3)
status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
kept = len(bus._loaded) == 1 and len(bus._loading) == 1
release.set()
raise SystemExit(0 if status == 0 and kept else f"child status {status}, parent kept {kept}")
"""


def test_a_child_forked_while_the_parent_holds_the_locks_does_not_hang() -> None:
    result = subprocess.run(  # noqa: S603 - this interpreter with a fixed script
        [sys.executable, "-c", _SCRIPT], capture_output=True, text=True, timeout=60, check=False
    )

    assert result.returncode == 0, result.stderr

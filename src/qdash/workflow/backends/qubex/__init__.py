"""Hardware backend for the qubex library.

Importing this package does not import ``qubex``; constructing a
``QubexBackend`` does, and raises ``ImportError`` when it is not installed.
"""

from qdash.workflow.backends.qubex.backend import QubexBackend

__all__ = ["QubexBackend"]

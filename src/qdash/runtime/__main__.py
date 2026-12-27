"""``python -m qdash.runtime``: the ``qdash`` command, kept for callers from before ``qdash.cli``."""

from qdash.cli.main import entrypoint

if __name__ == "__main__":
    entrypoint()

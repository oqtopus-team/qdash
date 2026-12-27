"""The ``qdash`` command: argument parsing, reports, and the commands that change files.

It builds on ``qdash.runtime``, which never imports this package. Nothing is imported here, so
``qdash --help`` and ``qdash version`` start fast and never touch the database, the API, or the
workflow engine.
"""

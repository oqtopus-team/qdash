"""Copies of ``deploy/compose.yaml`` and ``deploy/.env.example`` bundled as package data.

``cli/scripts/sync_templates.py`` refreshes them; a test fails when they drift. The env
template is ``env.example``, not ``.env.example``: the repository ignores ``*.env`` and
Hatch skips ignored files. :mod:`qdash_cli.infra.templates` reads them.
"""

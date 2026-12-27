"""Run QDash from an installed package: its server, worker, and managed local instance.

The ``qdash`` command in ``qdash.cli`` starts them; only ``__main__`` here, a compatibility
entry point, imports it. The modules import the API and the workflow engine only inside the
functions that start them, so importing this package stays cheap.
"""

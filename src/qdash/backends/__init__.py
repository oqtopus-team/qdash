"""Backend-specific support shared by the API and the workflow runtime.

Each subpackage holds the pure-Python rules of one calibration backend (configuration
paths, params file persistence, MUX layout and unit rules) that both ``qdash.api`` and
``qdash.workflow`` need. Subpackages never import the backend's own library, ``qdash.api``
or ``qdash.workflow``, and ``qdash.common`` never imports them.
"""

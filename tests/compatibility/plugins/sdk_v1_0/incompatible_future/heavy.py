"""Stands in for a plugin's heavy dependencies; importing it is a test failure.

FROZEN FIXTURE; never rewrite it to fit a core change.
"""

msg = "QDash imported a target of a plugin whose SDK API version it cannot honor"
raise RuntimeError(msg)

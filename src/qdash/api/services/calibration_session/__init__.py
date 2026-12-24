"""Calibration sessions: lifecycle, reservations, links, groups, and audit wiring.

Also holds the agent-session reads, admission updates, plugin events, and apply
reconciliation the calibration session shares with ``qdash.api.services.agent``, so the
calibration core never imports the agent services. Import each submodule directly; this
package re-exports nothing.
"""

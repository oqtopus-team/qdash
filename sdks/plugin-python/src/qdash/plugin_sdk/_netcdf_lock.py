"""Process-wide lock around netCDF-C calls.

netcdf-c is not thread-safe, so two threads that open or read ``netCDF4.Dataset`` objects at
the same time can crash the process. Every QDash reader and writer holds this lock for the
whole lifetime of a ``Dataset``. It is reentrant so a writer that reads another file while it
holds the lock does not deadlock. This module is private: it is not part of the plugin SDK
contract, and only QDash core and the SDK's own NetCDF helpers use it.
"""

from __future__ import annotations

import threading

NETCDF_LOCK = threading.RLock()

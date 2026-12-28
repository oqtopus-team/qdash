"""Request body and form parsing limits for the QDash API.

FastAPI refuses a request whose body exceeds the route's ``max_body_size`` with 413 while
reading it, so an oversized upload never reaches memory. A route-level limit replaces the
app-wide default, which lets upload routes accept more than ordinary JSON routes.
"""

from typing import Final

# Largest JSON or form body an ordinary route accepts. The biggest legitimate JSON bodies
# (inline Plotly figures sent for reanalysis, metric scripts, calibration specs) stay well below.
DEFAULT_MAX_BODY_BYTES: Final = 10 * 1024 * 1024

# Room for multipart boundaries and part headers on top of an upload route's file limit, so a
# file slightly over the service's limit still gets that limit's 400 explanation, not 413.
MULTIPART_OVERHEAD_BYTES: Final = 1024 * 1024

# A user CSV for the admin bulk import is a few KB; 2 MiB covers thousands of rows.
BULK_USER_IMPORT_MAX_BODY_BYTES: Final = 2 * 1024 * 1024

# App-wide bounds on automatic Form/File parsing. QDash forms carry one file and a few fields.
FORM_MAX_FIELDS: Final = 1000
FORM_MAX_FILES: Final = 20
FORM_MAX_PART_BYTES: Final = 1024 * 1024

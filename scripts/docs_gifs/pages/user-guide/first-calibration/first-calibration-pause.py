#!/usr/bin/env python3
"""Record "Pause and Resume the Guide, pausing" of the first calibration user guide.

Run from the repository root:

    task docs-record SCRIPT=user-guide/first-calibration GIF=first-calibration-pause

Select Exit guide in the strip under the top bar on New Flow; the strip disappears.

Start the Guide and Prepare a Chip run off camera.

Before recording, the API setup removes the demo chip demo-64q, its first_calibration flows
and its fake configuration directory, so the guide starts from a clean slate.

Requirements and the cleanup rules are described in _journey.py. Recordings are saved as
.tmp/docs-gifs/user-guide/first-calibration/first-calibration-pause.webm and .gif. GIF
conversion needs ffmpeg.
"""

from __future__ import annotations

from _journey import main

if __name__ == "__main__":
    main("pause", __doc__)

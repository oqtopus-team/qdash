#!/usr/bin/env python3
"""Record "Review and Run, step 4" of the first calibration user guide.

Run from the repository root:

    task docs-record SCRIPT=user-guide/first-calibration GIF=first-calibration-execute

Select Execute, check the chip ID in the confirmation and select Execute to start the run.
The run opens on Execution with the Calibration running callout.

The steps up to Review and Run step 3 run off camera.

Before recording, the API setup removes the demo chip demo-64q, its first_calibration flows
and its fake configuration directory, so the guide starts from a clean slate.

Requirements and the cleanup rules are described in _journey.py. Recordings are saved as
.tmp/docs-gifs/user-guide/first-calibration/first-calibration-execute.webm and .gif. GIF
conversion needs ffmpeg.
"""

from __future__ import annotations

from _journey import main

if __name__ == "__main__":
    main("execute", __doc__)

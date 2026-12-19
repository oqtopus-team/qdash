#!/usr/bin/env python3
"""Record "Prepare a Chip" of the first calibration user guide.

Run from the repository root:

    task docs-record SCRIPT=user-guide/first-calibration GIF=first-calibration-create-chip
    task docs-record SCRIPT=user-guide/first-calibration GIF=first-calibration-create-chip PREVIEW=1

Enter the chip ID demo-64q in the Create Chip dialog and select Create Chip. New Flow
opens with the Fake Backend Calibration template. --preview hovers Create Chip without
creating the chip.

Start the Guide runs off camera.

Before recording, the API setup removes the demo chip demo-64q, its first_calibration flows
and its fake configuration directory, so the guide starts from a clean slate.

Requirements and the cleanup rules are described in _journey.py. Recordings are saved as
.tmp/docs-gifs/user-guide/first-calibration/first-calibration-create-chip.webm and .gif.
GIF conversion needs ffmpeg.
"""

from __future__ import annotations

from _journey import main

if __name__ == "__main__":
    main("create-chip", __doc__)

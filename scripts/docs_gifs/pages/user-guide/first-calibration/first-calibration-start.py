#!/usr/bin/env python3
"""Record "Start the Guide" of the first calibration user guide.

Run from the repository root:

    task docs-record SCRIPT=user-guide/first-calibration GIF=first-calibration-start

On Home, select First calibration guide in the header, choose Create a new chip and
select Start. The Create Chip dialog opens on Chip with the first callout.

Nothing runs off camera before this step.

Before recording, the API setup removes the demo chip demo-64q, its first_calibration flows
and its fake configuration directory, so the guide starts from a clean slate.

Requirements and the cleanup rules are described in _journey.py. Recordings are saved as
.tmp/docs-gifs/user-guide/first-calibration/first-calibration-start.webm and .gif. GIF
conversion needs ffmpeg.
"""

from __future__ import annotations

from _journey import main

if __name__ == "__main__":
    main("start", __doc__)

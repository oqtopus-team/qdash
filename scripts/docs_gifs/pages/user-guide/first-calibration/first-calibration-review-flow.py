#!/usr/bin/env python3
"""Record "Review and Run, step 1" of the first calibration user guide.

Run from the repository root:

    task docs-record SCRIPT=user-guide/first-calibration GIF=first-calibration-review-flow

Read the What this flow runs callout on New Flow and select Next.

Start the Guide and Prepare a Chip run off camera.

Before recording, the API setup removes the demo chip demo-64q, its first_calibration flows
and its fake configuration directory, so the guide starts from a clean slate.

Requirements and the cleanup rules are described in _journey.py. Recordings are saved as
.tmp/docs-gifs/user-guide/first-calibration/first-calibration-review-flow.webm and .gif.
GIF conversion needs ffmpeg.
"""

from __future__ import annotations

from _journey import main

if __name__ == "__main__":
    main("review-flow", __doc__)

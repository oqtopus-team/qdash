#!/usr/bin/env python3
"""Record "Follow Progress" of the first calibration user guide.

Run from the repository root:

    task docs-record SCRIPT=user-guide/first-calibration GIF=first-calibration-follow-progress

Show the Calibration running callout on Execution while the completed task count goes up.

The steps up to Review and Run step 4 run off camera, then the macro waits until the
run reports two completed tasks.

Before recording, the API setup removes the demo chip demo-64q, its first_calibration flows
and its fake configuration directory, so the guide starts from a clean slate.

Requirements and the cleanup rules are described in _journey.py. Recordings are saved as
.tmp/docs-gifs/user-guide/first-calibration/first-calibration-follow-progress.webm and
.gif. GIF conversion needs ffmpeg.
"""

from __future__ import annotations

from _journey import main

if __name__ == "__main__":
    main("follow-progress", __doc__)

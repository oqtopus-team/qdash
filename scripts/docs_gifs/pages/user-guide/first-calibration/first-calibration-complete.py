#!/usr/bin/env python3
"""Record "Open the Chip Overview, finished guide on Home" of the first calibration user guide.

Run from the repository root:

    task docs-record SCRIPT=user-guide/first-calibration GIF=first-calibration-complete

Return to Home, which shows First calibration complete with links to the result and the
overview.

Starts on the run of a finished demo flow; the steps up to the chip overview run off camera.

This macro reuses the latest completed run of the demo flow when one exists, by seeding the
guide's localStorage record; without one, or with --fresh, it removes the demo records and
runs the whole guide off camera, including the 2-3 minute calibration.

Requirements and the cleanup rules are described in _journey.py. Recordings are saved as
.tmp/docs-gifs/user-guide/first-calibration/first-calibration-complete.webm and .gif.
GIF conversion needs ffmpeg.
"""

from __future__ import annotations

from _journey import main

if __name__ == "__main__":
    main("complete", __doc__)

#!/usr/bin/env python3
"""Record "Inspect a Result, closing the preview" of the first calibration user guide.

Run from the repository root:

    task docs-record SCRIPT=user-guide/first-calibration GIF=first-calibration-close-preview

Close the result preview; the guide moves on to the See the whole chip callout.

Starts on the run of a finished demo flow; opening and reading the result run off camera.

This macro reuses the latest completed run of the demo flow when one exists, by seeding the
guide's localStorage record; without one, or with --fresh, it removes the demo records and
runs the whole guide off camera, including the 2-3 minute calibration.

Requirements and the cleanup rules are described in _journey.py. Recordings are saved as
.tmp/docs-gifs/user-guide/first-calibration/first-calibration-close-preview.webm and
.gif. GIF conversion needs ffmpeg.
"""

from __future__ import annotations

from _journey import main

if __name__ == "__main__":
    main("close-preview", __doc__)

#!/usr/bin/env python3
"""Record "Inspect a Result, graph and Output Parameters" of the first calibration user guide.

Run from the repository root:

    task docs-record SCRIPT=user-guide/first-calibration GIF=first-calibration-read-result

Select Next in the Read the graph and Check the fitted values callouts, ending on Close the
preview.

Starts on the run of a finished demo flow and opens the result off camera.

This macro reuses the latest completed run of the demo flow when one exists, by seeding the
guide's localStorage record; without one, or with --fresh, it removes the demo records and
runs the whole guide off camera, including the 2-3 minute calibration.

Requirements and the cleanup rules are described in _journey.py. Recordings are saved as
.tmp/docs-gifs/user-guide/first-calibration/first-calibration-read-result.webm and .gif.
GIF conversion needs ffmpeg.
"""

from __future__ import annotations

from _journey import main

if __name__ == "__main__":
    main("read-result", __doc__)

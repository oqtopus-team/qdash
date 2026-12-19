"""Convert docs recordings to GIFs sized for the user guide.

GIF frame delays are stored in 10 ms units, so the frame rate must divide 100 for every
frame to get the same delay. 20 fps (50 ms per frame) with a 128-color palette keeps a
15-second, 1000 px recording under 3 MB, below the 3.6 MB login.gif precedent.
"""

from __future__ import annotations

import shutil
import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

GIF_FPS_CHOICES = (10, 20, 25, 50)
DEFAULT_GIF_FPS = 20
GIF_WIDTH = 1000
GIF_COLORS = 128


def ffmpeg_path() -> str:
    """Return ffmpeg from PATH, falling back to the imageio-ffmpeg static binary."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
    except ImportError as exc:
        raise SystemExit("ffmpeg is required to convert the recording to GIF.") from exc
    return imageio_ffmpeg.get_ffmpeg_exe()


def convert_video_to_gif(video: Path, output: Path, *, fps: int = DEFAULT_GIF_FPS) -> None:
    """Encode a recording as a looping GIF with a reduced palette."""
    graph = (
        f"fps={fps},scale={GIF_WIDTH}:-1:flags=lanczos,split[s0][s1];"
        f"[s0]palettegen=max_colors={GIF_COLORS}:stats_mode=diff[p];"
        "[s1][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle"
    )
    subprocess.run(  # noqa: S603 - ffmpeg path is resolved locally and args are not shell-expanded.
        [
            ffmpeg_path(),
            "-v",
            "error",
            "-y",
            "-i",
            str(video),
            "-vf",
            graph,
            "-loop",
            "0",
            str(output),
        ],
        check=True,
    )

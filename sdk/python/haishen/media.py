"""Reading a shot back, which is opt-in: a caller that only wants the file never pays for pixels.

Nothing here decodes a whole video into float32 unless it is asked to. The default gives uint8
frames for a range of the shot, so a check of one moment costs a moment.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from .errors import HaishenError


def _tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise HaishenError(f"{name} is not on PATH, which reading a shot back needs")
    return found


def _numpy():
    """NumPy, which only reading pixels or audio back needs.

    Submitting a job, following its progress and taking the media file never come here, so a caller
    that only wants the file does not have to install it.
    """
    try:
        import numpy as np
    except ImportError as error:
        raise HaishenError(
            "reading a shot back as arrays needs NumPy, which the SDK leaves out by default: "
            "install it with the media extra (pip install haishen[media])"
        ) from error
    return np


def probe(path: str | Path, ffprobe: str = "ffprobe") -> Dict[str, Any]:
    """The streams of a media file, as ffprobe reports them."""
    raw = subprocess.run(
        [
            _tool(ffprobe), "-v", "error", "-show_entries",
            "stream=codec_type,codec_name,width,height,r_frame_rate,nb_frames,duration,sample_rate,channels",
            "-of", "json", str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return json.loads(raw)


def video_shape(path: str | Path, ffprobe: str = "ffprobe") -> Dict[str, int]:
    """Width, height and frame count of the first video stream."""
    for stream in probe(path, ffprobe).get("streams", []):
        if stream.get("codec_type") == "video":
            return {
                "width": int(stream["width"]),
                "height": int(stream["height"]),
                "frames": int(stream.get("nb_frames") or 0),
            }
    raise HaishenError(f"{path} has no video stream")


def read_frames(
    path: str | Path,
    *,
    start: int = 0,
    count: Optional[int] = None,
    step: int = 1,
    scale: Optional[Sequence[int]] = None,
    dtype: str = "uint8",
    ffmpeg: str = "ffmpeg",
    ffprobe: str = "ffprobe",
):
    """Frames of a shot as an array `[frames, height, width, 3]`.

    `start`, `count` and `step` pick the frames, so a caller may look at one moment without
    decoding the whole shot. `dtype` is `uint8` (0..255) by default; `float32` returns 0..1, which
    is what an image pipeline usually wants and what a whole 192-frame 1344x768 shot costs about
    2.2 GiB of host memory to hold.
    """
    np = _numpy()

    if step < 1:
        raise ValueError("step must be at least 1")
    shape = video_shape(path, ffprobe)
    width, height = shape["width"], shape["height"]
    last = shape["frames"] - 1 if shape["frames"] else start + (count or 1) * step
    if count is None:
        end = last
    else:
        end = min(last, start + (count - 1) * step)
    if end < start:
        return np.zeros((0, height, width, 3), dtype=np.uint8)
    expression = f"between(n\\,{start}\\,{end})*not(mod(n-{start}\\,{step}))"
    filters = [f"select='{expression}'"]
    if scale:
        filters.append(f"scale={int(scale[0])}:{int(scale[1])}")
    raw = subprocess.run(
        [
            _tool(ffmpeg), "-v", "error", "-i", str(path), "-vf", ",".join(filters),
            "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    if scale:
        width, height = int(scale[0]), int(scale[1])
    frames = len(raw) // (width * height * 3)
    pixels = np.frombuffer(raw, np.uint8, frames * width * height * 3).reshape(frames, height, width, 3)
    if dtype == "uint8":
        return pixels
    if dtype == "float32":
        return pixels.astype(np.float32) / 255.0
    raise ValueError("dtype must be uint8 or float32")


def read_audio(
    path: str | Path,
    *,
    sample_rate: Optional[int] = None,
    channels: int = 2,
    ffmpeg: str = "ffmpeg",
):
    """The audio of a shot as `{"waveform": [channels, samples] float32, "sample_rate": int}`.

    The waveform is `[channels, samples]`, which is the shape a caller can reshape into whatever
    its own pipeline expects.
    """
    np = _numpy()

    command = [_tool(ffmpeg), "-v", "error", "-i", str(path), "-vn", "-f", "f32le", "-ac", str(channels)]
    if sample_rate:
        command += ["-ar", str(int(sample_rate))]
    raw = subprocess.run(command + ["-"], capture_output=True, check=True).stdout
    if not raw:
        raise HaishenError(f"{path} has no audio")
    samples = np.frombuffer(raw, np.float32)
    rate = int(sample_rate) if sample_rate else int(probe(path)["streams"][-1].get("sample_rate") or 0)
    return {"waveform": samples.reshape(channels, -1), "sample_rate": rate}

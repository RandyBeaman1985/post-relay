from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess

from PIL import Image


class ReelValidationError(ValueError):
    pass


@dataclass(frozen=True)
class ReelThumbnailResult:
    thumbnail_path: Path
    width: int
    height: int


def validate_reel_metadata(metadata: dict, *, max_size_bytes: int = 1_073_741_824) -> None:
    duration_ms = int(metadata.get("duration_ms") or 0)
    if duration_ms < 3000 or duration_ms > 90000:
        raise ReelValidationError("Reel duration must be between 3 and 90 seconds")
    width = int(metadata.get("width") or 0)
    height = int(metadata.get("height") or 0)
    if min(width, height) <= 0:
        raise ReelValidationError("Reel dimensions are required")
    if height < 720:
        raise ReelValidationError("Reel height must be at least 720 pixels")
    if height <= width and abs((width / max(height, 1)) - 1.0) > 0.05 and abs((width / max(height, 1)) - 0.8) > 0.05:
        raise ReelValidationError("Reel aspect ratio must be 9:16 preferred, or square/4:5")
    codec = str(metadata.get("codec") or "").lower()
    if codec not in {"h264", "avc1"}:
        raise ReelValidationError("Reel video codec must be H.264")
    container = str(metadata.get("container") or "").lower()
    if container not in {"mp4", "mov"}:
        raise ReelValidationError("Reel container must be MP4 or MOV")
    if int(metadata.get("bitrate") or 0) > 25_000_000:
        raise ReelValidationError("Reel bitrate must be 25Mbps or lower")
    size_bytes = int(metadata.get("size_bytes") or 0)
    if size_bytes and size_bytes > max_size_bytes:
        raise ReelValidationError("Reel file exceeds the configured maximum size")


def extract_reel_thumbnail(
    video_path: Path,
    thumbnail_path: Path,
    *,
    offset_seconds: float = 1.0,
    ffmpeg_path: str = "ffmpeg",
) -> ReelThumbnailResult:
    thumbnail_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            ffmpeg_path,
            "-y",
            "-ss",
            str(offset_seconds),
            "-i",
            video_path.as_posix(),
            "-frames:v",
            "1",
            thumbnail_path.as_posix(),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    with Image.open(thumbnail_path) as image:
        return ReelThumbnailResult(
            thumbnail_path=thumbnail_path,
            width=int(image.width),
            height=int(image.height),
        )

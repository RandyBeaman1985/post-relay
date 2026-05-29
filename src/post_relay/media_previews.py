from __future__ import annotations

from pathlib import Path
from typing import Optional

from PIL import Image, ImageOps

from post_relay.video_validation import extract_reel_thumbnail


def format_duration_ms(duration_ms: Optional[int]) -> Optional[str]:
    if duration_ms is None or duration_ms < 0:
        return None
    total_seconds = int(round(duration_ms / 1000))
    minutes, seconds = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def load_preview_image(
    source: Path,
    *,
    media_type: str,
    ffmpeg_path: str = "ffmpeg",
    thumbnail_offset_seconds: float = 1.0,
    video_thumbnail_path: Optional[Path] = None,
) -> Image.Image:
    if media_type == "video":
        if video_thumbnail_path is None:
            raise ValueError("video_thumbnail_path is required for video previews")
        extract_reel_thumbnail(
            source,
            video_thumbnail_path,
            offset_seconds=thumbnail_offset_seconds,
            ffmpeg_path=ffmpeg_path,
        )
        with Image.open(video_thumbnail_path) as image:
            return image.convert("RGB").copy()

    with Image.open(source) as image:
        return ImageOps.exif_transpose(image).convert("RGB").copy()

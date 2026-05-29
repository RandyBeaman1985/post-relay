from __future__ import annotations

from dataclasses import dataclass
from math import gcd
from pathlib import Path
import json
import subprocess
from typing import Iterable, List, Optional, TypedDict

from PIL import Image, UnidentifiedImageError

from post_relay.config import PostRelayConfig, PhotoSource


class LocalImageMetadata(TypedDict):
    media_type: str
    width: Optional[int]
    height: Optional[int]
    orientation: str
    aspect_ratio: Optional[str]
    date_taken: Optional[str]
    camera_model: Optional[str]
    lens_model: Optional[str]
    duration_ms: Optional[int]
    codec: Optional[str]
    bitrate: Optional[int]
    frame_rate: Optional[float]
    has_audio: Optional[bool]


@dataclass(frozen=True)
class ScannedMedia:
    path: Path
    source_name: str
    source_type: str
    source_confidence: float
    inferred_year: Optional[int]
    media_type: str = "image"
    width: Optional[int] = None
    height: Optional[int] = None
    orientation: str = "unknown"
    aspect_ratio: Optional[str] = None
    date_taken: Optional[str] = None
    camera_model: Optional[str] = None
    lens_model: Optional[str] = None
    duration_ms: Optional[int] = None
    codec: Optional[str] = None
    bitrate: Optional[int] = None
    frame_rate: Optional[float] = None
    has_audio: Optional[bool] = None

    @property
    def has_local_metadata(self) -> bool:
        return any(
            value is not None
            for value in (
                self.width,
                self.height,
                self.date_taken,
                self.camera_model,
                self.lens_model,
            )
        )


def scan_photo_sources(config: PostRelayConfig) -> List[ScannedMedia]:
    supported_extensions = {extension.lower() for extension in config.supported_image_extensions}
    supported_video_extensions = {extension.lower() for extension in config.supported_video_extensions}
    scanned: List[ScannedMedia] = []

    for source in config.photo_sources:
        if not source.enabled:
            continue
        scanned.extend(_scan_source(source, supported_extensions, supported_video_extensions, ffprobe_path=config.video.ffprobe_path))

    return sorted(scanned, key=lambda item: item.path.as_posix())


def _scan_source(
    source: PhotoSource,
    supported_extensions: Iterable[str],
    supported_video_extensions: Iterable[str],
    *,
    ffprobe_path: str,
) -> Iterable[ScannedMedia]:
    supported = set(supported_extensions)
    supported_videos = set(supported_video_extensions)
    if not source.root.exists():
        return []

    results: List[ScannedMedia] = []
    for path in source.root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in supported and path.suffix.lower() not in supported_videos:
            continue
        if path.suffix.lower() in supported_videos:
            metadata = _read_local_video_metadata(path, ffprobe_path=ffprobe_path)
        else:
            metadata = _read_local_image_metadata(path)
        results.append(
            ScannedMedia(
                path=path,
                source_name=source.name,
                source_type=source.source_type,
                source_confidence=source.reliability_score,
                inferred_year=_infer_year_from_path(path, source.root),
                **metadata,
            )
        )
    return results


def _infer_year_from_path(path: Path, root: Path) -> Optional[int]:
    try:
        relative_parts = path.relative_to(root).parts
    except ValueError:
        relative_parts = path.parts

    for part in relative_parts[:-1]:
        if len(part) == 4 and part.isdigit() and part.startswith("20"):
            return int(part)
    return None


def _read_local_image_metadata(path: Path) -> LocalImageMetadata:
    try:
        with Image.open(path) as image:
            width, height = image.size
            exif = image.getexif()
    except (OSError, UnidentifiedImageError):
        return {
            "media_type": "image",
            "width": None,
            "height": None,
            "orientation": "unknown",
            "aspect_ratio": None,
            "date_taken": None,
            "camera_model": None,
            "lens_model": None,
            "duration_ms": None,
            "codec": None,
            "bitrate": None,
            "frame_rate": None,
            "has_audio": None,
        }

    return {
        "media_type": "image",
        "width": width,
        "height": height,
        "orientation": _classify_orientation(width, height),
        "aspect_ratio": _format_aspect_ratio(width, height),
        "date_taken": _first_exif_value(exif, (36867, 306)),  # DateTimeOriginal, DateTime
        "camera_model": _first_exif_value(exif, (272,)),  # Model
        "lens_model": _first_exif_value(exif, (42036,)),  # LensModel
        "duration_ms": None,
        "codec": None,
        "bitrate": None,
        "frame_rate": None,
        "has_audio": None,
    }


def _read_local_video_metadata(path: Path, *, ffprobe_path: str) -> LocalImageMetadata:
    base: LocalImageMetadata = {
        "media_type": "video",
        "width": None,
        "height": None,
        "orientation": "unknown",
        "aspect_ratio": None,
        "date_taken": None,
        "camera_model": None,
        "lens_model": None,
        "duration_ms": None,
        "codec": None,
        "bitrate": None,
        "frame_rate": None,
        "has_audio": None,
    }
    try:
        result = subprocess.run(
            [
                ffprobe_path,
                "-v",
                "error",
                "-show_entries",
                "format=duration,bit_rate:stream=index,codec_type,codec_name,width,height,avg_frame_rate",
                "-of",
                "json",
                path.as_posix(),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        payload = json.loads(result.stdout or "{}")
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError):
        return base

    streams = payload.get("streams") or []
    video_stream = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    audio_stream = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    width = _optional_int(video_stream.get("width")) if isinstance(video_stream, dict) else None
    height = _optional_int(video_stream.get("height")) if isinstance(video_stream, dict) else None
    frame_rate = _parse_frame_rate(video_stream.get("avg_frame_rate")) if isinstance(video_stream, dict) else None
    bitrate = _optional_int((payload.get("format") or {}).get("bit_rate"))
    duration_seconds = _optional_float((payload.get("format") or {}).get("duration"))
    return {
        "media_type": "video",
        "width": width,
        "height": height,
        "orientation": _classify_orientation(width, height) if width and height else "unknown",
        "aspect_ratio": _format_aspect_ratio(width, height) if width and height else None,
        "date_taken": None,
        "camera_model": None,
        "lens_model": None,
        "duration_ms": int(duration_seconds * 1000) if duration_seconds is not None else None,
        "codec": str(video_stream.get("codec_name")) if isinstance(video_stream, dict) and video_stream.get("codec_name") else None,
        "bitrate": bitrate,
        "frame_rate": frame_rate,
        "has_audio": audio_stream is not None,
    }


def _classify_orientation(width: int, height: int) -> str:
    if width > height:
        return "landscape"
    if height > width:
        return "portrait"
    return "square"


def _format_aspect_ratio(width: int, height: int) -> str:
    divisor = gcd(width, height)
    return f"{width // divisor}:{height // divisor}"


def _first_exif_value(exif, tag_ids: tuple[int, ...]) -> Optional[str]:
    for tag_id in tag_ids:
        value = exif.get(tag_id)
        if value:
            return str(value).strip()
    return None


def _optional_int(value) -> Optional[int]:
    if value in (None, ""):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _optional_float(value) -> Optional[float]:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_frame_rate(value) -> Optional[float]:
    if not value:
        return None
    text = str(value)
    if "/" in text:
        left, right = text.split("/", 1)
        try:
            numerator = float(left)
            denominator = float(right)
        except ValueError:
            return None
        if denominator == 0:
            return None
        return numerator / denominator
    return _optional_float(text)

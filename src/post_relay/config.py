from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

import yaml
from pydantic import BaseModel, Field


class PhotoSource(BaseModel):
    """A configured source of candidate media."""

    name: str
    root: Path
    source_type: Literal["processed_folder", "immich", "manual"] = "processed_folder"
    enabled: bool = True
    reliability_score: float = Field(default=1.0, ge=0.0, le=1.0)


class ReviewArtifactsConfig(BaseModel):
    """Local review artifact generation settings."""

    root: Path = Path("data/review_artifacts")
    thumbnail_max_px: int = Field(default=1600, ge=1)
    contact_sheet_columns: int = Field(default=3, ge=1)
    mode: Literal["local", "r2", "both"] = "local"


class PublishExportsConfig(BaseModel):
    """Local publish-ready export generation settings."""

    root: Path = Path("data/publish_exports")
    contact_sheet_thumbnail_max_px: int = Field(default=360, ge=1)
    contact_sheet_columns: int = Field(default=3, ge=1)


class R2StagingConfig(BaseModel):
    """Cloudflare R2 staging settings for temporary publish/review objects."""

    enabled: bool = False
    bucket: Optional[str] = None
    endpoint_url: Optional[str] = None
    public_base_url: Optional[str] = None
    prefix: str = "post-relay/staging"
    default_ttl_hours: int = Field(default=72, ge=1)
    cleanup_after_publish: bool = True
    account_id_env: str = "POST_RELAY_R2_ACCOUNT_ID"
    access_key_id_env: str = "POST_RELAY_R2_ACCESS_KEY_ID"
    secret_access_key_env: str = "POST_RELAY_R2_SECRET_ACCESS_KEY"


class VisionConfig(BaseModel):
    """Local vision-scoring settings."""

    enabled: bool = True
    default_model: str = "basic_local_v1"
    batch_size: int = Field(default=32, ge=1)
    device: Literal["auto", "cpu", "mps", "cuda"] = "auto"
    near_dup_threshold: float = Field(default=0.92, ge=0.0, le=1.0)
    model_cache_dir: Path = Path("~/.cache/post-relay/models").expanduser()


class WebUiConfig(BaseModel):
    """Local browser review settings."""

    default_port_range: tuple[int, int] = (8000, 9000)
    shutdown_grace_seconds: int = Field(default=5, ge=1)
    session_token_ttl_minutes: int = Field(default=30, ge=1)


class VideoConfig(BaseModel):
    """Local video/reel processing settings."""

    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    thumbnail_default_offset_seconds: float = Field(default=1.0, ge=0.0)
    max_size_bytes: int = Field(default=1_073_741_824, ge=1)
    reel_polling_interval_seconds: int = Field(default=5, ge=0)
    reel_polling_max_seconds: int = Field(default=300, ge=1)


class LightroomConfig(BaseModel):
    """Local Lightroom Classic integration settings."""

    default_catalog: Optional[Path] = None
    default_collection: Optional[str] = None
    watch_interval_seconds: int = Field(default=60, ge=1)
    allow_locked_catalog_read: bool = False


class AutonomousConfig(BaseModel):
    """Autonomous draft-loop settings."""

    default_trust_mode: Literal["manual", "draft_only", "draft_and_schedule", "full"] = "manual"
    tick_interval_seconds: int = Field(default=3600, ge=1)
    escalation_channel: Literal["discord_dm", "email", "none"] = "discord_dm"
    kill_switch_file: Path = Path("data/auto.killswitch")


class PostRelayConfig(BaseModel):
    """Runtime configuration for Post Relay."""

    photo_sources: List[PhotoSource] = Field(default_factory=list)
    supported_image_extensions: List[str] = Field(
        default_factory=lambda: [".jpg", ".jpeg", ".png", ".heic", ".tif", ".tiff"]
    )
    supported_video_extensions: List[str] = Field(
        default_factory=lambda: [".mp4", ".mov", ".m4v"]
    )
    review_artifacts: ReviewArtifactsConfig = Field(default_factory=ReviewArtifactsConfig)
    publish_exports: PublishExportsConfig = Field(default_factory=PublishExportsConfig)
    r2_staging: R2StagingConfig = Field(default_factory=R2StagingConfig)
    vision: VisionConfig = Field(default_factory=VisionConfig)
    web_ui: WebUiConfig = Field(default_factory=WebUiConfig)
    video: VideoConfig = Field(default_factory=VideoConfig)
    lightroom: LightroomConfig = Field(default_factory=LightroomConfig)
    autonomous: AutonomousConfig = Field(default_factory=AutonomousConfig)


def load_config(path: Path) -> PostRelayConfig:
    """Load Post Relay configuration from a YAML file."""
    data = _read_yaml_mapping(path)
    sources = data.get("photo_sources", [])
    normalized_sources = []
    for source in sources:
        normalized = dict(source)
        if "root" in normalized:
            normalized["root"] = Path(str(normalized["root"])).expanduser()
        normalized_sources.append(normalized)
    data["photo_sources"] = normalized_sources
    if "review_artifacts" in data and "root" in data["review_artifacts"]:
        data["review_artifacts"] = dict(data["review_artifacts"])
        data["review_artifacts"]["root"] = Path(str(data["review_artifacts"]["root"])).expanduser()
    if "publish_exports" in data and "root" in data["publish_exports"]:
        data["publish_exports"] = dict(data["publish_exports"])
        data["publish_exports"]["root"] = Path(str(data["publish_exports"]["root"])).expanduser()
    if "vision" in data and "model_cache_dir" in data["vision"]:
        data["vision"] = dict(data["vision"])
        data["vision"]["model_cache_dir"] = Path(str(data["vision"]["model_cache_dir"])).expanduser()
    if "lightroom" in data and "default_catalog" in data["lightroom"] and data["lightroom"]["default_catalog"]:
        data["lightroom"] = dict(data["lightroom"])
        data["lightroom"]["default_catalog"] = Path(str(data["lightroom"]["default_catalog"])).expanduser()
    if "autonomous" in data and "kill_switch_file" in data["autonomous"]:
        data["autonomous"] = dict(data["autonomous"])
        data["autonomous"]["kill_switch_file"] = Path(str(data["autonomous"]["kill_switch_file"])).expanduser()
    return PostRelayConfig(**data)


def _read_yaml_mapping(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as file:
        data = yaml.safe_load(file) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Config file must contain a YAML mapping: {path}")
    return data

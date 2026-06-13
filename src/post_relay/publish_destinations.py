from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
import json
import mimetypes
import os
from pathlib import Path
import time
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence
from urllib import error, parse, request

from PIL import Image, ImageOps

from post_relay.analytics_feedback import record_published_post_snapshot
from post_relay.config import PostRelayConfig, load_config
from post_relay.meta_graph import MetaGraphClient, MetaGraphConfigError, MetaGraphRequestError, load_meta_graph_config
from post_relay.publish_exports import list_publish_export_media_paths
from post_relay.publishing import (
    DraftNotFound,
    DraftNotReadyForImagePublish,
    PublishValidationError,
    UnsupportedPublishDraft,
    _enforce_publish_schedule,
    _resolved_location_id,
    _sanitize_url,
    _validate_carousel_ready_draft,
    _validate_reel_ready_draft,
    _validate_single_image_ready_draft,
    resolve_staged_r2_publish_image_urls,
)
from post_relay.r2_staging import R2StagingConfigError
from post_relay.repository import (
    create_publish_attempt,
    get_draft,
    list_candidate_group_photo_paths,
    list_draft_publish_destinations,
    list_publish_attempts,
    update_draft_status,
    upsert_draft_publish_destinations,
)
from post_relay.state import DraftState, transition_draft_state
from post_relay.tunnel_staging import (
    TunnelSessionNotFound,
    resolve_tunnel_publish_image_urls,
    tunnel_lock_path_for_db,
)


DESTINATION_META = "meta"
DESTINATION_THREADS = "threads"
DESTINATION_BLUESKY = "bluesky"
DESTINATION_MASTODON = "mastodon"
SUPPORTED_DESTINATIONS = (
    DESTINATION_META,
    DESTINATION_THREADS,
    DESTINATION_BLUESKY,
    DESTINATION_MASTODON,
)
DEFAULT_DESTINATIONS = (DESTINATION_META,)
META_CAPTION_LIMIT = 2200
THREADS_CAPTION_LIMIT = 500
BLUESKY_CAPTION_LIMIT = 300
DEFAULT_MASTODON_CAPTION_LIMIT = 500
BLUESKY_IMAGE_MAX_BYTES = 1_000_000
BLUESKY_MAX_IMAGES = 4
THREADS_BASE_URL = "https://graph.threads.net"
BLUESKY_SERVICE = "https://bsky.social"
BLUESKY_CREATE_SESSION_PATH = "/xrpc/com.atproto.server.createSession"
BLUESKY_GET_SESSION_PATH = "/xrpc/com.atproto.server.getSession"
BLUESKY_UPLOAD_BLOB_PATH = "/xrpc/com.atproto.repo.uploadBlob"
BLUESKY_CREATE_RECORD_PATH = "/xrpc/com.atproto.repo.createRecord"
MASTODON_INSTANCE_PATH = "/api/v2/instance"
MASTODON_VERIFY_CREDENTIALS_PATH = "/api/v1/accounts/verify_credentials"
MASTODON_UPLOAD_MEDIA_PATH = "/api/v2/media"
MASTODON_GET_MEDIA_PATH = "/api/v1/media"
MASTODON_POST_STATUS_PATH = "/api/v1/statuses"


class DestinationConfigError(ValueError):
    pass


class DestinationPublishError(RuntimeError):
    pass


@dataclass(frozen=True)
class ThreadsConfig:
    access_token: str
    user_id: str
    base_url: str = THREADS_BASE_URL


@dataclass(frozen=True)
class BlueskyConfig:
    handle: str
    app_password: str
    service_url: str = BLUESKY_SERVICE


@dataclass(frozen=True)
class MastodonConfig:
    instance_url: str
    access_token: str


@dataclass(frozen=True)
class PublishMediaAsset:
    source_path: str
    upload_path: str
    media_type: str
    width: Optional[int]
    height: Optional[int]


@dataclass(frozen=True)
class DestinationPlanItem:
    destination: str
    enabled: bool
    ready: bool
    adapted_caption: str
    media_count: int
    validation_message: str


@dataclass(frozen=True)
class MultiDestinationPlan:
    draft_id: int
    destinations: list[DestinationPlanItem]
    public_url_source: str

    def to_text(self) -> str:
        lines = [
            "Multi-destination publish plan",
            f"Post ID: {self.draft_id}",
            f"Public URL source: {self.public_url_source}",
            "Destinations:",
        ]
        for item in self.destinations:
            lines.append(
                f"  - {item.destination}: {'ready' if item.ready else 'blocked'} "
                f"(media={item.media_count}, caption_chars={len(item.adapted_caption)})"
            )
            lines.append(f"    {item.validation_message}")
        lines.append("No publishing endpoints were called.")
        return "\n".join(lines)


@dataclass(frozen=True)
class CredentialTestResult:
    destination: str
    ok: bool
    message: str

    def to_text(self) -> str:
        return f"{self.destination}: {'ok' if self.ok else 'failed'} — {self.message}"


@dataclass(frozen=True)
class MultiDestinationCredentialReport:
    results: list[CredentialTestResult]

    def to_text(self) -> str:
        lines = ["Destination credential test"]
        lines.extend(f"- {item.to_text()}" for item in self.results)
        return "\n".join(lines)


@dataclass(frozen=True)
class DestinationPublishResult:
    destination: str
    status: str
    caption: str
    image_url: Optional[str] = None
    image_urls: Optional[list[str]] = None
    published_media_id: Optional[str] = None
    published_url: Optional[str] = None
    status_message: Optional[str] = None


@dataclass(frozen=True)
class MultiDestinationPublishResult:
    draft_id: int
    final_status: str
    results: list[DestinationPublishResult]

    def to_text(self) -> str:
        lines = [
            "Multi-destination publish result",
            f"Post ID: {self.draft_id}",
            f"Final status: {self.final_status}",
            "Destinations:",
        ]
        for item in self.results:
            lines.append(f"  - {item.destination}: {item.status}")
            if item.published_media_id:
                lines.append(f"    Published ID: {item.published_media_id}")
            if item.published_url:
                lines.append(f"    Published URL: {item.published_url}")
            if item.status_message:
                lines.append(f"    Message: {item.status_message}")
        return "\n".join(lines)


def normalize_destinations(raw: Sequence[str]) -> list[str]:
    normalized: list[str] = []
    for value in raw:
        for piece in value.split(","):
            destination = piece.strip().lower()
            if not destination:
                continue
            if destination not in SUPPORTED_DESTINATIONS:
                raise DestinationConfigError(f"Unsupported destination: {destination}")
            if destination not in normalized:
                normalized.append(destination)
    return normalized or list(DEFAULT_DESTINATIONS)


def resolve_enabled_destinations(connection, draft_id: int) -> list[str]:
    if get_draft(connection, draft_id) is None:
        raise DraftNotFound(f"Post {draft_id} was not found")
    configured = [item.destination for item in list_draft_publish_destinations(connection, draft_id) if item.enabled]
    return configured or list(DEFAULT_DESTINATIONS)


def set_enabled_destinations(connection, draft_id: int, *, destinations: Sequence[str]) -> list[str]:
    if get_draft(connection, draft_id) is None:
        raise DraftNotFound(f"Post {draft_id} was not found")
    normalized = normalize_destinations(destinations)
    upsert_draft_publish_destinations(connection, draft_id, destinations=normalized)
    connection.commit()
    return normalized


def render_publish_attempt_status(connection, draft_id: int) -> str:
    attempts = list_publish_attempts(connection, draft_id)
    if not attempts:
        return f"No publish attempts recorded for post #{draft_id}."
    latest_by_destination: dict[str, Any] = {}
    for attempt in attempts:
        latest_by_destination[attempt.destination] = attempt
    lines = [f"Publish status for post #{draft_id}"]
    for destination in SUPPORTED_DESTINATIONS:
        attempt = latest_by_destination.get(destination)
        if attempt is None:
            continue
        lines.append(f"- {destination}: {attempt.status}")
        if attempt.published_media_id:
            lines.append(f"  Published ID: {attempt.published_media_id}")
        if attempt.published_url:
            lines.append(f"  Published URL: {attempt.published_url}")
        if attempt.status_message:
            lines.append(f"  Message: {attempt.status_message}")
    return "\n".join(lines)


def test_destination_credentials(
    *,
    destinations: Sequence[str],
    env_file: Optional[Path],
) -> MultiDestinationCredentialReport:
    results: list[CredentialTestResult] = []
    for destination in normalize_destinations(destinations):
        try:
            if destination == DESTINATION_META:
                config = load_meta_graph_config(env_file=env_file)
                client = MetaGraphClient(config)
                validation = client.validate_readonly_access()
                results.append(
                    CredentialTestResult(
                        destination=destination,
                        ok=True,
                        message=f"page={validation.page_id}, instagram_account={validation.instagram_account_id}",
                    )
                )
            elif destination == DESTINATION_THREADS:
                client = ThreadsClient(load_threads_config(env_file=env_file))
                profile = client.get_profile()
                quota = client.get_publishing_quota()
                results.append(
                    CredentialTestResult(
                        destination=destination,
                        ok=True,
                        message=f"profile={profile.get('id') or 'me'}, quota_remaining={_threads_quota_remaining(quota)}",
                    )
                )
            elif destination == DESTINATION_BLUESKY:
                client = BlueskyClient(load_bluesky_config(env_file=env_file))
                session = client.create_session()
                profile = client.get_session(access_jwt=str(session["accessJwt"]))
                results.append(
                    CredentialTestResult(
                        destination=destination,
                        ok=True,
                        message=f"handle={profile.get('handle') or session.get('handle')}",
                    )
                )
            elif destination == DESTINATION_MASTODON:
                client = MastodonClient(load_mastodon_config(env_file=env_file))
                account = client.verify_credentials()
                instance = client.get_instance()
                results.append(
                    CredentialTestResult(
                        destination=destination,
                        ok=True,
                        message=(
                            f"acct={account.get('acct') or account.get('username')}, "
                            f"max_chars={_mastodon_status_char_limit(instance)}"
                        ),
                    )
                )
        except (DestinationConfigError, DestinationPublishError, MetaGraphConfigError, MetaGraphRequestError) as error:
            results.append(CredentialTestResult(destination=destination, ok=False, message=str(error)))
    return MultiDestinationCredentialReport(results)


def build_multi_destination_plan(
    connection,
    draft_id: int,
    *,
    db_path: Path,
    config_path: Path,
    env_file: Optional[Path],
    from_tunnel: bool = False,
    from_staged_r2: bool = False,
) -> MultiDestinationPlan:
    draft = _validate_multi_destination_draft(connection, draft_id)
    selected_destinations = resolve_enabled_destinations(connection, draft_id)
    loaded_config = load_config(config_path) if config_path.exists() else PostRelayConfig()
    assets = _resolve_publish_media_assets(connection, draft_id, loaded_config)
    public_urls, public_url_source = _resolve_public_media_urls(
        connection,
        draft,
        db_path=db_path,
        config=loaded_config,
        from_tunnel=from_tunnel,
        from_staged_r2=from_staged_r2,
    )
    plan_items = [
        _build_destination_plan_item(
            connection,
            draft,
            destination=destination,
            assets=assets,
            public_urls=public_urls,
            env_file=env_file,
        )
        for destination in selected_destinations
    ]
    return MultiDestinationPlan(
        draft_id=draft_id,
        destinations=plan_items,
        public_url_source=public_url_source,
    )


def execute_multi_destination_publish(
    connection,
    draft_id: int,
    *,
    db_path: Path,
    config_path: Path,
    env_file: Optional[Path],
    from_tunnel: bool = False,
    from_staged_r2: bool = False,
    now: Optional[str] = None,
    publisher_overrides: Optional[Mapping[str, Callable[..., DestinationPublishResult]]] = None,
) -> MultiDestinationPublishResult:
    draft = _validate_multi_destination_draft(connection, draft_id)
    _enforce_publish_schedule(draft, now=now, publish_now=False)
    plan = build_multi_destination_plan(
        connection,
        draft_id,
        db_path=db_path,
        config_path=config_path,
        env_file=env_file,
        from_tunnel=from_tunnel,
        from_staged_r2=from_staged_r2,
    )
    loaded_config = load_config(config_path) if config_path.exists() else PostRelayConfig()
    assets = _resolve_publish_media_assets(connection, draft_id, loaded_config)
    public_urls, _public_url_source = _resolve_public_media_urls(
        connection,
        draft,
        db_path=db_path,
        config=loaded_config,
        from_tunnel=from_tunnel,
        from_staged_r2=from_staged_r2,
    )
    location_id = _resolved_location_id(connection, draft.id)
    update_draft_status(
        connection,
        draft.id,
        transition_draft_state(DraftState(draft.status), DraftState.POSTING).value,
    )
    connection.commit()

    results: list[DestinationPublishResult] = []
    runnable = [item for item in plan.destinations if item.ready]
    blocked = [item for item in plan.destinations if not item.ready]
    for item in blocked:
        results.append(
            DestinationPublishResult(
                destination=item.destination,
                status="failed",
                caption=item.adapted_caption,
                status_message=item.validation_message,
            )
        )

    workers = min(len(runnable), 4) if runnable else 0
    if workers:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_map = {
                executor.submit(
                    _publish_one_destination,
                    destination=item.destination,
                    draft=draft,
                    caption=item.adapted_caption,
                    assets=assets,
                    public_urls=public_urls,
                    location_id=location_id,
                    env_file=env_file,
                    publisher_overrides=publisher_overrides,
                ): item.destination
                for item in runnable
            }
            for future in as_completed(future_map):
                destination = future_map[future]
                try:
                    results.append(future.result())
                except Exception as error:  # pragma: no cover - defensive fallback
                    results.append(
                        DestinationPublishResult(
                            destination=destination,
                            status="failed",
                            caption=next(item.adapted_caption for item in runnable if item.destination == destination),
                            status_message=str(error),
                        )
                    )

    ordered_results = sorted(results, key=lambda item: SUPPORTED_DESTINATIONS.index(item.destination))
    for item in ordered_results:
        create_publish_attempt(
            connection,
            draft_id=draft.id,
            destination=item.destination,
            post_type=draft.post_type,
            image_url=item.image_url,
            caption=item.caption,
            status=item.status,
            published_media_id=item.published_media_id,
            published_url=item.published_url,
            status_message=item.status_message,
            image_urls=item.image_urls,
        )
        if item.destination == DESTINATION_META and item.status == "published":
            record_published_post_snapshot(connection, draft.id)
    successful_destinations = [item for item in ordered_results if item.status == "published"]
    final_state = DraftState.POSTED.value if successful_destinations else DraftState.FAILED.value
    update_draft_status(connection, draft.id, final_state)
    connection.commit()
    return MultiDestinationPublishResult(draft_id=draft.id, final_status=final_state, results=ordered_results)


def adapt_caption_for_destination(caption: str, *, destination: str, mastodon_limit: int = DEFAULT_MASTODON_CAPTION_LIMIT) -> str:
    limit = {
        DESTINATION_META: META_CAPTION_LIMIT,
        DESTINATION_THREADS: THREADS_CAPTION_LIMIT,
        DESTINATION_BLUESKY: BLUESKY_CAPTION_LIMIT,
        DESTINATION_MASTODON: mastodon_limit,
    }[destination]
    return _truncate_caption(caption.strip(), max_chars=limit)


def prepare_bluesky_image_bytes(path: Path) -> tuple[bytes, str]:
    raw = path.read_bytes()
    guessed = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    if len(raw) <= BLUESKY_IMAGE_MAX_BYTES and guessed in {"image/jpeg", "image/png", "image/webp"}:
        return raw, guessed
    with Image.open(path) as image:
        output = ImageOps.exif_transpose(image).convert("RGB")
        quality = 90
        while quality >= 45:
            buffer = BytesIO()
            output.save(buffer, format="JPEG", quality=quality, optimize=True)
            if buffer.tell() <= BLUESKY_IMAGE_MAX_BYTES:
                return buffer.getvalue(), "image/jpeg"
            quality -= 5
    buffer = BytesIO()
    output.thumbnail((1600, 1600))
    output.save(buffer, format="JPEG", quality=70, optimize=True)
    if buffer.tell() > BLUESKY_IMAGE_MAX_BYTES:
        raise DestinationPublishError(f"Unable to resize {path.as_posix()} under Bluesky's 1 MB limit")
    return buffer.getvalue(), "image/jpeg"


def _build_destination_plan_item(
    connection,
    draft,
    *,
    destination: str,
    assets: Sequence[PublishMediaAsset],
    public_urls: Optional[list[str]],
    env_file: Optional[Path],
) -> DestinationPlanItem:
    caption = adapt_caption_for_destination(
        draft.caption or "",
        destination=destination,
    )
    try:
        _validate_destination_requirements(
            connection,
            draft,
            destination=destination,
            assets=assets,
            public_urls=public_urls,
            env_file=env_file,
            caption=caption,
        )
        return DestinationPlanItem(
            destination=destination,
            enabled=True,
            ready=True,
            adapted_caption=caption,
            media_count=len(assets),
            validation_message="Ready to publish.",
        )
    except (DestinationConfigError, UnsupportedPublishDraft, DraftNotReadyForImagePublish, DraftNotFound) as error:
        return DestinationPlanItem(
            destination=destination,
            enabled=True,
            ready=False,
            adapted_caption=caption,
            media_count=len(assets),
            validation_message=str(error),
        )


def _publish_one_destination(
    *,
    destination: str,
    draft,
    caption: str,
    assets: Sequence[PublishMediaAsset],
    public_urls: Optional[list[str]],
    location_id: Optional[str],
    env_file: Optional[Path],
    publisher_overrides: Optional[Mapping[str, Callable[..., DestinationPublishResult]]],
) -> DestinationPublishResult:
    if publisher_overrides and destination in publisher_overrides:
        return publisher_overrides[destination](draft=draft, caption=caption, assets=assets, public_urls=public_urls)
    if destination == DESTINATION_META:
        return _publish_meta_destination(
            draft=draft,
            caption=caption,
            public_urls=public_urls,
            location_id=location_id,
            env_file=env_file,
        )
    if destination == DESTINATION_THREADS:
        return _publish_threads_destination(draft=draft, caption=caption, public_urls=public_urls, env_file=env_file)
    if destination == DESTINATION_BLUESKY:
        return _publish_bluesky_destination(draft=draft, caption=caption, assets=assets, env_file=env_file)
    if destination == DESTINATION_MASTODON:
        return _publish_mastodon_destination(draft=draft, caption=caption, assets=assets, env_file=env_file)
    raise DestinationPublishError(f"Unsupported destination: {destination}")


def _publish_meta_destination(
    *,
    draft,
    caption: str,
    public_urls: Optional[list[str]],
    location_id: Optional[str],
    env_file: Optional[Path],
) -> DestinationPublishResult:
    if not public_urls:
        raise DestinationPublishError("Meta publishing requires public media URLs.")
    config = load_meta_graph_config(env_file=env_file)
    if not config.instagram_account_id:
        raise DestinationPublishError("POST_RELAY_INSTAGRAM_ACCOUNT_ID or INSTAGRAM_ACCOUNT_ID is required for Meta publishing.")
    client = MetaGraphClient(config)
    if draft.post_type == "single_image":
        container = client.create_image_container(config.instagram_account_id, image_url=public_urls[0], caption=caption, location_id=location_id)
        container_id = str(container.get("id") or "")
        _poll_status(lambda value: client.get_media_container_status(value), container_id)
        published = client.publish_media(config.instagram_account_id, creation_id=container_id)
        return DestinationPublishResult(
            destination=DESTINATION_META,
            status="published",
            caption=caption,
            image_url=_sanitize_url(public_urls[0]),
            image_urls=[_sanitize_url(public_urls[0])],
            published_media_id=str(published.get("id") or ""),
        )
    if draft.post_type == "carousel":
        child_ids = [
            str(client.create_carousel_item_container(config.instagram_account_id, image_url=url).get("id") or "")
            for url in public_urls
        ]
        container = client.create_carousel_container(
            config.instagram_account_id,
            child_container_ids=child_ids,
            caption=caption,
            location_id=location_id,
        )
        container_id = str(container.get("id") or "")
        _poll_status(lambda value: client.get_media_container_status(value), container_id)
        published = client.publish_media(config.instagram_account_id, creation_id=container_id)
        return DestinationPublishResult(
            destination=DESTINATION_META,
            status="published",
            caption=caption,
            image_urls=[_sanitize_url(item) for item in public_urls],
            published_media_id=str(published.get("id") or ""),
        )
    if draft.post_type == "reel":
        container = client.create_reel_container(config.instagram_account_id, video_url=public_urls[0], caption=caption)
        container_id = str(container.get("id") or "")
        _poll_status(lambda value: client.get_media_container_status(value), container_id)
        published = client.publish_media(config.instagram_account_id, creation_id=container_id)
        return DestinationPublishResult(
            destination=DESTINATION_META,
            status="published",
            caption=caption,
            image_url=_sanitize_url(public_urls[0]),
            image_urls=[_sanitize_url(public_urls[0])],
            published_media_id=str(published.get("id") or ""),
        )
    raise DestinationPublishError(f"Unsupported Meta draft type: {draft.post_type}")


def _publish_threads_destination(
    *,
    draft,
    caption: str,
    public_urls: Optional[list[str]],
    env_file: Optional[Path],
) -> DestinationPublishResult:
    if not public_urls:
        raise DestinationPublishError("Threads publishing requires public media URLs.")
    client = ThreadsClient(load_threads_config(env_file=env_file))
    if draft.post_type == "single_image":
        container_id = client.create_image_container(public_urls[0], text=caption, alt_text=draft.alt_text)
    elif draft.post_type == "carousel":
        child_ids = [client.create_carousel_item(url, alt_text=draft.alt_text) for url in public_urls]
        container_id = client.create_carousel_container(child_ids, text=caption)
    elif draft.post_type == "reel":
        container_id = client.create_video_container(public_urls[0], text=caption, alt_text=draft.alt_text)
    else:
        raise DestinationPublishError(f"Unsupported Threads draft type: {draft.post_type}")
    _poll_status(lambda value: client.get_container_status(value), container_id, status_field="status")
    published_id = client.publish_container(container_id)
    details = client.get_post_details(published_id)
    return DestinationPublishResult(
        destination=DESTINATION_THREADS,
        status="published",
        caption=caption,
        image_url=_sanitize_url(public_urls[0]) if len(public_urls) == 1 else None,
        image_urls=[_sanitize_url(item) for item in public_urls],
        published_media_id=published_id,
        published_url=str(details.get("permalink") or ""),
    )


def _publish_bluesky_destination(
    *,
    draft,
    caption: str,
    assets: Sequence[PublishMediaAsset],
    env_file: Optional[Path],
) -> DestinationPublishResult:
    client = BlueskyClient(load_bluesky_config(env_file=env_file))
    session = client.create_session()
    access_jwt = str(session["accessJwt"])
    did = str(session["did"])
    handle = str(session.get("handle") or "")
    created_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    record: dict[str, Any] = {
        "$type": "app.bsky.feed.post",
        "text": caption,
        "createdAt": created_at,
    }
    if assets and assets[0].media_type == "video":
        blob = client.upload_blob(access_jwt=access_jwt, content=Path(assets[0].upload_path).read_bytes(), mime_type=_guess_mime_type(Path(assets[0].upload_path)))
        record["embed"] = {"$type": "app.bsky.embed.video", "video": blob}
    elif assets:
        images = []
        for asset in assets:
            content, mime_type = prepare_bluesky_image_bytes(Path(asset.upload_path))
            blob = client.upload_blob(access_jwt=access_jwt, content=content, mime_type=mime_type)
            image_entry: dict[str, Any] = {
                "alt": draft.alt_text or "",
                "image": blob,
            }
            if asset.width and asset.height:
                image_entry["aspectRatio"] = {"width": asset.width, "height": asset.height}
            images.append(image_entry)
        record["embed"] = {"$type": "app.bsky.embed.images", "images": images}
    created = client.create_record(access_jwt=access_jwt, did=did, record=record)
    uri = str(created.get("uri") or "")
    rkey = uri.rsplit("/", 1)[-1] if "/" in uri else uri
    published_url = f"https://bsky.app/profile/{handle}/post/{rkey}" if handle and rkey else ""
    return DestinationPublishResult(
        destination=DESTINATION_BLUESKY,
        status="published",
        caption=caption,
        published_media_id=uri,
        published_url=published_url,
    )


def _publish_mastodon_destination(
    *,
    draft,
    caption: str,
    assets: Sequence[PublishMediaAsset],
    env_file: Optional[Path],
) -> DestinationPublishResult:
    client = MastodonClient(load_mastodon_config(env_file=env_file))
    media_ids = []
    for asset in assets:
        upload = client.upload_media(
            filename=Path(asset.upload_path).name,
            content=Path(asset.upload_path).read_bytes(),
            mime_type=_guess_mime_type(Path(asset.upload_path)),
            description=draft.alt_text or None,
        )
        media_id = str(upload.get("id") or "")
        if upload.get("url") is None:
            upload = _poll_mastodon_media(client, media_id)
        media_ids.append(media_id)
    status = client.post_status(caption, media_ids=media_ids)
    return DestinationPublishResult(
        destination=DESTINATION_MASTODON,
        status="published",
        caption=caption,
        published_media_id=str(status.get("id") or ""),
        published_url=str(status.get("url") or ""),
    )


def _validate_multi_destination_draft(connection, draft_id: int):
    draft = get_draft(connection, draft_id)
    if draft is None:
        raise DraftNotFound(f"Post {draft_id} was not found")
    if draft.post_type == "single_image":
        return _validate_single_image_ready_draft(connection, draft_id)
    if draft.post_type == "carousel":
        return _validate_carousel_ready_draft(
            connection,
            draft_id,
            image_urls=["https://example.invalid"] * len(list_candidate_group_photo_paths(connection, draft.candidate_group_id)),
        )
    if draft.post_type == "reel":
        return _validate_reel_ready_draft(connection, draft_id)
    raise UnsupportedPublishDraft(f"Unsupported multi-destination draft type: {draft.post_type}")


def _validate_destination_requirements(
    connection,
    draft,
    *,
    destination: str,
    assets: Sequence[PublishMediaAsset],
    public_urls: Optional[list[str]],
    env_file: Optional[Path],
    caption: str,
) -> None:
    if not caption:
        raise UnsupportedPublishDraft("A non-empty caption is required before publishing.")
    if destination == DESTINATION_META:
        load_meta_graph_config(env_file=env_file)
        if draft.post_type in {"single_image", "reel"} and (not public_urls or len(public_urls) != 1):
            raise UnsupportedPublishDraft("Meta publishing requires one public URL for single-image and reel posts.")
        if draft.post_type == "carousel":
            if not public_urls or len(public_urls) < 2:
                raise UnsupportedPublishDraft("Meta carousel publishing requires public URLs for all selected media.")
            if len(public_urls) > 10:
                raise UnsupportedPublishDraft("Meta carousel publishing supports at most ten items.")
        return
    if destination == DESTINATION_THREADS:
        load_threads_config(env_file=env_file)
        if draft.post_type in {"single_image", "reel"} and (not public_urls or len(public_urls) != 1):
            raise UnsupportedPublishDraft("Threads publishing requires one public URL for single-image and reel posts.")
        if draft.post_type == "carousel":
            if not public_urls or len(public_urls) < 2:
                raise UnsupportedPublishDraft("Threads carousel publishing requires public URLs for all selected media.")
            if len(public_urls) > 20:
                raise UnsupportedPublishDraft("Threads carousel publishing supports at most twenty items.")
        return
    if destination == DESTINATION_BLUESKY:
        load_bluesky_config(env_file=env_file)
        if draft.post_type == "carousel" and len(assets) > BLUESKY_MAX_IMAGES:
            raise UnsupportedPublishDraft("Bluesky supports at most four images per post.")
        if sum(1 for asset in assets if asset.media_type == "video") > 1:
            raise UnsupportedPublishDraft("Bluesky multi-media publishing supports at most one video.")
        if assets and assets[0].media_type == "video" and len(assets) != 1:
            raise UnsupportedPublishDraft("Bluesky does not support mixing a video with other media in one post.")
        return
    if destination == DESTINATION_MASTODON:
        load_mastodon_config(env_file=env_file)
        if len(assets) > BLUESKY_MAX_IMAGES:
            raise UnsupportedPublishDraft("Mastodon supports at most four media attachments per status.")
        if sum(1 for asset in assets if asset.media_type == "video") > 1:
            raise UnsupportedPublishDraft("Mastodon supports at most one video attachment per status.")
        if assets and assets[0].media_type == "video" and len(assets) != 1:
            raise UnsupportedPublishDraft("Mastodon does not support mixing a video with other media in one status.")
        return
    raise DestinationConfigError(f"Unsupported destination: {destination}")


def _resolve_publish_media_assets(connection, draft_id: int, config: PostRelayConfig) -> list[PublishMediaAsset]:
    draft = get_draft(connection, draft_id)
    assert draft is not None
    selected_paths = list_candidate_group_photo_paths(connection, draft.candidate_group_id)
    export_paths = []
    if draft.post_type != "reel":
        export_paths = list_publish_export_media_paths(draft_id, config.publish_exports.root)
    use_exports = len(export_paths) == len(selected_paths) and len(export_paths) > 0
    rows = connection.execute(
        f"""
        select local_file_path, media_type, width, height
        from photos
        where local_file_path in ({",".join("?" for _ in selected_paths)})
        """,
        tuple(selected_paths),
    ).fetchall()
    metadata_by_path = {
        str(row[0]): (
            str(row[1] or "image"),
            int(row[2]) if row[2] is not None else None,
            int(row[3]) if row[3] is not None else None,
        )
        for row in rows
    }
    assets: list[PublishMediaAsset] = []
    for index, source_path in enumerate(selected_paths):
        upload_path = export_paths[index] if use_exports else source_path
        media_type, width, height = metadata_by_path[source_path]
        if upload_path != source_path and media_type == "image" and Path(upload_path).exists():
            with Image.open(upload_path) as exported:
                adjusted = ImageOps.exif_transpose(exported)
                width, height = adjusted.width, adjusted.height
        assets.append(
            PublishMediaAsset(
                source_path=source_path,
                upload_path=upload_path,
                media_type=media_type,
                width=width,
                height=height,
            )
        )
    return assets


def _resolve_public_media_urls(
    connection,
    draft,
    *,
    db_path: Path,
    config: PostRelayConfig,
    from_tunnel: bool,
    from_staged_r2: bool,
) -> tuple[Optional[list[str]], str]:
    if from_tunnel and from_staged_r2:
        raise DestinationConfigError("Use either --from-tunnel or --from-staged-r2, not both.")
    if from_tunnel:
        return resolve_tunnel_publish_image_urls(connection, draft.id, db_path=db_path), "tunnel"
    if from_staged_r2:
        return resolve_staged_r2_publish_image_urls(connection, draft.id, config.r2_staging), "staged-r2"
    if tunnel_lock_path_for_db(db_path).exists():
        try:
            return resolve_tunnel_publish_image_urls(connection, draft.id, db_path=db_path), "tunnel(auto)"
        except TunnelSessionNotFound:
            pass
    try:
        return resolve_staged_r2_publish_image_urls(connection, draft.id, config.r2_staging), "staged-r2(auto)"
    except (UnsupportedPublishDraft, R2StagingConfigError):
        return None, "none"


def _truncate_caption(text: str, *, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    target = max_chars - 1
    candidate = text[:target].rstrip()
    sentence_index = max(candidate.rfind(". "), candidate.rfind("! "), candidate.rfind("? "))
    if sentence_index >= max_chars // 2:
        candidate = candidate[: sentence_index + 1].rstrip()
    else:
        whitespace_index = candidate.rfind(" ")
        if whitespace_index >= max_chars // 2:
            candidate = candidate[:whitespace_index].rstrip()
    return f"{candidate}…"


def _poll_status(
    fetcher: Callable[[str], Mapping[str, Any]],
    container_id: str,
    *,
    status_field: str = "status_code",
    terminal_ready: str = "FINISHED",
    poll_interval_seconds: float = 0.05,
    max_seconds: float = 3.0,
) -> None:
    deadline = time.time() + max_seconds
    last_status = None
    while time.time() < deadline:
        payload = fetcher(container_id)
        last_status = str(payload.get(status_field) or "")
        if last_status in {terminal_ready, "PUBLISHED"}:
            return
        if last_status in {"ERROR", "EXPIRED"}:
            raise DestinationPublishError(str(payload.get("error_message") or f"Container status {last_status}"))
        time.sleep(poll_interval_seconds)
    raise DestinationPublishError(f"Timed out waiting for container {container_id} to finish ({last_status or 'unknown'}).")


def _poll_mastodon_media(client: "MastodonClient", media_id: str) -> Mapping[str, Any]:
    deadline = time.time() + 5.0
    while time.time() < deadline:
        payload = client.get_media(media_id)
        if payload.get("url"):
            return payload
        time.sleep(0.05)
    raise DestinationPublishError(f"Timed out waiting for Mastodon media {media_id} to finish processing.")


def load_threads_config(*, env_file: Optional[Path]) -> ThreadsConfig:
    values = _read_env_file(env_file)
    access_token = (
        os.environ.get("POST_RELAY_USER_ACCESS_TOKEN")
        or values.get("POST_RELAY_USER_ACCESS_TOKEN")
        or os.environ.get("META_ACCESS_TOKEN")
        or values.get("META_ACCESS_TOKEN")
    )
    if not access_token:
        raise DestinationConfigError("POST_RELAY_USER_ACCESS_TOKEN or META_ACCESS_TOKEN is required for Threads publishing.")
    user_id = os.environ.get("POST_RELAY_THREADS_USER_ID") or values.get("POST_RELAY_THREADS_USER_ID") or "me"
    base_url = os.environ.get("POST_RELAY_THREADS_BASE_URL") or values.get("POST_RELAY_THREADS_BASE_URL") or THREADS_BASE_URL
    return ThreadsConfig(access_token=access_token, user_id=user_id, base_url=base_url.rstrip("/"))


def load_bluesky_config(*, env_file: Optional[Path]) -> BlueskyConfig:
    values = _read_env_file(env_file)
    handle = os.environ.get("POST_RELAY_BLUESKY_HANDLE") or values.get("POST_RELAY_BLUESKY_HANDLE")
    password = os.environ.get("POST_RELAY_BLUESKY_APP_PASSWORD") or values.get("POST_RELAY_BLUESKY_APP_PASSWORD")
    if not handle or not password:
        raise DestinationConfigError("POST_RELAY_BLUESKY_HANDLE and POST_RELAY_BLUESKY_APP_PASSWORD are required.")
    service_url = os.environ.get("POST_RELAY_BLUESKY_SERVICE_URL") or values.get("POST_RELAY_BLUESKY_SERVICE_URL") or BLUESKY_SERVICE
    return BlueskyConfig(handle=handle, app_password=password, service_url=service_url.rstrip("/"))


def load_mastodon_config(*, env_file: Optional[Path]) -> MastodonConfig:
    values = _read_env_file(env_file)
    instance_url = os.environ.get("POST_RELAY_MASTODON_INSTANCE") or values.get("POST_RELAY_MASTODON_INSTANCE")
    access_token = os.environ.get("POST_RELAY_MASTODON_ACCESS_TOKEN") or values.get("POST_RELAY_MASTODON_ACCESS_TOKEN")
    if not instance_url or not access_token:
        raise DestinationConfigError("POST_RELAY_MASTODON_INSTANCE and POST_RELAY_MASTODON_ACCESS_TOKEN are required.")
    if not instance_url.startswith("https://"):
        raise DestinationConfigError("POST_RELAY_MASTODON_INSTANCE must be an https URL.")
    return MastodonConfig(instance_url=instance_url.rstrip("/"), access_token=access_token)


class ThreadsClient:
    def __init__(self, config: ThreadsConfig, transport: Optional[Callable[..., Mapping[str, Any]]] = None) -> None:
        self.config = config
        self._transport = transport or _urllib_json_transport

    def get_profile(self) -> Mapping[str, Any]:
        return self._request("GET", "/me", {"fields": "id,username"})

    def get_publishing_quota(self) -> Mapping[str, Any]:
        return self._request("GET", "/me/threads_publishing_limit", {"fields": "quota_usage,config"})

    def create_image_container(self, image_url: str, *, text: str, alt_text: Optional[str]) -> str:
        payload = self._request(
            "POST",
            f"/{self.config.user_id}/threads",
            {"media_type": "IMAGE", "image_url": image_url, "text": text, "alt_text": alt_text or ""},
        )
        return str(payload.get("id") or "")

    def create_video_container(self, video_url: str, *, text: str, alt_text: Optional[str]) -> str:
        payload = self._request(
            "POST",
            f"/{self.config.user_id}/threads",
            {"media_type": "VIDEO", "video_url": video_url, "text": text, "alt_text": alt_text or ""},
        )
        return str(payload.get("id") or "")

    def create_carousel_item(self, media_url: str, *, alt_text: Optional[str]) -> str:
        media_type = "VIDEO" if _looks_like_video_url(media_url) else "IMAGE"
        params = {"media_type": media_type, "is_carousel_item": "true", "alt_text": alt_text or ""}
        if media_type == "VIDEO":
            params["video_url"] = media_url
        else:
            params["image_url"] = media_url
        payload = self._request("POST", f"/{self.config.user_id}/threads", params)
        return str(payload.get("id") or "")

    def create_carousel_container(self, child_ids: Sequence[str], *, text: str) -> str:
        payload = self._request(
            "POST",
            f"/{self.config.user_id}/threads",
            {"media_type": "CAROUSEL", "children": ",".join(child_ids), "text": text},
        )
        return str(payload.get("id") or "")

    def get_container_status(self, container_id: str) -> Mapping[str, Any]:
        return self._request("GET", f"/{container_id}/", {"fields": "id,status,error_message"})

    def publish_container(self, container_id: str) -> str:
        payload = self._request("POST", f"/{self.config.user_id}/threads_publish", {"creation_id": container_id})
        return str(payload.get("id") or "")

    def get_post_details(self, post_id: str) -> Mapping[str, Any]:
        return self._request("GET", f"/{post_id}", {"fields": "id,permalink"})

    def _request(self, method: str, path: str, params: Mapping[str, str]) -> Mapping[str, Any]:
        headers = {"Authorization": f"Bearer {self.config.access_token}"}
        return self._transport(method, self.config.base_url.rstrip("/") + path, params, headers=headers)


class BlueskyClient:
    def __init__(self, config: BlueskyConfig, transport: Optional[Callable[..., Mapping[str, Any]]] = None) -> None:
        self.config = config
        self._transport = transport or _urllib_json_transport

    def create_session(self) -> Mapping[str, Any]:
        return self._transport(
            "POST",
            self.config.service_url + BLUESKY_CREATE_SESSION_PATH,
            {},
            headers={"Content-Type": "application/json"},
            json_body={"identifier": self.config.handle, "password": self.config.app_password},
        )

    def get_session(self, *, access_jwt: str) -> Mapping[str, Any]:
        return self._transport(
            "GET",
            self.config.service_url + BLUESKY_GET_SESSION_PATH,
            {},
            headers={"Authorization": f"Bearer {access_jwt}"},
        )

    def upload_blob(self, *, access_jwt: str, content: bytes, mime_type: str) -> Mapping[str, Any]:
        payload = self._transport(
            "POST",
            self.config.service_url + BLUESKY_UPLOAD_BLOB_PATH,
            {},
            headers={"Authorization": f"Bearer {access_jwt}", "Content-Type": mime_type},
            body=content,
        )
        return payload.get("blob") if "blob" in payload else payload.get("data", {}).get("blob", payload)

    def create_record(self, *, access_jwt: str, did: str, record: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._transport(
            "POST",
            self.config.service_url + BLUESKY_CREATE_RECORD_PATH,
            {},
            headers={"Authorization": f"Bearer {access_jwt}", "Content-Type": "application/json"},
            json_body={"repo": did, "collection": "app.bsky.feed.post", "record": record},
        )


class MastodonClient:
    def __init__(
        self,
        config: MastodonConfig,
        transport: Optional[Callable[..., Mapping[str, Any]]] = None,
        multipart_transport: Optional[Callable[..., Mapping[str, Any]]] = None,
    ) -> None:
        self.config = config
        self._transport = transport or _urllib_json_transport
        self._multipart_transport = multipart_transport or _urllib_multipart_transport

    def get_instance(self) -> Mapping[str, Any]:
        return self._transport("GET", self.config.instance_url + MASTODON_INSTANCE_PATH, {})

    def verify_credentials(self) -> Mapping[str, Any]:
        return self._transport(
            "GET",
            self.config.instance_url + MASTODON_VERIFY_CREDENTIALS_PATH,
            {},
            headers={"Authorization": f"Bearer {self.config.access_token}"},
        )

    def upload_media(self, *, filename: str, content: bytes, mime_type: str, description: Optional[str]) -> Mapping[str, Any]:
        fields = {"description": description or ""}
        files = {"file": (filename, content, mime_type)}
        return self._multipart_transport(
            "POST",
            self.config.instance_url + MASTODON_UPLOAD_MEDIA_PATH,
            fields=fields,
            files=files,
            headers={"Authorization": f"Bearer {self.config.access_token}"},
        )

    def get_media(self, media_id: str) -> Mapping[str, Any]:
        return self._transport(
            "GET",
            f"{self.config.instance_url}{MASTODON_GET_MEDIA_PATH}/{media_id}",
            {},
            headers={"Authorization": f"Bearer {self.config.access_token}"},
        )

    def post_status(self, text: str, *, media_ids: Sequence[str]) -> Mapping[str, Any]:
        params = [("status", text)]
        params.extend(("media_ids[]", media_id) for media_id in media_ids)
        return self._transport(
            "POST",
            self.config.instance_url + MASTODON_POST_STATUS_PATH,
            params,
            headers={"Authorization": f"Bearer {self.config.access_token}"},
        )


def _read_env_file(path: Optional[Path]) -> dict[str, str]:
    if path is None or not path.exists():
        return {}
    result: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        result[key.strip()] = value.strip()
    return result


def _urllib_json_transport(
    method: str,
    url: str,
    params: Mapping[str, Any] | Sequence[tuple[str, Any]],
    *,
    headers: Optional[Mapping[str, str]] = None,
    json_body: Optional[Mapping[str, Any]] = None,
    body: Optional[bytes] = None,
) -> Mapping[str, Any]:
    query = parse.urlencode(params, doseq=True)
    target = f"{url}?{query}" if query else url
    request_body = body
    request_headers = dict(headers or {})
    if json_body is not None:
        request_body = json.dumps(json_body).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    req = request.Request(target, data=request_body, headers=request_headers, method=method)
    try:
        with request.urlopen(req, timeout=30) as response:
            payload = response.read().decode("utf-8")
    except error.HTTPError as exc:  # pragma: no cover - exercised via callers in tests with fakes
        payload = exc.read().decode("utf-8", errors="replace")
        raise DestinationPublishError(payload or str(exc)) from exc
    except error.URLError as exc:  # pragma: no cover - exercised via callers in tests with fakes
        raise DestinationPublishError(str(exc.reason)) from exc
    if not payload:
        return {}
    return json.loads(payload)


def _urllib_multipart_transport(
    method: str,
    url: str,
    *,
    fields: Mapping[str, str],
    files: Mapping[str, tuple[str, bytes, str]],
    headers: Optional[Mapping[str, str]] = None,
) -> Mapping[str, Any]:
    boundary = f"postrelay-{int(time.time() * 1000)}"
    chunks: list[bytes] = []
    for name, value in fields.items():
        chunks.extend(
            [
                f"--{boundary}\r\n".encode("utf-8"),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"),
                value.encode("utf-8"),
                b"\r\n",
            ]
        )
    for name, (filename, content, mime_type) in files.items():
        chunks.extend(
            [
                f"--{boundary}\r\n".encode("utf-8"),
                f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'.encode("utf-8"),
                f"Content-Type: {mime_type}\r\n\r\n".encode("utf-8"),
                content,
                b"\r\n",
            ]
        )
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(chunks)
    multipart_headers = dict(headers or {})
    multipart_headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    return _urllib_json_transport(method, url, {}, headers=multipart_headers, body=body)


def _threads_quota_remaining(payload: Mapping[str, Any]) -> int:
    data = payload.get("data") or []
    if not data:
        return 0
    config = data[0].get("config") or {}
    total = int(config.get("quota_total") or 0)
    used = int(data[0].get("quota_usage") or 0)
    return max(total - used, 0)


def _mastodon_status_char_limit(payload: Mapping[str, Any]) -> int:
    configuration = payload.get("configuration") or {}
    statuses = configuration.get("statuses") or {}
    return int(statuses.get("max_characters") or DEFAULT_MASTODON_CAPTION_LIMIT)


def _guess_mime_type(path: Path) -> str:
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def _looks_like_video_url(url: str) -> bool:
    lowered = url.lower()
    return lowered.endswith((".mp4", ".mov", ".m4v", ".webm")) or "video" in lowered

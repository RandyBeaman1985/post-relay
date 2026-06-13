from __future__ import annotations

from hashlib import sha256
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional, Sequence
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from post_relay.config import R2StagingConfig
from post_relay.analytics_feedback import record_published_post_snapshot
from post_relay.meta_graph import MetaGraphClient, MetaGraphRequestError, redact_secrets
from post_relay.publish_metadata import compose_final_meta_caption
from post_relay.r2_staging import R2StagingConfigError
from post_relay.repository import (
    create_publish_attempt,
    get_draft,
    get_draft_location_tag,
    list_candidate_group_photo_paths,
    list_r2_staged_objects,
    update_draft_status,
    update_publish_attempt,
)
from post_relay.state import DraftState, transition_draft_state
from post_relay.video_validation import ReelValidationError, validate_reel_metadata


class DraftNotFound(ValueError):
    """Raised when a publish validation draft id does not exist."""


class DraftNotReadyForImagePublish(ValueError):
    """Raised when a draft has not received explicit publish approval."""


class UnsupportedPublishDraft(ValueError):
    """Raised when a draft cannot use the controlled publish validation path."""

class PublishValidationError(RuntimeError):

    """Raised when the controlled Meta publish validation fails."""


@dataclass(frozen=True)
class SingleImagePublishValidationResult:
    draft_id: int
    status: str
    image_url: str
    caption: str
    container_id: Optional[str] = None
    status_code: Optional[str] = None
    published_media_id: Optional[str] = None
    status_message: Optional[str] = None

    def to_text(self) -> str:
        lines = [
            "Single-image publish validation",
            f"Post ID: {self.draft_id}",
            f"Status: {self.status}",
            f"Image URL: {self.image_url}",
            f"Caption: {self.caption}",
            f"Container ID: {self.container_id or '<not created>'}",
            f"Container status: {self.status_code or '<not checked>'}",
            f"Published media ID: {self.published_media_id or '<not published>'}",
        ]
        if self.status_message:
            lines.append(f"Status message: {self.status_message}")
        return "\n".join(lines)


@dataclass(frozen=True)
class CarouselPublishValidationResult:
    draft_id: int
    status: str
    image_urls: list[str]
    caption: str
    child_container_ids: list[str]
    container_id: Optional[str] = None
    status_code: Optional[str] = None
    published_media_id: Optional[str] = None
    status_message: Optional[str] = None

    def to_text(self) -> str:
        lines = [
            "Carousel publish validation",
            f"Post ID: {self.draft_id}",
            f"Status: {self.status}",
            "Image URLs:",
        ]
        lines.extend(f"  - {image_url}" for image_url in self.image_urls)
        lines.extend([f"Caption: {self.caption}", "Child container IDs:"])
        if self.child_container_ids:
            lines.extend(f"  - {container_id}" for container_id in self.child_container_ids)
        else:
            lines.append("  - <not created>")
        lines.extend(
            [
                f"Carousel container ID: {self.container_id or '<not created>'}",
                f"Carousel container status: {self.status_code or '<not checked>'}",
                f"Published media ID: {self.published_media_id or '<not published>'}",
            ]
        )
        if self.status_message:
            lines.append(f"Status message: {self.status_message}")
        return "\n".join(lines)


@dataclass(frozen=True)
class ReelPublishValidationResult:
    draft_id: int
    status: str
    video_url: str
    caption: str
    validation_run_id: Optional[str] = None
    source_mode: Optional[str] = None
    meta_called: bool = False
    generated_at: Optional[str] = None
    video_url_sha256: Optional[str] = None
    caption_sha256: Optional[str] = None
    container_id: Optional[str] = None
    status_code: Optional[str] = None
    published_media_id: Optional[str] = None
    status_message: Optional[str] = None
    poll_attempts: int = 0
    elapsed_seconds: int = 0

    def to_text(self) -> str:
        lines = [
            "Reel publish validation",
            f"Post ID: {self.draft_id}",
            f"Status: {self.status}",
            f"Validation run: {self.validation_run_id or '<untracked>'}",
            f"Source mode: {self.source_mode or '<unknown>'}",
            f"Meta endpoints called: {'yes' if self.meta_called else 'no'}",
            f"Video URL: {self.video_url}",
            f"Video URL SHA256: {self.video_url_sha256 or '<untracked>'}",
            f"Caption: {self.caption}",
            f"Caption SHA256: {self.caption_sha256 or '<untracked>'}",
            f"Container ID: {self.container_id or '<not created>'}",
            f"Container status: {self.status_code or '<not checked>'}",
            f"Published media ID: {self.published_media_id or '<not published>'}",
            f"Poll attempts: {self.poll_attempts}",
            f"Elapsed seconds: {self.elapsed_seconds}",
        ]
        if self.status_message:
            lines.append(f"Status message: {self.status_message}")
        return "\n".join(lines)


@dataclass(frozen=True)
class ReelPublishValidationAuditReport:
    draft_id: int
    validation_result: Optional[ReelPublishValidationResult]
    failures: tuple[str, ...]
    mutation_statement: str = "No posts, approvals, schedules, Discord, R2, or Meta state were changed."

    @property
    def ac8_3_status(self) -> str:
        if self.validation_result is None:
            return "FAIL"
        if self.validation_result.status == "published" and self.validation_result.meta_called and not self.failures:
            return "PASS"
        return "FAIL"

    def to_text(self) -> str:
        lines = [
            "Reel publish audit",
            f"Post ID: {self.draft_id}",
            f"AC8.3 status: {self.ac8_3_status}",
        ]
        if self.validation_result is not None:
            lines.append(f"Validation run: {self.validation_result.validation_run_id or '<untracked>'}")
            lines.append(f"Source mode: {self.validation_result.source_mode or '<unknown>'}")
            lines.append(f"Meta endpoints called: {'yes' if self.validation_result.meta_called else 'no'}")
            lines.append(f"Validation status: {self.validation_result.status}")
        for failure in self.failures:
            lines.append(f"- {failure}")
        lines.append(self.mutation_statement)
        return "\n".join(lines)


def write_reel_publish_validation_report(result: ReelPublishValidationResult, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "draft_id": result.draft_id,
        "status": result.status,
        "validation_run_id": result.validation_run_id,
        "source_mode": result.source_mode,
        "meta_called": result.meta_called,
        "generated_at": result.generated_at,
        "video_url": result.video_url,
        "video_url_sha256": result.video_url_sha256,
        "caption": result.caption,
        "caption_sha256": result.caption_sha256,
        "container_id": result.container_id,
        "status_code": result.status_code,
        "published_media_id": result.published_media_id,
        "status_message": result.status_message,
        "poll_attempts": result.poll_attempts,
        "elapsed_seconds": result.elapsed_seconds,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def write_reel_publish_validation_audit_report(report: ReelPublishValidationAuditReport, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    result = report.validation_result
    failure_kinds = classify_reel_publish_audit_failures(report.failures)
    payload = {
        "draft_id": report.draft_id,
        "status": None if result is None else result.status,
        "validation_run_id": None if result is None else result.validation_run_id,
        "source_mode": None if result is None else result.source_mode,
        "meta_called": False if result is None else result.meta_called,
        "generated_at": None if result is None else result.generated_at,
        "video_url": None if result is None else result.video_url,
        "video_url_sha256": None if result is None else result.video_url_sha256,
        "caption": None if result is None else result.caption,
        "caption_sha256": None if result is None else result.caption_sha256,
        "container_id": None if result is None else result.container_id,
        "status_code": None if result is None else result.status_code,
        "published_media_id": None if result is None else result.published_media_id,
        "status_message": None if result is None else result.status_message,
        "poll_attempts": 0 if result is None else result.poll_attempts,
        "elapsed_seconds": 0 if result is None else result.elapsed_seconds,
        "ac8_3_status": report.ac8_3_status,
        "failure_kinds": failure_kinds,
        "missing_access_token": "missing_access_token" in failure_kinds,
        "missing_instagram_account_id": "missing_instagram_account_id" in failure_kinds,
        "missing_meta_credentials": "missing_meta_credentials" in failure_kinds,
        "failures": list(report.failures),
        "mutation_statement": report.mutation_statement,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def classify_reel_publish_audit_failures(failures: tuple[str, ...] | list[str]) -> list[str]:
    normalized = [str(failure).lower() for failure in failures]
    kinds: list[str] = []
    if any(
        "user_access_token" in failure and "required" in failure
        or "meta_access_token" in failure and "required" in failure
        or "access token" in failure and "required" in failure
        for failure in normalized
    ):
        kinds.append("missing_access_token")
    if any(
        "instagram_account_id" in failure and "required" in failure
        for failure in normalized
    ):
        kinds.append("missing_instagram_account_id")
    if "missing_access_token" in kinds or "missing_instagram_account_id" in kinds:
        kinds.append("missing_meta_credentials")
    if any("tunnel" in failure and "not found" in failure for failure in normalized):
        kinds.append("missing_tunnel_session")
    if any("draft" in failure and "not found" in failure for failure in normalized):
        kinds.append("missing_draft")
    return kinds


def resolve_staged_r2_publish_image_urls(
    connection,
    draft_id: int,
    config: R2StagingConfig,
) -> list[str]:
    if not config.enabled:
        raise R2StagingConfigError("R2 staging is disabled in the current config.")
    if not config.bucket:
        raise R2StagingConfigError("R2 staging bucket is required for publish URL resolution.")
    if not config.public_base_url:
        raise R2StagingConfigError("R2 staging public_base_url is required for publish URL resolution.")
    draft = get_draft(connection, draft_id)
    if draft is None:
        raise DraftNotFound(f"Post {draft_id} was not found")
    selected_paths = list_candidate_group_photo_paths(connection, draft.candidate_group_id)
    records = [
        record
        for record in list_r2_staged_objects(connection, draft_id, status="uploaded")
        if record.kind == "draft_media"
    ]
    normalized_prefix = _normalize_prefix(config.prefix)
    expected_prefix = f"{normalized_prefix}/"
    expected_public_prefix = f"{config.public_base_url.rstrip('/')}/{normalized_prefix}/"
    by_source_path = {}
    by_media_order = {}
    for record in records:
        if record.bucket != config.bucket:
            continue
        if not record.object_key.startswith(expected_prefix):
            continue
        if not record.public_url.startswith(expected_public_prefix):
            continue
        by_source_path[record.source_path] = record
        media_order = _extract_staged_media_order(record.object_key)
        if media_order is not None:
            by_media_order[media_order] = record
    resolved_urls: list[str] = []
    missing_paths: list[str] = []
    for media_order, source_path in enumerate(selected_paths, start=1):
        record = by_source_path.get(source_path) or by_media_order.get(media_order)
        if record is None:
            missing_paths.append(source_path)
            continue
        _sanitize_url(record.public_url)
        resolved_urls.append(record.public_url)
    if missing_paths:
        raise UnsupportedPublishDraft(
            "Publish from staged R2 requires uploaded staged R2 media for each selected post image: "
            + ", ".join(missing_paths)
        )
    return resolved_urls


def _extract_staged_media_order(object_key: str) -> Optional[int]:
    filename = object_key.rsplit("/", 1)[-1]
    match = re.match(r"^(\d+)-", filename)
    if not match:
        return None
    return int(match.group(1))


def prepare_single_image_publish_validation(
    connection,
    draft_id: int,
    *,
    image_url: str,
) -> SingleImagePublishValidationResult:
    draft = _validate_single_image_ready_draft(connection, draft_id)
    sanitized_image_url = _sanitize_url(image_url)
    caption = compose_final_meta_caption(draft)
    create_publish_attempt(
        connection,
        draft_id=draft.id,
        post_type=draft.post_type,
        image_url=sanitized_image_url,
        caption=caption,
        status="planned",
    )
    connection.commit()
    return SingleImagePublishValidationResult(
        draft_id=draft.id,
        status="planned",
        image_url=sanitized_image_url,
        caption=caption,
    )


def execute_single_image_publish_validation(
    connection,
    draft_id: int,
    *,
    image_url: str,
    client: MetaGraphClient,
    now: Optional[str] = None,
    publish_now: bool = False,
) -> SingleImagePublishValidationResult:
    draft = _validate_single_image_ready_draft(connection, draft_id)
    _enforce_publish_schedule(draft, now=now, publish_now=publish_now)
    if not client.config.instagram_account_id:
        raise PublishValidationError("POST_RELAY_INSTAGRAM_ACCOUNT_ID or INSTAGRAM_ACCOUNT_ID is required for publishing")

    sanitized_image_url = _sanitize_url(image_url)
    caption = compose_final_meta_caption(draft)
    location_id = _resolved_location_id(connection, draft.id)
    attempt = create_publish_attempt(
        connection,
        draft_id=draft.id,
        post_type=draft.post_type,
        image_url=sanitized_image_url,
        caption=caption,
        status="started",
    )
    connection.commit()

    update_draft_status(
        connection,
        draft.id,
        transition_draft_state(DraftState(draft.status), DraftState.POSTING).value,
    )
    connection.commit()

    try:
        container_payload = client.create_image_container(
            client.config.instagram_account_id,
            image_url=image_url,
            caption=caption,
            location_id=location_id,
        )
        container_id = str(container_payload.get("id") or "")
        if not container_id:
            raise PublishValidationError("Meta Graph did not return a media container id")
        update_publish_attempt(
            connection,
            attempt.id,
            status="container_created",
            container_id=container_id,
        )
        connection.commit()

        status_payload = client.get_media_container_status(container_id)
        status_code = str(status_payload.get("status_code") or "")
        if status_code != "FINISHED":
            raise PublishValidationError(
                f"Meta media container {container_id} is not ready: {status_code or '<unknown>'}"
            )
        update_publish_attempt(
            connection,
            attempt.id,
            status="container_finished",
            container_id=container_id,
            status_code=status_code,
        )
        connection.commit()

        publish_payload = client.publish_media(
            client.config.instagram_account_id,
            creation_id=container_id,
        )
        published_media_id = str(publish_payload.get("id") or "")
        if not published_media_id:
            raise PublishValidationError("Meta Graph did not return a published media id")

        update_publish_attempt(
            connection,
            attempt.id,
            status="published",
            container_id=container_id,
            published_media_id=published_media_id,
            status_code=status_code,
        )
        update_draft_status(connection, draft.id, DraftState.POSTED.value)
        connection.commit()
        record_published_post_snapshot(connection, draft.id)
        return SingleImagePublishValidationResult(
            draft_id=draft.id,
            status="published",
            image_url=sanitized_image_url,
            caption=caption,
            container_id=container_id,
            status_code=status_code,
            published_media_id=published_media_id,
        )
    except Exception as exc:
        safe_message = redact_secrets(str(exc), [client.config.access_token, image_url])
        update_publish_attempt(
            connection,
            attempt.id,
            status="failed",
            status_message=safe_message,
        )
        update_draft_status(connection, draft.id, DraftState.FAILED.value)
        connection.commit()
        if isinstance(exc, (MetaGraphRequestError, PublishValidationError)):
            raise PublishValidationError(safe_message) from exc
        raise


def prepare_carousel_publish_validation(
    connection,
    draft_id: int,
    *,
    image_urls: Sequence[str],
) -> CarouselPublishValidationResult:
    draft = _validate_carousel_ready_draft(connection, draft_id, image_urls)
    sanitized_image_urls = [_sanitize_url(image_url) for image_url in image_urls]
    caption = compose_final_meta_caption(draft)
    create_publish_attempt(
        connection,
        draft_id=draft.id,
        post_type=draft.post_type,
        image_url=sanitized_image_urls[0] if sanitized_image_urls else None,
        image_urls=sanitized_image_urls,
        child_container_ids=[],
        caption=caption,
        status="planned",
    )
    connection.commit()
    return CarouselPublishValidationResult(
        draft_id=draft.id,
        status="planned",
        image_urls=sanitized_image_urls,
        caption=caption,
        child_container_ids=[],
    )


def execute_carousel_publish_validation(
    connection,
    draft_id: int,
    *,
    image_urls: Sequence[str],
    client: MetaGraphClient,
    now: Optional[str] = None,
    publish_now: bool = False,
) -> CarouselPublishValidationResult:
    draft = _validate_carousel_ready_draft(connection, draft_id, image_urls)
    _enforce_publish_schedule(draft, now=now, publish_now=publish_now)
    if not client.config.instagram_account_id:
        raise PublishValidationError("POST_RELAY_INSTAGRAM_ACCOUNT_ID or INSTAGRAM_ACCOUNT_ID is required for publishing")

    sanitized_image_urls = [_sanitize_url(image_url) for image_url in image_urls]
    caption = compose_final_meta_caption(draft)
    location_id = _resolved_location_id(connection, draft.id)
    attempt = create_publish_attempt(
        connection,
        draft_id=draft.id,
        post_type=draft.post_type,
        image_url=sanitized_image_urls[0] if sanitized_image_urls else None,
        image_urls=sanitized_image_urls,
        child_container_ids=[],
        caption=caption,
        status="started",
    )
    connection.commit()

    update_draft_status(
        connection,
        draft.id,
        transition_draft_state(DraftState(draft.status), DraftState.POSTING).value,
    )
    connection.commit()

    child_container_ids: list[str] = []
    carousel_container_id = ""
    status_code = ""
    try:
        for image_url in image_urls:
            child_payload = client.create_carousel_item_container(
                client.config.instagram_account_id,
                image_url=image_url,
            )
            child_container_id = str(child_payload.get("id") or "")
            if not child_container_id:
                raise PublishValidationError("Meta Graph did not return a carousel child container id")
            child_container_ids.append(child_container_id)
            update_publish_attempt(
                connection,
                attempt.id,
                status="child_container_created",
                child_container_ids=child_container_ids,
            )
            connection.commit()

        carousel_payload = client.create_carousel_container(
            client.config.instagram_account_id,
            child_container_ids=child_container_ids,
            caption=caption,
            location_id=location_id,
        )
        carousel_container_id = str(carousel_payload.get("id") or "")
        if not carousel_container_id:
            raise PublishValidationError("Meta Graph did not return a carousel container id")
        update_publish_attempt(
            connection,
            attempt.id,
            status="container_created",
            container_id=carousel_container_id,
            child_container_ids=child_container_ids,
        )
        connection.commit()

        status_payload = client.get_media_container_status(carousel_container_id)
        status_code = str(status_payload.get("status_code") or "")
        if status_code != "FINISHED":
            raise PublishValidationError(
                f"Meta carousel container {carousel_container_id} is not ready: {status_code or '<unknown>'}"
            )
        update_publish_attempt(
            connection,
            attempt.id,
            status="container_finished",
            container_id=carousel_container_id,
            child_container_ids=child_container_ids,
            status_code=status_code,
        )
        connection.commit()

        publish_payload = client.publish_media(
            client.config.instagram_account_id,
            creation_id=carousel_container_id,
        )
        published_media_id = str(publish_payload.get("id") or "")
        if not published_media_id:
            raise PublishValidationError("Meta Graph did not return a published media id")

        update_publish_attempt(
            connection,
            attempt.id,
            status="published",
            container_id=carousel_container_id,
            child_container_ids=child_container_ids,
            published_media_id=published_media_id,
            status_code=status_code,
        )
        update_draft_status(connection, draft.id, DraftState.POSTED.value)
        connection.commit()
        record_published_post_snapshot(connection, draft.id)
        return CarouselPublishValidationResult(
            draft_id=draft.id,
            status="published",
            image_urls=sanitized_image_urls,
            caption=caption,
            child_container_ids=child_container_ids,
            container_id=carousel_container_id,
            status_code=status_code,
            published_media_id=published_media_id,
        )
    except Exception as exc:
        safe_message = redact_secrets(str(exc), [client.config.access_token, *image_urls])
        update_publish_attempt(
            connection,
            attempt.id,
            status="failed",
            container_id=carousel_container_id or None,
            child_container_ids=child_container_ids,
            status_message=safe_message,
        )
        update_draft_status(connection, draft.id, DraftState.FAILED.value)
        connection.commit()
        if isinstance(exc, (MetaGraphRequestError, PublishValidationError)):
            raise PublishValidationError(safe_message) from exc
        raise


def prepare_reel_publish_validation(
    connection,
    draft_id: int,
    *,
    video_url: str,
) -> ReelPublishValidationResult:
    draft = _validate_reel_ready_draft(connection, draft_id)
    sanitized_video_url = _sanitize_url(video_url)
    caption = compose_final_meta_caption(draft)
    create_publish_attempt(
        connection,
        draft_id=draft.id,
        post_type=draft.post_type,
        image_url=sanitized_video_url,
        caption=caption,
        status="planned",
    )
    connection.commit()
    return ReelPublishValidationResult(
        draft_id=draft.id,
        status="planned",
        video_url=sanitized_video_url,
        video_url_sha256=sha256(sanitized_video_url.encode("utf-8")).hexdigest(),
        caption=caption,
        caption_sha256=sha256(caption.encode("utf-8")).hexdigest(),
    )


def execute_reel_publish_validation(
    connection,
    draft_id: int,
    *,
    video_url: str,
    client: MetaGraphClient,
    now: Optional[str] = None,
    publish_now: bool = False,
    polling_interval_seconds: int = 5,
    polling_max_seconds: int = 300,
) -> ReelPublishValidationResult:
    draft = _validate_reel_ready_draft(connection, draft_id)
    _enforce_publish_schedule(draft, now=now, publish_now=publish_now)
    if not client.config.instagram_account_id:
        raise PublishValidationError("POST_RELAY_INSTAGRAM_ACCOUNT_ID or INSTAGRAM_ACCOUNT_ID is required for publishing")

    sanitized_video_url = _sanitize_url(video_url)
    caption = compose_final_meta_caption(draft)
    attempt = create_publish_attempt(
        connection,
        draft_id=draft.id,
        post_type=draft.post_type,
        image_url=sanitized_video_url,
        caption=caption,
        status="started",
    )
    connection.commit()
    update_draft_status(
        connection,
        draft.id,
        transition_draft_state(DraftState(draft.status), DraftState.POSTING).value,
    )
    connection.commit()

    container_id = ""
    status_code = ""
    poll_attempts = 0
    elapsed = 0
    try:
        container_payload = client.create_reel_container(
            client.config.instagram_account_id,
            video_url=video_url,
            caption=caption,
        )
        container_id = str(container_payload.get("id") or "")
        if not container_id:
            raise PublishValidationError("Meta Graph did not return a reel container id")
        update_publish_attempt(
            connection,
            attempt.id,
            status="container_created",
            container_id=container_id,
        )
        connection.commit()

        while True:
            status_payload = client.get_media_container_status(container_id)
            poll_attempts += 1
            status_code = str(status_payload.get("status_code") or "")
            if status_code == "FINISHED":
                break
            if status_code in {"ERROR", "EXPIRED"}:
                raise PublishValidationError(
                    f"Meta reel container {container_id} failed during processing: {status_code}"
                )
            if elapsed >= polling_max_seconds:
                raise PublishValidationError(
                    f"Meta reel container {container_id} did not finish within {polling_max_seconds} seconds"
                )
            if polling_interval_seconds > 0:
                import time

                time.sleep(polling_interval_seconds)
            elapsed += polling_interval_seconds

        update_publish_attempt(
            connection,
            attempt.id,
            status="container_finished",
            container_id=container_id,
            status_code=status_code,
        )
        connection.commit()

        publish_payload = client.publish_media(
            client.config.instagram_account_id,
            creation_id=container_id,
        )
        published_media_id = str(publish_payload.get("id") or "")
        if not published_media_id:
            raise PublishValidationError("Meta Graph did not return a published media id")
        update_publish_attempt(
            connection,
            attempt.id,
            status="published",
            container_id=container_id,
            published_media_id=published_media_id,
            status_code=status_code,
        )
        update_draft_status(connection, draft.id, DraftState.POSTED.value)
        connection.commit()
        record_published_post_snapshot(connection, draft.id)
        return ReelPublishValidationResult(
            draft_id=draft.id,
            status="published",
            video_url=sanitized_video_url,
            video_url_sha256=sha256(sanitized_video_url.encode("utf-8")).hexdigest(),
            caption=caption,
            caption_sha256=sha256(caption.encode("utf-8")).hexdigest(),
            container_id=container_id,
            status_code=status_code,
            published_media_id=published_media_id,
            poll_attempts=poll_attempts,
            elapsed_seconds=elapsed,
        )
    except Exception as exc:
        safe_message = redact_secrets(str(exc), [client.config.access_token, video_url])
        update_publish_attempt(
            connection,
            attempt.id,
            status="failed",
            container_id=container_id or None,
            status_message=safe_message,
            status_code=status_code or None,
        )
        update_draft_status(connection, draft.id, DraftState.FAILED.value)
        connection.commit()
        if isinstance(exc, (MetaGraphRequestError, PublishValidationError)):
            raise PublishValidationError(safe_message) from exc
        raise


def _resolved_location_id(connection, draft_id: int) -> Optional[str]:
    tag = get_draft_location_tag(connection, draft_id)
    if tag is None or tag.status != "resolved":
        return None
    return tag.page_id


def _enforce_publish_schedule(draft, *, now: Optional[str], publish_now: bool) -> None:
    if publish_now or not draft.scheduled_for:
        return
    scheduled_at = _parse_publish_timestamp(
        draft.scheduled_for,
        label="scheduled_for",
    )
    current_time = _parse_publish_timestamp(now, label="current time") if now else datetime.now().astimezone()
    if current_time < scheduled_at:
        raise PublishValidationError(
            f"Post {draft.id} is scheduled for {draft.scheduled_for}; refusing to publish before the scheduled time. "
            f"Current time: {_format_timestamp(current_time)}. "
            "Next safe action: wait until the scheduled time and rerun the command, or use --publish-now only with explicit active-session authorization."
        )


def _parse_publish_timestamp(value: str, *, label: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise PublishValidationError(f"Invalid {label} timestamp: {value}") from error
    if parsed.tzinfo is None:
        raise PublishValidationError(f"Invalid {label} timestamp: {value}; timezone offset is required")
    return parsed


def _format_timestamp(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def _validate_single_image_ready_draft(connection, draft_id: int):
    draft = get_draft(connection, draft_id)
    if draft is None:
        raise DraftNotFound(f"Post {draft_id} was not found")
    if draft.status != DraftState.READY_TO_PUBLISH.value:
        raise DraftNotReadyForImagePublish(
            f"Post {draft_id} must be {DraftState.READY_TO_PUBLISH.value} before controlled publishing"
        )
    if draft.post_type != "single_image":
        raise UnsupportedPublishDraft("Controlled image publish validation only supports single_image drafts")
    if not (draft.caption or "").strip():
        raise UnsupportedPublishDraft("Controlled image publish validation requires a non-empty caption")
    photo_paths = list_candidate_group_photo_paths(connection, draft.candidate_group_id)
    if len(photo_paths) != 1:
        raise UnsupportedPublishDraft("Controlled image publish validation requires exactly one selected post image")
    return draft


def _validate_carousel_ready_draft(connection, draft_id: int, image_urls: Sequence[str]):
    draft = get_draft(connection, draft_id)
    if draft is None:
        raise DraftNotFound(f"Post {draft_id} was not found")
    if draft.status != DraftState.READY_TO_PUBLISH.value:
        raise DraftNotReadyForImagePublish(
            f"Post {draft_id} must be {DraftState.READY_TO_PUBLISH.value} before controlled publishing"
        )
    if draft.post_type != "carousel":
        raise UnsupportedPublishDraft("Controlled carousel publish validation only supports carousel drafts")
    if not (draft.caption or "").strip():
        raise UnsupportedPublishDraft("Controlled carousel publish validation requires a non-empty caption")
    photo_paths = list_candidate_group_photo_paths(connection, draft.candidate_group_id)
    if len(photo_paths) < 2:
        raise UnsupportedPublishDraft("Controlled carousel publish validation requires at least two selected post images")
    if len(image_urls) != len(photo_paths):
        raise UnsupportedPublishDraft(
            "Controlled carousel publish validation requires one public image URL per selected post image"
        )
    if len(image_urls) > 10:
        raise UnsupportedPublishDraft("Controlled carousel publish validation supports at most ten images")
    return draft


def _validate_reel_ready_draft(connection, draft_id: int):
    draft = get_draft(connection, draft_id)
    if draft is None:
        raise DraftNotFound(f"Post {draft_id} was not found")
    if draft.status != DraftState.READY_TO_PUBLISH.value:
        raise DraftNotReadyForImagePublish(
            f"Post {draft_id} must be {DraftState.READY_TO_PUBLISH.value} before controlled publishing"
        )
    if draft.post_type != "reel":
        raise UnsupportedPublishDraft("Controlled reel publish validation only supports reel drafts")
    if not (draft.caption or "").strip():
        raise UnsupportedPublishDraft("Controlled reel publish validation requires a non-empty caption")
    photo_paths = list_candidate_group_photo_paths(connection, draft.candidate_group_id)
    if len(photo_paths) != 1:
        raise UnsupportedPublishDraft("Controlled reel publish validation requires exactly one selected video")
    row = connection.execute(
        """
        select media_type, width, height, duration_ms, codec, bitrate, frame_rate, has_audio, aspect_ratio
        from photos
        where local_file_path = ?
        """,
        (photo_paths[0],),
    ).fetchone()
    if row is None or str(row[0] or "") != "video":
        raise UnsupportedPublishDraft("Controlled reel publish validation requires a selected video file")
    metadata = {
        "media_type": str(row[0] or "video"),
        "width": int(row[1]) if row[1] is not None else None,
        "height": int(row[2]) if row[2] is not None else None,
        "duration_ms": int(row[3]) if row[3] is not None else None,
        "codec": str(row[4]) if row[4] is not None else None,
        "bitrate": int(row[5]) if row[5] is not None else None,
        "frame_rate": float(row[6]) if row[6] is not None else None,
        "has_audio": bool(row[7]) if row[7] is not None else None,
        "aspect_ratio": str(row[8]) if row[8] is not None else None,
        "container": Path(photo_paths[0]).suffix.lstrip(".").lower(),
        "path": photo_paths[0],
        "size_bytes": Path(photo_paths[0]).stat().st_size if Path(photo_paths[0]).exists() else 0,
    }
    try:
        validate_reel_metadata(metadata)
    except ReelValidationError as error:
        raise UnsupportedPublishDraft(str(error)) from error
    return draft


def _normalize_prefix(prefix: str) -> str:
    normalized = "/".join(part for part in prefix.strip("/").split("/") if part)
    return normalized or "post-relay/staging"


def _sanitize_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.netloc:
        raise UnsupportedPublishDraft("Controlled image publish validation requires a public https image URL")
    sanitized_query_pairs = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if any(secretish in key.lower() for secretish in ("token", "secret", "signature", "sig", "key")):
            sanitized_query_pairs.append((key, "<redacted>"))
        else:
            sanitized_query_pairs.append((key, value))
    sanitized_query = "&".join(
        f"{key}={value}" if value else key for key, value in sanitized_query_pairs
    )
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            parts.path,
            sanitized_query,
            parts.fragment,
        )
    )

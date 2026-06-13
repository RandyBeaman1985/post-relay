from __future__ import annotations

import base64
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from html import escape
import importlib
import mimetypes
import json
from io import BytesIO
from pathlib import Path
import secrets
import shutil
from threading import Event, Lock, Thread
from time import monotonic
from typing import Any, Callable, Mapping, Optional, Union
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request as UrlRequest, urlopen
from uuid import uuid4

from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field
from PIL import Image, UnidentifiedImageError

from post_relay.db import (
    connect_db,
    connect_hosted_runtime_db,
    initialize_db,
    initialize_hosted_runtime_db,
    resolve_database_target,
)
from post_relay.meta_graph import (
    MetaGraphClient,
    MetaGraphConfig,
    MetaGraphConfigError,
    MetaGraphRequestError,
    build_meta_oauth_authorization_url,
    redact_secrets,
)
from post_relay.state import ApprovalType, DraftState, InvalidStateTransition, transition_draft_state


DEFAULT_TRIAL_DAYS = 14
_PBKDF2_ITERATIONS = 200_000
_TOKEN_ENVELOPE_VERSION = 1
_DEK_VERSION = 1
_META_TOKEN_ENCRYPTION_ALGORITHMS = {"pbkdf2_hmac_xor_v1", "libsodium_secretbox_v1"}
_HOSTED_EMAIL_DELIVERY_MODES = {"local_outbox", "resend_api", "postmark_api"}
_HOSTED_MEDIA_STORAGE_MODES = {"local_filesystem", "managed_object_storage"}
_HOSTED_PUBLISH_QUEUE_MODES = {"db_only", "external_queue"}


class HostedApiError(ValueError):
    pass


@dataclass(frozen=True)
class AccountRecord:
    id: str
    email: str
    tier: str
    stripe_customer_id: Optional[str]
    trial_ends_at: Optional[str]
    email_verified_at: Optional[str]
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class AccountSessionRecord:
    token: str
    account_id: str
    created_at: str
    last_used_at: str
    expires_at: Optional[str]
    revoked_at: Optional[str]


@dataclass(frozen=True)
class AccountEmailVerificationTokenRecord:
    token: str
    account_id: str
    email: str
    created_at: str
    expires_at: str
    verified_at: Optional[str]
    superseded_at: Optional[str]


@dataclass(frozen=True)
class AccountMetaOAuthStateRecord:
    state: str
    account_id: str
    redirect_uri: str
    created_at: str
    expires_at: str
    consumed_at: Optional[str]


@dataclass(frozen=True)
class HostedEmailDeliveryProvider:
    provider: str
    from_address: Optional[str]
    reply_to: Optional[str]
    api_key: Optional[str]


@dataclass(frozen=True)
class HostedOutboundEmailRecord:
    id: str
    account_id: str
    template_key: str
    provider: str
    recipient_email: str
    from_address: Optional[str]
    reply_to: Optional[str]
    subject: str
    text_body: str
    html_body: Optional[str]
    metadata: dict[str, Any]
    status: str
    provider_message_id: Optional[str]
    status_detail: Optional[str]
    created_at: str
    queued_at: str
    attempted_at: Optional[str]
    delivered_at: Optional[str]
    failed_at: Optional[str]


@dataclass(frozen=True)
class HostedOutboundEmailSendResult:
    provider_message_id: Optional[str]
    status_detail: Optional[str]


@dataclass(frozen=True)
class HostedMediaStorageProvider:
    provider: str
    storage_root: Optional[Path]
    object_store_client: Optional[Any]
    key_prefix: Optional[str]


@dataclass(frozen=True)
class HostedPublishQueueBroker:
    provider: str
    queue_client: Optional[Any]
    queue_name: str


@dataclass(frozen=True)
class MetaConnectionRecord:
    id: str
    account_id: str
    encrypted_token: bytes
    encryption_dek_version: int
    encryption_algorithm: str
    encryption_provider_mode: str
    encryption_key_reference: Optional[str]
    page_id: str
    instagram_account_id: str
    connected_at: str
    updated_at: str
    status: str


@dataclass(frozen=True)
class HostedMediaAssetRecord:
    id: str
    account_id: str
    original_filename: str
    storage_provider: str
    stored_path: str
    media_type: str
    content_type: Optional[str]
    byte_size: int
    sha256: str
    width: Optional[int]
    height: Optional[int]
    duration_ms: Optional[int]
    status: str
    created_at: str
    deleted_at: Optional[str]


@dataclass(frozen=True)
class HostedDraftMediaRecord:
    draft_id: str
    asset_id: str
    sort_order: int
    role: str


@dataclass(frozen=True)
class HostedDraftRecord:
    id: str
    account_id: str
    post_type: str
    caption: Optional[str]
    status: str
    scheduled_for: Optional[str]
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class HostedPublishAttemptRecord:
    id: str
    draft_id: str
    account_id: str
    meta_connection_id: str
    instagram_account_id: str
    post_type: str
    caption: Optional[str]
    media_urls: list[str]
    status: str
    status_message: Optional[str]
    published_media_id: Optional[str]
    published_url: Optional[str]
    claim_worker_id: Optional[str]
    claimed_at: Optional[str]
    claim_expires_at: Optional[str]
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class HostedPublishJob:
    attempt: HostedPublishAttemptRecord
    draft: HostedDraftRecord
    connection: MetaConnectionRecord
    media_assets: list[HostedMediaAssetRecord]
    media_urls: list[str]
    access_token: str


@dataclass(frozen=True)
class HostedPublishExecutionResult:
    published_media_id: str
    published_url: Optional[str] = None
    status_code: Optional[str] = None
    status_message: Optional[str] = None


@dataclass(frozen=True)
class HostedDraftApprovalRecord:
    id: int
    draft_id: str
    account_id: str
    approval_type: str
    approved_by: Optional[str]
    approved_at: str
    notes: Optional[str]
    invalidated_at: Optional[str]
    invalidation_reason: Optional[str]


@dataclass(frozen=True)
class BillingSubscriptionRecord:
    account_id: str
    stripe_customer_id: str
    stripe_subscription_id: Optional[str]
    tier: str
    status: str
    current_period_end: Optional[str]
    cancel_at_period_end: bool
    payment_grace_ends_at: Optional[str]
    last_event_id: Optional[str]
    updated_at: str


@dataclass(frozen=True)
class AccountDeletionRecord:
    account_id: str
    requested_at: str
    scheduled_purge_at: str
    canceled_at: Optional[str]
    purged_at: Optional[str]


@dataclass(frozen=True)
class HostedOnboardingProfileRecord:
    account_id: str
    title: str
    goal_statement: str
    target_audience: Optional[str]
    content_pillars: list[str]
    desired_cadence: Optional[str]
    success_metrics: list[str]
    strategy_notes: Optional[str]
    constraints: list[str]
    reviewed_by: Optional[str]
    updated_at: str


@dataclass(frozen=True)
class HostedWorkerRunResult:
    processed_attempt_id: Optional[str]
    status: str
    detail: str


@dataclass(frozen=True)
class HostedWorkerRunRecord:
    id: int
    account_id: Optional[str]
    draft_id: Optional[str]
    publish_attempt_id: Optional[str]
    status: str
    detail: str
    started_at: str
    finished_at: str


@dataclass(frozen=True)
class HostedWorkerBatchResult:
    requested_max_attempts: int
    processed_count: int
    results: list[HostedWorkerRunResult]


@dataclass(frozen=True)
class HostedBackgroundWorkerRuntimeRecord:
    enabled: bool
    running: bool
    thread_alive: bool
    poll_interval_seconds: float
    max_attempts_per_cycle: int
    worker_id: str
    started_at: Optional[str]
    stopped_at: Optional[str]
    last_cycle_started_at: Optional[str]
    last_cycle_finished_at: Optional[str]
    last_result_status: Optional[str]
    last_result_detail: Optional[str]
    last_active_result_status: Optional[str]
    last_active_result_detail: Optional[str]
    last_active_finished_at: Optional[str]
    last_batch_processed_count: int
    total_processed_count: int
    cycle_count: int
    idle_cycle_count: int
    last_error: Optional[str]


@dataclass(frozen=True)
class HostedMetaKeyVersionRecord:
    dek_version: int
    status: str
    activated_at: str
    retired_at: Optional[str]
    rotation_note: Optional[str]


@dataclass(frozen=True)
class HostedMetaKeyRotationRecord:
    id: int
    account_id: str
    previous_dek_version: int
    target_dek_version: int
    rotated_connection_count: int
    requested_at: str
    note: Optional[str]


@dataclass(frozen=True)
class HostedMetaKeyProvider:
    provider_mode: str
    master_key: str
    keyring: dict[int, str]
    active_dek_version: int
    provider_reference: Optional[str]
    key_references: dict[int, str]
    kms_client: Optional[Any] = None

    @property
    def uses_explicit_keyring(self) -> bool:
        return bool(self.keyring)

    @property
    def uses_external_kms(self) -> bool:
        return self.kms_client is not None and bool(self.key_references) and not self.keyring

    @property
    def available_versions(self) -> list[int]:
        return sorted(self.keyring or self.key_references)


_TIER_STORAGE_LIMITS_BYTES = {
    "trial": 5 * 1024 * 1024 * 1024,
    "hobby": 5 * 1024 * 1024 * 1024,
    "pro": 25 * 1024 * 1024 * 1024,
    "studio": 100 * 1024 * 1024 * 1024,
    "churned": 0,
}
_TIER_MONTHLY_PUBLISH_CAPS = {
    "trial": 5,
    "hobby": 10,
    "pro": 50,
    "studio": None,
    "churned": 0,
}
_TIER_META_CONNECTION_CAPS = {
    "trial": 1,
    "hobby": 1,
    "pro": 3,
    "studio": 10,
    "churned": 0,
}
_SUPPORTED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
_SUPPORTED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v"}
_DEFAULT_SIGNED_URL_TTL_SECONDS = 900
_TRIAL_PUBLISH_CAP = 5
_EMAIL_VERIFICATION_TTL_HOURS = 24
_META_OAUTH_STATE_TTL_MINUTES = 15
_PAYMENT_GRACE_PERIOD_DAYS = 3
_ACCOUNT_DELETION_GRACE_DAYS = 30
_QUARTERLY_DEK_ROTATION_DAYS = 90
_HOSTED_WORKER_LEASE_SECONDS = 300
_HOSTED_SESSION_COOKIE = "post_relay_session"
_HOSTED_SESSION_COOKIE_MAX_AGE_SECONDS = 60 * 60 * 24 * 30


class HostedBackgroundWorkerController:
    def __init__(
        self,
        *,
        enabled: bool,
        open_connection,
        storage_root: Path,
        media_storage_provider: HostedMediaStorageProvider,
        publish_queue_broker: HostedPublishQueueBroker,
        master_key: str,
        meta_key_provider: Optional[HostedMetaKeyProvider],
        publish_executor,
        poll_interval_seconds: float,
        max_attempts_per_cycle: int,
        lease_seconds: int = _HOSTED_WORKER_LEASE_SECONDS,
        worker_id: Optional[str] = None,
    ):
        if poll_interval_seconds <= 0:
            raise HostedApiError("Hosted background worker poll interval must be > 0 seconds.")
        if max_attempts_per_cycle < 1:
            raise HostedApiError("Hosted background worker max attempts per cycle must be >= 1.")
        self._enabled = bool(enabled)
        self._open_connection = open_connection
        self._storage_root = storage_root
        self._media_storage_provider = media_storage_provider
        self._publish_queue_broker = publish_queue_broker
        self._master_key = master_key
        self._meta_key_provider = meta_key_provider
        self._publish_executor = publish_executor
        self._poll_interval_seconds = float(poll_interval_seconds)
        self._max_attempts_per_cycle = int(max_attempts_per_cycle)
        self._lease_seconds = int(lease_seconds)
        self._worker_id = worker_id or f"hosted-background-{uuid4()}"
        self._lock = Lock()
        self._stop_event = Event()
        self._wake_event = Event()
        self._thread: Optional[Thread] = None
        self._running = False
        self._started_at: Optional[str] = None
        self._stopped_at: Optional[str] = None
        self._last_cycle_started_at: Optional[str] = None
        self._last_cycle_finished_at: Optional[str] = None
        self._last_result_status: Optional[str] = None
        self._last_result_detail: Optional[str] = None
        self._last_active_result_status: Optional[str] = None
        self._last_active_result_detail: Optional[str] = None
        self._last_active_finished_at: Optional[str] = None
        self._last_batch_processed_count = 0
        self._total_processed_count = 0
        self._cycle_count = 0
        self._idle_cycle_count = 0
        self._last_error: Optional[str] = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    def start(self) -> None:
        if not self._enabled:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.set()
            self._running = True
            self._started_at = _now_iso()
            self._stopped_at = None
            thread = Thread(target=self._run_loop, name="post-relay-hosted-background-worker", daemon=True)
            self._thread = thread
        thread.start()

    def stop(self, timeout_seconds: float = 5.0) -> None:
        with self._lock:
            thread = self._thread
            self._stop_event.set()
            self._wake_event.set()
        if thread is not None:
            thread.join(timeout=timeout_seconds)
        with self._lock:
            self._running = False
            self._stopped_at = _now_iso()

    def wake(self) -> None:
        if not self._enabled:
            return
        self._wake_event.set()

    def snapshot(self) -> HostedBackgroundWorkerRuntimeRecord:
        with self._lock:
            thread_alive = self._thread is not None and self._thread.is_alive()
            return HostedBackgroundWorkerRuntimeRecord(
                enabled=self._enabled,
                running=self._running,
                thread_alive=thread_alive,
                poll_interval_seconds=self._poll_interval_seconds,
                max_attempts_per_cycle=self._max_attempts_per_cycle,
                worker_id=self._worker_id,
                started_at=self._started_at,
                stopped_at=self._stopped_at,
                last_cycle_started_at=self._last_cycle_started_at,
                last_cycle_finished_at=self._last_cycle_finished_at,
                last_result_status=self._last_result_status,
                last_result_detail=self._last_result_detail,
                last_active_result_status=self._last_active_result_status,
                last_active_result_detail=self._last_active_result_detail,
                last_active_finished_at=self._last_active_finished_at,
                last_batch_processed_count=self._last_batch_processed_count,
                total_processed_count=self._total_processed_count,
                cycle_count=self._cycle_count,
                idle_cycle_count=self._idle_cycle_count,
                last_error=self._last_error,
            )

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            self._run_cycle()
            self._wake_event.clear()
            self._wake_event.wait(self._poll_interval_seconds)
        with self._lock:
            self._running = False
            self._stopped_at = _now_iso()

    def _run_cycle(self) -> None:
        with self._lock:
            self._cycle_count += 1
            self._last_cycle_started_at = _now_iso()
            self._last_error = None
        connection = None
        try:
            connection = self._open_connection()
            result = run_hosted_publish_worker_batch(
                connection,
                storage_root=self._storage_root,
                media_storage_provider=self._media_storage_provider,
                publish_queue_broker=self._publish_queue_broker,
                master_key=self._master_key,
                meta_key_provider=self._meta_key_provider,
                publish_executor=self._publish_executor,
                max_attempts=self._max_attempts_per_cycle,
                worker_id=self._worker_id,
                lease_seconds=self._lease_seconds,
                record_idle_run=False,
            )
        except Exception as error:
            safe_message = redact_secrets(str(error), [])
            with self._lock:
                self._last_cycle_finished_at = _now_iso()
                self._last_result_status = "failed"
                self._last_result_detail = safe_message
                self._last_batch_processed_count = 0
                self._last_error = safe_message
            if connection is not None:
                rollback = getattr(connection, "rollback", None)
                if callable(rollback):
                    try:
                        rollback()
                    except Exception:
                        pass
        else:
            processed_count = result.processed_count
            if processed_count == 0:
                cycle_status = "idle"
                cycle_detail = "No due queued hosted publish attempts were found."
            elif any(item.status == "failed" for item in result.results):
                cycle_status = "failed"
                cycle_detail = f"Processed {processed_count} hosted publish attempt(s); at least one failed."
            else:
                cycle_status = "published"
                cycle_detail = f"Processed {processed_count} hosted publish attempt(s)."
            finished_at = _now_iso()
            with self._lock:
                self._last_cycle_finished_at = finished_at
                self._last_result_status = cycle_status
                self._last_result_detail = cycle_detail
                self._last_batch_processed_count = processed_count
                self._total_processed_count += processed_count
                if processed_count == 0:
                    self._idle_cycle_count += 1
                else:
                    self._last_active_result_status = cycle_status
                    self._last_active_result_detail = cycle_detail
                    self._last_active_finished_at = finished_at
                self._last_error = None
        finally:
            if connection is not None:
                close = getattr(connection, "close", None)
                if callable(close):
                    close()


class SignupRequest(BaseModel):
    email: str
    password: str = Field(min_length=8)


class LoginRequest(BaseModel):
    email: str
    password: str = Field(min_length=8)


class EmailVerificationConfirmRequest(BaseModel):
    token: str = Field(min_length=1)


class MetaConnectionRequest(BaseModel):
    access_token: Optional[str] = None
    page_id: Optional[str] = None
    instagram_account_id: Optional[str] = None
    oauth_code: Optional[str] = None
    oauth_state: Optional[str] = None
    redirect_uri: Optional[str] = None
    status: str = "active"


class HostedUploadItemRequest(BaseModel):
    filename: str = Field(min_length=1)
    content_base64: str = Field(min_length=1)
    content_type: Optional[str] = None


class HostedUploadRequest(BaseModel):
    items: list[HostedUploadItemRequest] = Field(min_length=1)


class HostedDraftCreateRequest(BaseModel):
    media_asset_ids: list[str] = Field(min_length=1)
    post_type: Optional[str] = None
    caption: Optional[str] = None


class HostedPublishRequest(BaseModel):
    execute: bool = False
    meta_connection_id: Optional[str] = None


class HostedOnboardingGoalRequest(BaseModel):
    title: str = Field(min_length=1)
    goal_statement: str = Field(min_length=1)
    target_audience: Optional[str] = None
    content_pillars: list[str] = Field(default_factory=list)
    desired_cadence: Optional[str] = None
    success_metrics: list[str] = Field(default_factory=list)
    strategy_notes: Optional[str] = None
    constraints: list[str] = Field(default_factory=list)
    reviewed_by: Optional[str] = None
    change_note: Optional[str] = None


class HostedDraftPatchRequest(BaseModel):
    caption: Optional[str] = None
    post_type: Optional[str] = None


class HostedDraftApprovalRequest(BaseModel):
    approved_by: Optional[str] = None
    notes: Optional[str] = None


class HostedDraftScheduleRequest(BaseModel):
    scheduled_for: str = Field(min_length=1)


class HostedMetaTokenRotationRequest(BaseModel):
    target_dek_version: int = Field(ge=1)
    note: Optional[str] = None


def build_hosted_meta_key_provider(
    *,
    master_key: str,
    meta_keyring: Optional[Mapping[int, str]] = None,
    active_meta_dek_version: Optional[int] = None,
    provider_reference: Optional[str] = None,
    key_references: Optional[Mapping[int, str]] = None,
    kms_client: Optional[Any] = None,
) -> HostedMetaKeyProvider:
    normalized_keyring: dict[int, str] = {}
    normalized_key_references: dict[int, str] = {}
    if meta_keyring:
        for raw_version, raw_secret in meta_keyring.items():
            version = int(raw_version)
            secret = str(raw_secret).strip()
            if version < 1:
                raise HostedApiError(f"Hosted Meta key version must be >= 1; received {version}.")
            if not secret:
                raise HostedApiError(f"Hosted Meta key material for version {version} must not be empty.")
            normalized_keyring[version] = secret
    if key_references:
        for raw_version, raw_reference in key_references.items():
            version = int(raw_version)
            reference = str(raw_reference).strip()
            if version < 1:
                raise HostedApiError(f"Hosted Meta key reference version must be >= 1; received {version}.")
            if not reference:
                raise HostedApiError(f"Hosted Meta key reference for version {version} must not be empty.")
            normalized_key_references[version] = reference
    if normalized_key_references and normalized_keyring:
        missing_versions = sorted(set(normalized_keyring) - set(normalized_key_references))
        if missing_versions:
            raise HostedApiError(
                f"Hosted Meta key references are missing for configured versions: {', '.join(str(item) for item in missing_versions)}."
            )
    if kms_client is not None:
        if normalized_keyring:
            raise HostedApiError("External hosted KMS mode requires key references without a local keyring.")
        if not normalized_key_references:
            raise HostedApiError("External hosted KMS mode requires versioned key references.")
        resolved_active = int(active_meta_dek_version or max(normalized_key_references))
        if resolved_active not in normalized_key_references:
            raise HostedApiError(
                f"Active hosted Meta key version {resolved_active} is not present in the configured KMS key references."
            )
        return HostedMetaKeyProvider(
            provider_mode="external_kms_envelope",
            master_key=master_key,
            keyring={},
            active_dek_version=resolved_active,
            provider_reference=_blank_to_none(provider_reference),
            key_references=normalized_key_references,
            kms_client=kms_client,
        )
    if normalized_keyring:
        resolved_active = int(active_meta_dek_version or max(normalized_keyring))
        if resolved_active not in normalized_keyring:
            raise HostedApiError(
                f"Active hosted Meta key version {resolved_active} is not present in the configured keyring."
            )
        return HostedMetaKeyProvider(
            provider_mode="kms_backed_keyring" if normalized_key_references else "explicit_keyring",
            master_key=master_key,
            keyring=normalized_keyring,
            active_dek_version=resolved_active,
            provider_reference=_blank_to_none(provider_reference),
            key_references=normalized_key_references,
            kms_client=None,
        )
    if normalized_key_references:
        raise HostedApiError("Hosted Meta key references without local key material require an external KMS client.")
    return HostedMetaKeyProvider(
        provider_mode="legacy_master_key",
        master_key=master_key,
        keyring={},
        active_dek_version=int(active_meta_dek_version or _DEK_VERSION),
        provider_reference=_blank_to_none(provider_reference),
        key_references={},
        kms_client=None,
    )


def build_hosted_email_delivery_provider(
    *,
    provider: str = "local_outbox",
    from_address: Optional[str] = None,
    reply_to: Optional[str] = None,
    api_key: Optional[str] = None,
) -> HostedEmailDeliveryProvider:
    resolved_provider = str(provider or "").strip() or "local_outbox"
    if resolved_provider not in _HOSTED_EMAIL_DELIVERY_MODES:
        raise HostedApiError(f"Unsupported hosted email delivery mode: {resolved_provider}")
    return HostedEmailDeliveryProvider(
        provider=resolved_provider,
        from_address=_blank_to_none(from_address),
        reply_to=_blank_to_none(reply_to),
        api_key=_blank_to_none(api_key),
    )


def build_hosted_media_storage_provider(
    *,
    provider: str = "local_filesystem",
    storage_root: Optional[Path] = None,
    object_store_client: Optional[Any] = None,
    key_prefix: Optional[str] = None,
) -> HostedMediaStorageProvider:
    resolved_provider = str(provider or "").strip() or "local_filesystem"
    if resolved_provider not in _HOSTED_MEDIA_STORAGE_MODES:
        raise HostedApiError(f"Unsupported hosted media storage mode: {resolved_provider}")
    if resolved_provider == "local_filesystem":
        return HostedMediaStorageProvider(
            provider=resolved_provider,
            storage_root=storage_root,
            object_store_client=None,
            key_prefix=_blank_to_none(key_prefix),
        )
    if object_store_client is None:
        raise HostedApiError("Managed object storage mode requires an object store client.")
    return HostedMediaStorageProvider(
        provider=resolved_provider,
        storage_root=storage_root,
        object_store_client=object_store_client,
        key_prefix=_blank_to_none(key_prefix),
    )


def build_hosted_publish_queue_broker(
    *,
    provider: str = "db_only",
    queue_client: Optional[Any] = None,
    queue_name: Optional[str] = None,
) -> HostedPublishQueueBroker:
    resolved_provider = str(provider or "").strip() or "db_only"
    if resolved_provider not in _HOSTED_PUBLISH_QUEUE_MODES:
        raise HostedApiError(f"Unsupported hosted publish queue mode: {resolved_provider}")
    if resolved_provider == "db_only":
        return HostedPublishQueueBroker(
            provider=resolved_provider,
            queue_client=None,
            queue_name=str(queue_name or "hosted-publish"),
        )
    if queue_client is None:
        raise HostedApiError("External hosted publish queue mode requires a queue client.")
    resolved_queue_name = str(queue_name or "hosted-publish").strip()
    if not resolved_queue_name:
        raise HostedApiError("External hosted publish queue mode requires a non-empty queue name.")
    return HostedPublishQueueBroker(
        provider=resolved_provider,
        queue_client=queue_client,
        queue_name=resolved_queue_name,
    )


def create_hosted_api_app(
    *,
    db_path: Union[Path, str],
    master_key: str,
    meta_keyring: Optional[Mapping[int, str]] = None,
    active_meta_dek_version: Optional[int] = None,
    meta_key_provider_reference: Optional[str] = None,
    meta_key_references: Optional[Mapping[int, str]] = None,
    meta_kms_client: Optional[Any] = None,
    meta_token_encryption_algorithm: str = "pbkdf2_hmac_xor_v1",
    meta_oauth_app_id: Optional[str] = None,
    meta_oauth_app_secret: Optional[str] = None,
    meta_oauth_client_factory=None,
    storage_root: Optional[Path] = None,
    stripe_webhook_secret: Optional[str] = None,
    worker_auth_token: Optional[str] = None,
    publish_executor=None,
    background_worker_enabled: bool = False,
    background_worker_poll_interval_seconds: float = 30.0,
    background_worker_max_attempts: int = 10,
    require_email_verification: bool = False,
    email_delivery_mode: str = "local_outbox",
    email_from_address: Optional[str] = None,
    email_reply_to: Optional[str] = None,
    email_api_key: Optional[str] = None,
    email_sender: Optional[Callable[[HostedOutboundEmailRecord, HostedEmailDeliveryProvider], Any]] = None,
    media_storage_mode: str = "local_filesystem",
    media_object_store_client: Optional[Any] = None,
    media_storage_key_prefix: Optional[str] = None,
    publish_queue_mode: str = "db_only",
    publish_queue_client: Optional[Any] = None,
    publish_queue_name: Optional[str] = None,
) -> FastAPI:
    if not master_key.strip():
        raise HostedApiError("Hosted API master key must not be empty.")
    resolved_encryption_algorithm = normalize_meta_token_encryption_algorithm(meta_token_encryption_algorithm)
    resolved_meta_oauth_app_id = _blank_to_none(meta_oauth_app_id)
    resolved_meta_oauth_app_secret = _blank_to_none(meta_oauth_app_secret)
    resolved_db_target = resolve_database_target(db_path)
    default_storage_root = (
        db_path.parent / "hosted_uploads"
        if isinstance(db_path, Path)
        else Path.cwd() / ".post_relay_hosted" / "hosted_uploads"
    )
    media_storage_root = storage_root or default_storage_root
    meta_key_provider = build_hosted_meta_key_provider(
        master_key=master_key,
        meta_keyring=meta_keyring,
        active_meta_dek_version=active_meta_dek_version,
        provider_reference=meta_key_provider_reference,
        key_references=meta_key_references,
        kms_client=meta_kms_client,
    )
    email_delivery_provider = build_hosted_email_delivery_provider(
        provider=email_delivery_mode,
        from_address=email_from_address,
        reply_to=email_reply_to,
        api_key=email_api_key,
    )
    media_storage_provider = build_hosted_media_storage_provider(
        provider=media_storage_mode,
        storage_root=media_storage_root,
        object_store_client=media_object_store_client,
        key_prefix=media_storage_key_prefix,
    )
    publish_queue_broker = build_hosted_publish_queue_broker(
        provider=publish_queue_mode,
        queue_client=publish_queue_client,
        queue_name=publish_queue_name,
    )
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        background_worker.start()
        try:
            yield
        finally:
            background_worker.stop()

    app = FastAPI(lifespan=lifespan)

    def open_connection():
        connection = (
            connect_db(db_path)
            if resolved_db_target.backend == "sqlite"
            else connect_hosted_runtime_db(db_path)
        )
        initialize_hosted_runtime_db(connection)
        sync_hosted_meta_key_versions(connection, key_provider=meta_key_provider)
        return connection

    background_worker = HostedBackgroundWorkerController(
        enabled=background_worker_enabled,
        open_connection=open_connection,
        storage_root=media_storage_root,
        media_storage_provider=media_storage_provider,
        publish_queue_broker=publish_queue_broker,
        master_key=master_key,
        meta_key_provider=meta_key_provider,
        publish_executor=publish_executor,
        poll_interval_seconds=background_worker_poll_interval_seconds,
        max_attempts_per_cycle=background_worker_max_attempts,
    )
    app.state.hosted_background_worker = background_worker

    def resolve_account_from_session(
        *,
        authorization: Optional[str] = None,
        session_token: Optional[str] = None,
    ) -> AccountRecord:
        token = _resolve_session_token(authorization=authorization, session_token=session_token)
        connection = open_connection()
        account = get_account_by_session_token(connection, token)
        if account is None:
            raise HTTPException(status_code=401, detail="Invalid or expired session")
        reconcile_account_billing_state(connection, account_id=account.id)
        refreshed = get_account(connection, account.id)
        if refreshed is None:
            raise HTTPException(status_code=401, detail="Account is no longer available")
        return refreshed

    @app.get("/api/health/live")
    def health_live():
        return {
            "status": "ok",
            "service": "hosted_api",
            "checked_at": _now_iso(),
        }

    @app.get("/api/health/ready")
    def health_ready():
        started = monotonic()
        try:
            health = build_hosted_service_health(
                db_path=db_path,
                media_storage_provider=media_storage_provider,
                publish_queue_broker=publish_queue_broker,
                master_key=master_key,
                key_provider=meta_key_provider,
            )
        except HostedApiError as error:
            _record_hosted_service_health_observation_safe(
                db_path=db_path,
                status="fail",
                detail=str(error),
                latency_ms=max(int((monotonic() - started) * 1000), 0),
            )
            raise HTTPException(status_code=503, detail=str(error)) from error
        _record_hosted_service_health_observation_safe(
            db_path=db_path,
            status="ok",
            detail="Hosted API readiness passed.",
            latency_ms=max(int((monotonic() - started) * 1000), 0),
        )
        return health

    @app.get("/api/health/slo-summary")
    def health_slo_summary(window_days: int = Query(30, ge=1, le=365)):
        connection = open_connection()
        return summarize_hosted_service_health(connection, window_days=window_days)

    def require_account(
        authorization: Optional[str] = Header(None),
        post_relay_session: Optional[str] = Cookie(None),
    ) -> AccountRecord:
        return resolve_account_from_session(authorization=authorization, session_token=post_relay_session)

    def ensure_verified_account(account: AccountRecord) -> None:
        if require_email_verification and account.email_verified_at is None:
            raise HTTPException(status_code=403, detail="Email verification required before using the hosted workflow.")

    def build_meta_oauth_client(*, access_token: str = ""):
        if not resolved_meta_oauth_app_id or not resolved_meta_oauth_app_secret:
            raise HostedApiError("Hosted Meta OAuth app credentials are not configured.")
        config = MetaGraphConfig(
            access_token=access_token,
            page_id=None,
            instagram_account_id=None,
            app_id=resolved_meta_oauth_app_id,
            app_secret=resolved_meta_oauth_app_secret,
        )
        factory = meta_oauth_client_factory or MetaGraphClient
        return factory(config)

    def require_worker_token(x_worker_token: Optional[str] = Header(None)) -> None:
        configured = (worker_auth_token or "").strip()
        if not configured:
            return
        supplied = (x_worker_token or "").strip()
        if not supplied or not secrets.compare_digest(supplied, configured):
            raise HTTPException(status_code=401, detail="Invalid or missing worker token")

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/app", status_code=303)

    @app.get("/app/login", include_in_schema=False, response_class=HTMLResponse)
    def hosted_login_page(post_relay_session: Optional[str] = Cookie(None)):
        if post_relay_session:
            try:
                resolve_account_from_session(session_token=post_relay_session)
            except HTTPException:
                pass
            else:
                return RedirectResponse("/app", status_code=303)
        return HTMLResponse(_hosted_login_shell())

    @app.get("/app", include_in_schema=False, response_class=HTMLResponse)
    def hosted_dashboard_page(post_relay_session: Optional[str] = Cookie(None)):
        if not post_relay_session:
            return RedirectResponse("/app/login", status_code=303)
        try:
            account = resolve_account_from_session(session_token=post_relay_session)
        except HTTPException:
            return RedirectResponse("/app/login", status_code=303)
        return HTMLResponse(_hosted_dashboard_shell(account))

    @app.get("/app/drafts/{draft_id}", include_in_schema=False, response_class=HTMLResponse)
    def hosted_draft_page(draft_id: str, post_relay_session: Optional[str] = Cookie(None)):
        if not post_relay_session:
            return RedirectResponse("/app/login", status_code=303)
        try:
            account = resolve_account_from_session(session_token=post_relay_session)
        except HTTPException:
            return RedirectResponse("/app/login", status_code=303)
        connection = open_connection()
        draft = get_hosted_draft(connection, account_id=account.id, draft_id=draft_id)
        if draft is None:
            raise HTTPException(status_code=404, detail=f"Unknown hosted draft {draft_id}")
        return HTMLResponse(_hosted_draft_shell(account, draft_id=draft_id))

    @app.post("/api/accounts/signup")
    def signup(payload: SignupRequest, response: Response):
        connection = open_connection()
        try:
            account, session = create_account_with_session(connection, email=payload.email, password=payload.password)
            verification = issue_account_email_verification_token(connection, account_id=account.id)
            verification_email = queue_account_verification_email(
                connection,
                account=account,
                verification=verification,
                email_provider=email_delivery_provider,
                email_sender=email_sender,
            )
        except HostedApiError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        _set_hosted_session_cookie(response, session.token)
        return {
            "account_id": account.id,
            "email": account.email,
            "tier": account.tier,
            "trial_ends_at": account.trial_ends_at,
            "email_verified": account.email_verified_at is not None,
            "email_verification_required": require_email_verification,
            "email_verification_token_preview": verification.token,
            "email_verification_expires_at": verification.expires_at,
            "verification_email": _serialize_hosted_outbound_email_summary(verification_email),
            "api_token": session.token,
        }

    @app.post("/api/accounts/login")
    def login(payload: LoginRequest, response: Response):
        connection = open_connection()
        try:
            account, session = authenticate_account(connection, email=payload.email, password=payload.password)
        except HostedApiError as error:
            raise HTTPException(status_code=401, detail=str(error)) from error
        _set_hosted_session_cookie(response, session.token)
        return {
            "account_id": account.id,
            "email": account.email,
            "tier": account.tier,
            "trial_ends_at": account.trial_ends_at,
            "api_token": session.token,
        }

    @app.post("/api/accounts/logout")
    def logout(
        response: Response,
        authorization: Optional[str] = Header(None),
        post_relay_session: Optional[str] = Cookie(None),
    ):
        token = _resolve_session_token_or_none(authorization=authorization, session_token=post_relay_session)
        if token is not None:
            connection = open_connection()
            revoke_account_session(connection, token=token)
        _clear_hosted_session_cookie(response)
        return {"status": "ok"}

    @app.post("/api/accounts/verify-email/request")
    def request_email_verification(account: AccountRecord = Depends(require_account)):
        connection = open_connection()
        try:
            verification = issue_account_email_verification_token(connection, account_id=account.id)
            verification_email = queue_account_verification_email(
                connection,
                account=account,
                verification=verification,
                email_provider=email_delivery_provider,
                email_sender=email_sender,
            )
        except HostedApiError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {
            "account_id": account.id,
            "email": account.email,
            "email_verified": False,
            "email_verification_token_preview": verification.token,
            "email_verification_expires_at": verification.expires_at,
            "verification_email": _serialize_hosted_outbound_email_summary(verification_email),
        }

    @app.post("/api/accounts/verify-email/confirm")
    def confirm_email_verification(payload: EmailVerificationConfirmRequest):
        connection = open_connection()
        try:
            account = verify_account_email_token(connection, token=payload.token)
        except HostedApiError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {
            "account_id": account.id,
            "email": account.email,
            "email_verified": True,
            "email_verified_at": account.email_verified_at,
        }

    @app.get("/api/account/email-outbox")
    def account_email_outbox(account: AccountRecord = Depends(require_account)):
        connection = open_connection()
        messages = list_hosted_outbound_emails(connection, account_id=account.id)
        return {
            "items": [_serialize_hosted_outbound_email(item) for item in messages],
        }

    @app.get("/api/connect/meta/oauth-start")
    def connect_meta_oauth_start(
        redirect_uri: str = Query(..., min_length=1),
        account: AccountRecord = Depends(require_account),
    ):
        ensure_verified_account(account)
        connection = open_connection()
        try:
            state = create_account_meta_oauth_state(connection, account_id=account.id, redirect_uri=redirect_uri)
            auth_url = build_meta_oauth_authorization_url(
                MetaGraphConfig(
                    access_token="",
                    page_id=None,
                    instagram_account_id=None,
                    app_id=resolved_meta_oauth_app_id,
                    app_secret=resolved_meta_oauth_app_secret,
                ),
                redirect_uri=redirect_uri,
                state=state.state,
            )
        except (HostedApiError, MetaGraphConfigError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {
            "account_id": account.id,
            "redirect_uri": redirect_uri,
            "state": state.state,
            "expires_at": state.expires_at,
            "authorization_url": auth_url,
        }

    @app.get("/api/account/me")
    def account_me(account: AccountRecord = Depends(require_account)):
        connection = open_connection()
        meta_connections = list_meta_connections(connection, account_id=account.id)
        storage_bytes_used = get_hosted_storage_bytes_used(connection, account_id=account.id)
        draft_count = count_hosted_drafts(connection, account_id=account.id)
        billing = get_billing_subscription(connection, account_id=account.id)
        deletion = get_account_deletion(connection, account_id=account.id)
        return {
            "account_id": account.id,
            "email": account.email,
            "email_verified": account.email_verified_at is not None,
            "email_verified_at": account.email_verified_at,
            "email_verification_required": require_email_verification,
            "tier": account.tier,
            "trial_ends_at": account.trial_ends_at,
            "meta_connection_count": len(meta_connections),
            "meta_connection_limit": _meta_connection_cap_for_tier(account.tier),
            "hosted_draft_count": draft_count,
            "storage_bytes_used": storage_bytes_used,
            "storage_bytes_limit": _storage_limit_bytes_for_tier(account.tier),
            "billing_status": None if billing is None else billing.status,
            "payment_grace_ends_at": None if billing is None else billing.payment_grace_ends_at,
            "scheduled_purge_at": None if deletion is None else deletion.scheduled_purge_at,
        }

    @app.post("/api/connect/meta")
    def connect_meta(payload: MetaConnectionRequest, account: AccountRecord = Depends(require_account)):
        ensure_verified_account(account)
        connection = open_connection()
        try:
            if _blank_to_none(payload.access_token):
                page_id = _required_meta_oauth_selection_value(payload.page_id, "page_id")
                instagram_account_id = _required_meta_oauth_selection_value(
                    payload.instagram_account_id,
                    "instagram_account_id",
                )
                record = upsert_meta_connection(
                    connection,
                    account_id=account.id,
                    account_tier=account.tier,
                    access_token=str(payload.access_token),
                    page_id=page_id,
                    instagram_account_id=instagram_account_id,
                    status=payload.status,
                    master_key=master_key,
                    meta_key_provider=meta_key_provider,
                    encryption_algorithm=resolved_encryption_algorithm,
                )
                oauth_result = None
            else:
                oauth_result = connect_meta_via_oauth_callback(
                    connection,
                    account_id=account.id,
                    account_tier=account.tier,
                    oauth_code=_required_meta_oauth_selection_value(payload.oauth_code, "oauth_code"),
                    oauth_state=_required_meta_oauth_selection_value(payload.oauth_state, "oauth_state"),
                    redirect_uri=_required_meta_oauth_selection_value(payload.redirect_uri, "redirect_uri"),
                    requested_page_id=_blank_to_none(payload.page_id),
                    requested_instagram_account_id=_blank_to_none(payload.instagram_account_id),
                    status=payload.status,
                    master_key=master_key,
                    meta_key_provider=meta_key_provider,
                    encryption_algorithm=resolved_encryption_algorithm,
                    client_factory=build_meta_oauth_client,
                )
                record = oauth_result["connection"]
        except (HostedApiError, MetaGraphConfigError, MetaGraphRequestError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        response = {
            "connection_id": record.id,
            "page_id": record.page_id,
            "instagram_account_id": record.instagram_account_id,
            "status": record.status,
        }
        if oauth_result is not None:
            response.update(
                {
                    "oauth_connected": True,
                    "oauth_state": oauth_result["oauth_state"],
                    "oauth_access_token_expires_at": oauth_result["access_token_expires_at"],
                    "discovered_page_name": oauth_result["page_name"],
                    "discovered_instagram_username": oauth_result["instagram_username"],
                }
            )
        return response

    @app.get("/api/onboarding/goal")
    def get_onboarding_goal(account: AccountRecord = Depends(require_account)):
        connection = open_connection()
        profile = get_hosted_onboarding_profile(connection, account_id=account.id)
        if profile is None:
            raise HTTPException(status_code=404, detail="No hosted onboarding goal has been saved yet")
        return _serialize_hosted_onboarding_profile(profile)

    @app.put("/api/onboarding/goal")
    def put_onboarding_goal(payload: HostedOnboardingGoalRequest, account: AccountRecord = Depends(require_account)):
        ensure_verified_account(account)
        connection = open_connection()
        profile = upsert_hosted_onboarding_profile(
            connection,
            account_id=account.id,
            title=payload.title,
            goal_statement=payload.goal_statement,
            target_audience=payload.target_audience,
            content_pillars=payload.content_pillars,
            desired_cadence=payload.desired_cadence,
            success_metrics=payload.success_metrics,
            strategy_notes=payload.strategy_notes,
            constraints=payload.constraints,
            reviewed_by=payload.reviewed_by,
            change_note=payload.change_note,
        )
        return _serialize_hosted_onboarding_profile(profile)

    @app.get("/api/meta/connections")
    def meta_connections(account: AccountRecord = Depends(require_account)):
        connection = open_connection()
        return {
            "items": [
                {
                    "connection_id": item.id,
                    "encryption_algorithm": item.encryption_algorithm,
                    "encryption_provider_mode": item.encryption_provider_mode,
                    "encryption_key_reference": item.encryption_key_reference,
                    "encryption_dek_version": item.encryption_dek_version,
                    "page_id": item.page_id,
                    "instagram_account_id": item.instagram_account_id,
                    "status": item.status,
                    "connected_at": item.connected_at,
                }
                for item in list_meta_connections(connection, account_id=account.id)
            ]
        }

    @app.get("/api/security/meta-token-keys")
    def meta_token_keys(account: AccountRecord = Depends(require_account)):
        connection = open_connection()
        return build_hosted_meta_key_status(connection, account_id=account.id, key_provider=meta_key_provider)

    @app.post("/api/security/meta-token-rotate")
    def rotate_meta_tokens(payload: HostedMetaTokenRotationRequest, account: AccountRecord = Depends(require_account)):
        connection = open_connection()
        try:
            rotation = rotate_account_meta_tokens(
                connection,
                account_id=account.id,
                master_key=master_key,
                meta_key_provider=meta_key_provider,
                target_dek_version=payload.target_dek_version,
                note=payload.note,
                encryption_algorithm=resolved_encryption_algorithm,
            )
        except HostedApiError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return _serialize_hosted_meta_key_rotation(rotation)

    @app.post("/api/media/uploads")
    def upload_media_assets(payload: HostedUploadRequest, account: AccountRecord = Depends(require_account)):
        ensure_verified_account(account)
        connection = open_connection()
        try:
            items = store_hosted_media_assets(
                connection,
                account=account,
                storage_root=media_storage_root,
                media_storage_provider=media_storage_provider,
                uploads=payload.items,
            )
        except HostedApiError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {
            "items": [
                {
                    "asset_id": item.id,
                    "filename": item.original_filename,
                    "media_type": item.media_type,
                    "content_type": item.content_type,
                    "byte_size": item.byte_size,
                    "width": item.width,
                    "height": item.height,
                    "status": item.status,
                }
                for item in items
            ]
        }

    @app.get("/api/media/assets")
    def list_media_assets(request: Request, account: AccountRecord = Depends(require_account)):
        connection = open_connection()
        items = list_hosted_media_assets(connection, account_id=account.id)
        return {
            "items": [
                _serialize_hosted_asset(
                    request,
                    item,
                    master_key=master_key,
                )
                for item in items
            ]
        }

    @app.get("/api/media/assets/{asset_id}")
    def get_media_asset(asset_id: str, request: Request, account: AccountRecord = Depends(require_account)):
        connection = open_connection()
        asset = get_hosted_media_asset(connection, account_id=account.id, asset_id=asset_id)
        if asset is None:
            raise HTTPException(status_code=404, detail=f"Unknown hosted media asset {asset_id}")
        return _serialize_hosted_asset(request, asset, master_key=master_key)

    @app.get("/api/media/assets/{asset_id}/content", name="download_hosted_media_asset")
    def download_media_asset(
        asset_id: str,
        expires_at: str = Query(...),
        signature: str = Query(...),
    ):
        connection = open_connection()
        asset = get_hosted_media_asset_by_id(connection, asset_id=asset_id)
        if asset is None or asset.deleted_at is not None or asset.status != "active":
            raise HTTPException(status_code=404, detail=f"Unknown hosted media asset {asset_id}")
        try:
            verify_hosted_asset_signature(
                asset_id=asset_id,
                expires_at=expires_at,
                signature=signature,
                master_key=master_key,
            )
        except HostedApiError as error:
            raise HTTPException(status_code=401, detail=str(error)) from error
        try:
            content = read_hosted_media_asset_bytes(
                media_storage_provider,
                storage_root=media_storage_root,
                asset=asset,
            )
        except HostedApiError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        return Response(content=content, media_type=asset.content_type or "application/octet-stream")

    @app.post("/api/drafts")
    def create_draft(payload: HostedDraftCreateRequest, request: Request, account: AccountRecord = Depends(require_account)):
        ensure_verified_account(account)
        connection = open_connection()
        try:
            draft, assets = create_hosted_draft(
                connection,
                account_id=account.id,
                media_asset_ids=payload.media_asset_ids,
                post_type=payload.post_type,
                caption=payload.caption,
            )
        except HostedApiError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return _serialize_hosted_draft(
            request,
            draft,
            assets,
            list_active_hosted_draft_approvals(connection, draft_id=draft.id),
            master_key=master_key,
        )

    @app.get("/api/drafts")
    def list_drafts(
        request: Request,
        status: Optional[str] = Query(None),
        post_type: Optional[str] = Query(None),
        limit: int = Query(50, ge=1, le=200),
        account: AccountRecord = Depends(require_account),
    ):
        connection = open_connection()
        drafts = list_hosted_drafts(
            connection,
            account_id=account.id,
            status=status,
            post_type=post_type,
            limit=limit,
        )
        return {
            "items": [
                _serialize_hosted_draft(
                    request,
                    draft,
                    list_hosted_draft_assets(connection, account_id=account.id, draft_id=draft.id),
                    list_active_hosted_draft_approvals(connection, draft_id=draft.id),
                    master_key=master_key,
                )
                for draft in drafts
            ],
            "count": len(drafts),
        }

    @app.get("/api/drafts/{draft_id}")
    def get_draft(draft_id: str, request: Request, account: AccountRecord = Depends(require_account)):
        connection = open_connection()
        draft = get_hosted_draft(connection, account_id=account.id, draft_id=draft_id)
        if draft is None:
            raise HTTPException(status_code=404, detail=f"Unknown hosted draft {draft_id}")
        assets = list_hosted_draft_assets(connection, account_id=account.id, draft_id=draft_id)
        approvals = list_active_hosted_draft_approvals(connection, draft_id=draft_id)
        return _serialize_hosted_draft(
            request,
            draft,
            assets,
            approvals,
            master_key=master_key,
        )

    @app.patch("/api/drafts/{draft_id}")
    def patch_draft(
        draft_id: str,
        payload: HostedDraftPatchRequest,
        request: Request,
        account: AccountRecord = Depends(require_account),
    ):
        ensure_verified_account(account)
        connection = open_connection()
        try:
            draft = update_hosted_draft_content(
                connection,
                account_id=account.id,
                draft_id=draft_id,
                caption=payload.caption,
                post_type=payload.post_type,
            )
        except HostedApiError as error:
            _raise_http_for_hosted_error(error)
        assets = list_hosted_draft_assets(connection, account_id=account.id, draft_id=draft_id)
        approvals = list_active_hosted_draft_approvals(connection, draft_id=draft_id)
        return _serialize_hosted_draft(request, draft, assets, approvals, master_key=master_key)

    @app.post("/api/drafts/{draft_id}/submit-review")
    def submit_draft_review(draft_id: str, request: Request, account: AccountRecord = Depends(require_account)):
        ensure_verified_account(account)
        connection = open_connection()
        try:
            draft = transition_hosted_draft_to_review(connection, account_id=account.id, draft_id=draft_id)
        except HostedApiError as error:
            _raise_http_for_hosted_error(error)
        assets = list_hosted_draft_assets(connection, account_id=account.id, draft_id=draft_id)
        approvals = list_active_hosted_draft_approvals(connection, draft_id=draft_id)
        return _serialize_hosted_draft(request, draft, assets, approvals, master_key=master_key)

    @app.post("/api/drafts/{draft_id}/approve-content")
    def approve_draft_content(
        draft_id: str,
        payload: HostedDraftApprovalRequest,
        request: Request,
        account: AccountRecord = Depends(require_account),
    ):
        ensure_verified_account(account)
        connection = open_connection()
        try:
            draft = approve_hosted_draft_content(
                connection,
                account_id=account.id,
                draft_id=draft_id,
                approved_by=payload.approved_by,
                notes=payload.notes,
            )
        except HostedApiError as error:
            _raise_http_for_hosted_error(error)
        assets = list_hosted_draft_assets(connection, account_id=account.id, draft_id=draft_id)
        approvals = list_active_hosted_draft_approvals(connection, draft_id=draft_id)
        return _serialize_hosted_draft(request, draft, assets, approvals, master_key=master_key)

    @app.post("/api/drafts/{draft_id}/schedule")
    def schedule_draft(
        draft_id: str,
        payload: HostedDraftScheduleRequest,
        request: Request,
        account: AccountRecord = Depends(require_account),
    ):
        ensure_verified_account(account)
        connection = open_connection()
        try:
            draft = schedule_hosted_draft(
                connection,
                account_id=account.id,
                draft_id=draft_id,
                scheduled_for=payload.scheduled_for,
            )
        except HostedApiError as error:
            _raise_http_for_hosted_error(error)
        assets = list_hosted_draft_assets(connection, account_id=account.id, draft_id=draft_id)
        approvals = list_active_hosted_draft_approvals(connection, draft_id=draft_id)
        return _serialize_hosted_draft(request, draft, assets, approvals, master_key=master_key)

    @app.post("/api/drafts/{draft_id}/approve-publish")
    def approve_draft_publish(
        draft_id: str,
        payload: HostedDraftApprovalRequest,
        request: Request,
        account: AccountRecord = Depends(require_account),
    ):
        ensure_verified_account(account)
        connection = open_connection()
        try:
            draft = approve_hosted_draft_publish(
                connection,
                account_id=account.id,
                draft_id=draft_id,
                approved_by=payload.approved_by,
                notes=payload.notes,
            )
        except HostedApiError as error:
            _raise_http_for_hosted_error(error)
        assets = list_hosted_draft_assets(connection, account_id=account.id, draft_id=draft_id)
        approvals = list_active_hosted_draft_approvals(connection, draft_id=draft_id)
        return _serialize_hosted_draft(request, draft, assets, approvals, master_key=master_key)

    @app.post("/api/drafts/{draft_id}/publish")
    def publish_draft(
        draft_id: str,
        payload: HostedPublishRequest,
        request: Request,
        account: AccountRecord = Depends(require_account),
    ):
        ensure_verified_account(account)
        connection = open_connection()
        draft = get_hosted_draft(connection, account_id=account.id, draft_id=draft_id)
        if draft is None:
            raise HTTPException(status_code=404, detail=f"Unknown hosted draft {draft_id}")
        assets = list_hosted_draft_assets(connection, account_id=account.id, draft_id=draft_id)
        try:
            attempt = create_hosted_publish_attempt(
                connection,
                request=request,
                account=account,
                draft=draft,
                assets=assets,
                master_key=master_key,
                execute=payload.execute,
                meta_connection_id=payload.meta_connection_id,
                publish_queue_broker=publish_queue_broker,
            )
        except HostedApiError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        if attempt.status == "queued":
            background_worker.wake()
        return _serialize_hosted_publish_attempt(attempt)

    @app.get("/api/drafts/{draft_id}/publish-attempts")
    def list_publish_attempts(draft_id: str, account: AccountRecord = Depends(require_account)):
        connection = open_connection()
        draft = get_hosted_draft(connection, account_id=account.id, draft_id=draft_id)
        if draft is None:
            raise HTTPException(status_code=404, detail=f"Unknown hosted draft {draft_id}")
        attempts = list_hosted_publish_attempts(connection, account_id=account.id, draft_id=draft_id)
        return {"items": [_serialize_hosted_publish_attempt(item) for item in attempts]}

    @app.get("/api/publish-attempts")
    def list_account_publish_attempts(
        status: Optional[str] = Query(None),
        due_only: bool = Query(False),
        limit: int = Query(50, ge=1, le=200),
        account: AccountRecord = Depends(require_account),
    ):
        connection = open_connection()
        if due_only:
            if status not in (None, "queued"):
                raise HTTPException(status_code=409, detail="due_only publish attempt listing only supports queued status.")
            attempts = list_account_due_queued_hosted_publish_attempts(
                connection,
                account_id=account.id,
                limit=limit,
            )
        else:
            attempts = list_hosted_publish_attempts(connection, account_id=account.id, status=status, limit=limit)
        return {
            "items": [_serialize_hosted_publish_attempt(item) for item in attempts],
            "count": len(attempts),
        }

    @app.post("/api/worker/publish/run-once")
    def run_publish_worker(_auth: None = Depends(require_worker_token)):
        connection = open_connection()
        try:
            result = run_hosted_publish_worker_once(
                connection,
                storage_root=media_storage_root,
                media_storage_provider=media_storage_provider,
                publish_queue_broker=publish_queue_broker,
                master_key=master_key,
                meta_key_provider=meta_key_provider,
                publish_executor=publish_executor,
            )
        except HostedApiError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return _serialize_hosted_worker_result(result)

    @app.post("/api/worker/publish/run-batch")
    def run_publish_worker_batch(
        max_attempts: int = Query(10, ge=1, le=100),
        _auth: None = Depends(require_worker_token),
    ):
        connection = open_connection()
        try:
            result = run_hosted_publish_worker_batch(
                connection,
                storage_root=media_storage_root,
                media_storage_provider=media_storage_provider,
                publish_queue_broker=publish_queue_broker,
                master_key=master_key,
                meta_key_provider=meta_key_provider,
                publish_executor=publish_executor,
                max_attempts=max_attempts,
            )
        except HostedApiError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return _serialize_hosted_worker_batch_result(result)

    @app.get("/api/worker/publish/runtime")
    def get_publish_worker_runtime(_auth: None = Depends(require_worker_token)):
        return _serialize_hosted_background_worker_runtime(background_worker.snapshot())

    @app.get("/api/worker/publish/runs")
    def list_publish_worker_runs(
        status: Optional[str] = Query(None),
        limit: int = Query(50, ge=1, le=200),
        account: AccountRecord = Depends(require_account),
    ):
        connection = open_connection()
        runs = list_hosted_worker_runs(connection, account_id=account.id, status=status, limit=limit)
        return {
            "items": [_serialize_hosted_worker_run(item) for item in runs],
            "count": len(runs),
        }

    @app.get("/api/worker/publish/status")
    def get_publish_worker_status(account: AccountRecord = Depends(require_account)):
        connection = open_connection()
        return build_hosted_worker_status(
            connection,
            account_id=account.id,
            runtime=background_worker.snapshot(),
        )

    @app.get("/api/account/export")
    def export_account(account: AccountRecord = Depends(require_account)):
        connection = open_connection()
        return build_account_export(connection, account_id=account.id, key_provider=meta_key_provider)

    @app.delete("/api/account")
    def delete_account(account: AccountRecord = Depends(require_account)):
        connection = open_connection()
        deletion = schedule_account_deletion(connection, account_id=account.id)
        return {
            "account_id": deletion.account_id,
            "requested_at": deletion.requested_at,
            "scheduled_purge_at": deletion.scheduled_purge_at,
        }

    @app.post("/api/billing/webhooks/stripe")
    async def stripe_webhook(request: Request):
        if not stripe_webhook_secret:
            raise HTTPException(status_code=503, detail="Stripe webhook secret is not configured")
        payload_bytes = await request.body()
        signature = request.headers.get("Stripe-Signature")
        try:
            verify_stripe_signature(payload_bytes, signature=signature, webhook_secret=stripe_webhook_secret)
        except HostedApiError as error:
            raise HTTPException(status_code=401, detail=str(error)) from error
        try:
            payload = json.loads(payload_bytes.decode("utf-8"))
        except json.JSONDecodeError as error:
            raise HTTPException(status_code=400, detail="Stripe webhook payload must be valid JSON") from error
        connection = open_connection()
        try:
            outcome = process_stripe_webhook_event(connection, payload)
        except HostedApiError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return outcome

    return app


def build_hosted_service_health(
    *,
    db_path: Union[Path, str],
    media_storage_provider: HostedMediaStorageProvider,
    publish_queue_broker: HostedPublishQueueBroker,
    master_key: str,
    key_provider: Optional[HostedMetaKeyProvider] = None,
) -> dict[str, Any]:
    try:
        connection = connect_hosted_runtime_db(db_path)
        initialize_hosted_runtime_db(connection)
        sync_hosted_meta_key_versions(
            connection,
            key_provider=key_provider or build_hosted_meta_key_provider(master_key=master_key),
        )
        connection.execute("select 1").fetchone()
        active_meta_key_version = get_active_hosted_meta_key_version(connection)
    except Exception as error:
        raise HostedApiError(f"Hosted API readiness failed: {error}") from error
    storage_ready = check_hosted_media_storage_ready(media_storage_provider)
    queue_ready = check_hosted_publish_queue_broker_ready(publish_queue_broker)
    return {
        "status": "ok",
        "service": "hosted_api",
        "checked_at": _now_iso(),
        "db_ready": True,
        "storage_ready": True,
        "queue_ready": queue_ready,
        "active_meta_dek_version": active_meta_key_version.dek_version,
        "meta_key_provider": (key_provider.provider_mode if key_provider is not None else "legacy_master_key"),
    }


def _raise_http_for_hosted_error(error: HostedApiError) -> None:
    message = str(error)
    if message.startswith("Unknown hosted draft "):
        raise HTTPException(status_code=404, detail=message) from error
    if message.startswith("Unknown hosted media asset "):
        raise HTTPException(status_code=404, detail=message) from error
    raise HTTPException(status_code=409, detail=message) from error


def _record_hosted_service_health_observation_safe(
    *,
    db_path: Union[Path, str],
    status: str,
    detail: str,
    latency_ms: int,
) -> None:
    try:
        connection = connect_hosted_runtime_db(db_path)
        initialize_hosted_runtime_db(connection)
        record_hosted_service_health_observation(
            connection,
            status=status,
            detail=detail,
            latency_ms=latency_ms,
        )
        connection.commit()
    except Exception:
        return


def record_hosted_service_health_observation(
    connection,
    *,
    status: str,
    detail: str,
    latency_ms: int,
    checked_at: Optional[str] = None,
) -> None:
    connection.execute(
        """
        insert into hosted_service_health_observations (
            status, detail, latency_ms, checked_at
        ) values (?, ?, ?, ?)
        """,
        (status, detail, max(latency_ms, 0), checked_at or _now_iso()),
    )


def record_hosted_service_health_import(
    connection,
    *,
    source_path: str,
    source_sha256: str,
    imported_count: int,
    first_checked_at: Optional[str],
    last_checked_at: Optional[str],
    imported_at: Optional[str] = None,
) -> None:
    connection.execute(
        """
        insert into hosted_service_health_imports (
            source_path,
            source_sha256,
            imported_count,
            first_checked_at,
            last_checked_at,
            imported_at
        ) values (?, ?, ?, ?, ?, ?)
        """,
        (
            source_path,
            source_sha256,
            max(imported_count, 0),
            first_checked_at,
            last_checked_at,
            imported_at or _now_iso(),
        ),
    )


def summarize_hosted_service_health(connection, *, window_days: int) -> dict[str, Any]:
    reference = datetime.now(timezone.utc) - timedelta(days=window_days)
    row = connection.execute(
        """
        select
            count(*) as total_checks,
            sum(case when status = 'ok' then 1 else 0 end) as successful_checks,
            sum(case when status = 'fail' then 1 else 0 end) as failed_checks,
            avg(latency_ms) as average_latency_ms
        from hosted_service_health_observations
        where checked_at >= ?
        """,
        (reference.isoformat(timespec="seconds"),),
    ).fetchone()
    latest = connection.execute(
        """
        select status, detail, latency_ms, checked_at
        from hosted_service_health_observations
        where checked_at >= ?
        order by checked_at desc, id desc
        limit 1
        """,
        (reference.isoformat(timespec="seconds"),),
    ).fetchone()
    oldest = connection.execute(
        """
        select status, detail, latency_ms, checked_at
        from hosted_service_health_observations
        where checked_at >= ?
        order by checked_at asc, id asc
        limit 1
        """,
        (reference.isoformat(timespec="seconds"),),
    ).fetchone()
    total_checks = 0 if row is None or row[0] is None else int(row[0])
    successful_checks = 0 if row is None or row[1] is None else int(row[1])
    failed_checks = 0 if row is None or row[2] is None else int(row[2])
    observed_availability = 1.0 if total_checks == 0 else successful_checks / total_checks
    oldest_payload = None
    latest_payload = None
    coverage_span_days = 0.0
    if latest is not None:
        latest_payload = {
            "status": str(latest[0]),
            "detail": str(latest[1]),
            "latency_ms": int(latest[2]),
            "checked_at": str(latest[3]),
        }
    if oldest is not None:
        oldest_payload = {
            "status": str(oldest[0]),
            "detail": str(oldest[1]),
            "latency_ms": int(oldest[2]),
            "checked_at": str(oldest[3]),
        }
    if oldest_payload is not None and latest_payload is not None:
        oldest_dt = datetime.fromisoformat(oldest_payload["checked_at"])
        latest_dt = datetime.fromisoformat(latest_payload["checked_at"])
        coverage_span_days = max((latest_dt - oldest_dt).total_seconds(), 0.0) / 86400.0
    latest_import = connection.execute(
        """
        select source_path, source_sha256, imported_count, first_checked_at, last_checked_at, imported_at
        from hosted_service_health_imports
        where coalesce(last_checked_at, imported_at) >= ?
        order by imported_at desc, id desc
        limit 1
        """,
        (reference.isoformat(timespec="seconds"),),
    ).fetchone()
    if latest_import is None:
        latest_import = connection.execute(
            """
            select source_path, source_sha256, imported_count, first_checked_at, last_checked_at, imported_at
            from hosted_service_health_imports
            order by imported_at desc, id desc
            limit 1
            """
        ).fetchone()
    latest_import_payload = None
    if latest_import is not None:
        latest_import_payload = {
            "source_path": str(latest_import[0]),
            "source_sha256": str(latest_import[1]),
            "imported_count": int(latest_import[2]),
            "first_checked_at": None if latest_import[3] in (None, "") else str(latest_import[3]),
            "last_checked_at": None if latest_import[4] in (None, "") else str(latest_import[4]),
            "imported_at": str(latest_import[5]),
        }
    return {
        "window_days": window_days,
        "target_availability": 0.995,
        "observed_availability": observed_availability,
        "total_checks": total_checks,
        "successful_checks": successful_checks,
        "failed_checks": failed_checks,
        "average_latency_ms": None if row is None or row[3] is None else float(row[3]),
        "oldest_observation": oldest_payload,
        "latest_observation": latest_payload,
        "coverage_span_days": coverage_span_days,
        "latest_import": latest_import_payload,
    }


def create_account_with_session(connection, *, email: str, password: str) -> tuple[AccountRecord, AccountSessionRecord]:
    account = create_account(connection, email=email, password=password)
    session = create_account_session(connection, account_id=account.id)
    connection.commit()
    return account, session


def create_account(connection, *, email: str, password: str) -> AccountRecord:
    normalized_email = email.strip().lower()
    if not normalized_email:
        raise HostedApiError("Email must not be empty.")
    if "@" not in normalized_email or normalized_email.startswith("@") or normalized_email.endswith("@"):
        raise HostedApiError("Email must be valid.")
    if connection.execute("select 1 from accounts where email = ?", (normalized_email,)).fetchone() is not None:
        raise HostedApiError(f"Account already exists for {normalized_email}")
    salt = secrets.token_bytes(16)
    password_hash = _hash_password(password, salt=salt)
    now = _now_iso()
    trial_ends_at = (datetime.now(timezone.utc) + timedelta(days=DEFAULT_TRIAL_DAYS)).isoformat(timespec="seconds")
    account_id = str(uuid4())
    connection.execute(
        """
        insert into accounts (
            id, email, password_hash, email_verified_at, created_at, updated_at, tier, trial_ends_at
        ) values (?, ?, ?, null, ?, ?, 'trial', ?)
        """,
        (account_id, normalized_email, password_hash, now, now, trial_ends_at),
    )
    row = connection.execute(
        """
        select id, email, tier, stripe_customer_id, trial_ends_at, email_verified_at, created_at, updated_at
        from accounts
        where id = ?
        """,
        (account_id,),
    ).fetchone()
    return _account_from_row(row)


def authenticate_account(connection, *, email: str, password: str) -> tuple[AccountRecord, AccountSessionRecord]:
    normalized_email = email.strip().lower()
    row = connection.execute(
        """
        select id, email, password_hash, tier, stripe_customer_id, trial_ends_at, email_verified_at, created_at, updated_at
        from accounts
        where email = ?
        """,
        (normalized_email,),
    ).fetchone()
    if row is None:
        raise HostedApiError("Invalid email or password.")
    if not _verify_password(password, encoded=str(row[2])):
        raise HostedApiError("Invalid email or password.")
    account = AccountRecord(
        id=str(row[0]),
        email=str(row[1]),
        tier=str(row[3]),
        stripe_customer_id=row[4],
        trial_ends_at=row[5],
        email_verified_at=row[6],
        created_at=str(row[7]),
        updated_at=str(row[8]),
    )
    session = create_account_session(connection, account_id=account.id)
    connection.commit()
    return account, session


def create_account_session(connection, *, account_id: str, expires_at: Optional[str] = None) -> AccountSessionRecord:
    token = secrets.token_urlsafe(32)
    now = _now_iso()
    connection.execute(
        """
        insert into account_sessions (
            token, account_id, created_at, last_used_at, expires_at, revoked_at
        ) values (?, ?, ?, ?, ?, null)
        """,
        (token, account_id, now, now, expires_at),
    )
    row = connection.execute(
        """
        select token, account_id, created_at, last_used_at, expires_at, revoked_at
        from account_sessions
        where token = ?
        """,
        (token,),
    ).fetchone()
    return _session_from_row(row)


def get_account_by_session_token(connection, token: str) -> Optional[AccountRecord]:
    row = connection.execute(
        """
        select a.id, a.email, a.tier, a.stripe_customer_id, a.trial_ends_at, a.email_verified_at, a.created_at, a.updated_at,
               s.expires_at, s.revoked_at
        from account_sessions s
        join accounts a on a.id = s.account_id
        where s.token = ?
        """,
        (token,),
    ).fetchone()
    if row is None:
        return None
    expires_at = row[8]
    revoked_at = row[9]
    if revoked_at is not None:
        return None
    if expires_at is not None and datetime.fromisoformat(str(expires_at)) < datetime.now(timezone.utc).astimezone():
        return None
    connection.execute(
        "update account_sessions set last_used_at = ? where token = ?",
        (_now_iso(), token),
    )
    connection.commit()
    return AccountRecord(
        id=str(row[0]),
        email=str(row[1]),
        tier=str(row[2]),
        stripe_customer_id=row[3],
        trial_ends_at=row[4],
        email_verified_at=row[5],
        created_at=str(row[6]),
        updated_at=str(row[7]),
    )


def revoke_account_session(connection, *, token: str) -> None:
    connection.execute(
        "update account_sessions set revoked_at = ?, last_used_at = ? where token = ? and revoked_at is null",
        (_now_iso(), _now_iso(), token),
    )
    connection.commit()


def get_account(connection, account_id: str) -> Optional[AccountRecord]:
    row = connection.execute(
        """
        select id, email, tier, stripe_customer_id, trial_ends_at, email_verified_at, created_at, updated_at
        from accounts
        where id = ?
        """,
        (account_id,),
    ).fetchone()
    return None if row is None else _account_from_row(row)


def issue_account_email_verification_token(
    connection,
    *,
    account_id: str,
    ttl_hours: int = _EMAIL_VERIFICATION_TTL_HOURS,
) -> AccountEmailVerificationTokenRecord:
    account = get_account(connection, account_id)
    if account is None:
        raise HostedApiError(f"Unknown account {account_id}")
    if account.email_verified_at is not None:
        raise HostedApiError("Account email is already verified.")
    now = _now_iso()
    expires_at = (datetime.now(timezone.utc) + timedelta(hours=ttl_hours)).isoformat(timespec="seconds")
    token = secrets.token_urlsafe(32)
    connection.execute(
        """
        update account_email_verification_tokens
        set superseded_at = ?
        where account_id = ?
          and verified_at is null
          and superseded_at is null
        """,
        (now, account_id),
    )
    connection.execute(
        """
        insert into account_email_verification_tokens (
            token, account_id, email, created_at, expires_at, verified_at, superseded_at
        ) values (?, ?, ?, ?, ?, null, null)
        """,
        (token, account_id, account.email, now, expires_at),
    )
    connection.commit()
    row = connection.execute(
        """
        select token, account_id, email, created_at, expires_at, verified_at, superseded_at
        from account_email_verification_tokens
        where token = ?
        """,
        (token,),
    ).fetchone()
    return _account_email_verification_token_from_row(row)


def verify_account_email_token(connection, *, token: str) -> AccountRecord:
    row = connection.execute(
        """
        select token, account_id, email, created_at, expires_at, verified_at, superseded_at
        from account_email_verification_tokens
        where token = ?
        """,
        (token.strip(),),
    ).fetchone()
    if row is None:
        raise HostedApiError("Email verification token is invalid.")
    record = _account_email_verification_token_from_row(row)
    if record.verified_at is not None:
        account = get_account(connection, record.account_id)
        if account is None:
            raise HostedApiError(f"Unknown account {record.account_id}")
        return account
    if record.superseded_at is not None:
        raise HostedApiError("Email verification token has been replaced. Request a new verification email.")
    if datetime.fromisoformat(record.expires_at) < datetime.now(timezone.utc).astimezone():
        raise HostedApiError("Email verification token has expired. Request a new verification email.")
    verified_at = _now_iso()
    connection.execute(
        "update account_email_verification_tokens set verified_at = ? where token = ?",
        (verified_at, record.token),
    )
    connection.execute(
        """
        update account_email_verification_tokens
        set superseded_at = ?
        where account_id = ?
          and token != ?
          and superseded_at is null
        """,
        (verified_at, record.account_id, record.token),
    )
    connection.execute(
        """
        update accounts
        set email_verified_at = coalesce(email_verified_at, ?),
            updated_at = ?
        where id = ?
        """,
        (verified_at, _now_iso(), record.account_id),
    )
    connection.commit()
    account = get_account(connection, record.account_id)
    if account is None:
        raise HostedApiError(f"Unknown account {record.account_id}")
    return account


def queue_account_verification_email(
    connection,
    *,
    account: AccountRecord,
    verification: AccountEmailVerificationTokenRecord,
    email_provider: HostedEmailDeliveryProvider,
    email_sender: Optional[Callable[[HostedOutboundEmailRecord, HostedEmailDeliveryProvider], Any]] = None,
) -> HostedOutboundEmailRecord:
    subject = "Verify your Post Relay email"
    text_body = _render_account_verification_email_text(verification)
    html_body = _render_account_verification_email_html(verification)
    metadata = {
        "category": "verify_email",
        "verification_expires_at": verification.expires_at,
        "confirm_api_path": "/api/accounts/verify-email/confirm",
    }
    message = create_hosted_outbound_email(
        connection,
        account_id=account.id,
        template_key="verify_email",
        provider=email_provider.provider,
        recipient_email=account.email,
        from_address=email_provider.from_address,
        reply_to=email_provider.reply_to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        metadata=metadata,
    )
    return deliver_hosted_outbound_email(
        connection,
        email_id=message.id,
        email_provider=email_provider,
        email_sender=email_sender,
    )


def create_hosted_outbound_email(
    connection,
    *,
    account_id: str,
    template_key: str,
    provider: str,
    recipient_email: str,
    from_address: Optional[str],
    reply_to: Optional[str],
    subject: str,
    text_body: str,
    html_body: Optional[str],
    metadata: Mapping[str, Any],
) -> HostedOutboundEmailRecord:
    email_id = str(uuid4())
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    connection.execute(
        """
        insert into hosted_outbound_emails (
            id, account_id, template_key, provider, recipient_email, from_address, reply_to,
            subject, text_body, html_body, metadata_json, status, provider_message_id,
            status_detail, created_at, queued_at, attempted_at, delivered_at, failed_at
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', null, null, ?, ?, null, null, null)
        """,
        (
            email_id,
            account_id,
            template_key,
            provider,
            recipient_email,
            _blank_to_none(from_address),
            _blank_to_none(reply_to),
            subject,
            text_body,
            html_body,
            json.dumps(dict(metadata), sort_keys=True),
            now,
            now,
        ),
    )
    connection.commit()
    return get_hosted_outbound_email(connection, email_id=email_id)


def get_hosted_outbound_email(connection, *, email_id: str) -> HostedOutboundEmailRecord:
    row = connection.execute(
        """
        select id, account_id, template_key, provider, recipient_email, from_address, reply_to,
               subject, text_body, html_body, metadata_json, status, provider_message_id,
               status_detail, created_at, queued_at, attempted_at, delivered_at, failed_at
        from hosted_outbound_emails
        where id = ?
        """,
        (email_id,),
    ).fetchone()
    if row is None:
        raise HostedApiError(f"Unknown hosted outbound email {email_id}")
    return _hosted_outbound_email_from_row(row)


def list_hosted_outbound_emails(connection, *, account_id: str) -> list[HostedOutboundEmailRecord]:
    rows = connection.execute(
        """
        select id, account_id, template_key, provider, recipient_email, from_address, reply_to,
               subject, text_body, html_body, metadata_json, status, provider_message_id,
               status_detail, created_at, queued_at, attempted_at, delivered_at, failed_at
        from hosted_outbound_emails
        where account_id = ?
        order by created_at desc, id desc
        """,
        (account_id,),
    ).fetchall()
    return [_hosted_outbound_email_from_row(row) for row in rows]


def deliver_hosted_outbound_email(
    connection,
    *,
    email_id: str,
    email_provider: HostedEmailDeliveryProvider,
    email_sender: Optional[Callable[[HostedOutboundEmailRecord, HostedEmailDeliveryProvider], Any]] = None,
) -> HostedOutboundEmailRecord:
    message = get_hosted_outbound_email(connection, email_id=email_id)
    if email_provider.provider == "local_outbox":
        return message
    attempted_at = _now_iso()
    try:
        raw_result = (
            send_hosted_outbound_email(message, email_provider)
            if email_sender is None
            else email_sender(message, email_provider)
        )
        result = _normalize_hosted_outbound_email_send_result(raw_result)
    except Exception as error:
        connection.execute(
            """
            update hosted_outbound_emails
            set status = 'failed',
                status_detail = ?,
                attempted_at = ?,
                failed_at = ?
            where id = ?
            """,
            (redact_secrets(str(error), []), attempted_at, attempted_at, email_id),
        )
        connection.commit()
        return get_hosted_outbound_email(connection, email_id=email_id)
    connection.execute(
        """
        update hosted_outbound_emails
        set status = 'sent',
            provider_message_id = ?,
            status_detail = ?,
            attempted_at = ?,
            delivered_at = ?
        where id = ?
        """,
        (result.provider_message_id, result.status_detail, attempted_at, attempted_at, email_id),
    )
    connection.commit()
    return get_hosted_outbound_email(connection, email_id=email_id)


def send_hosted_outbound_email(
    message: HostedOutboundEmailRecord,
    provider: HostedEmailDeliveryProvider,
) -> HostedOutboundEmailSendResult:
    if provider.provider == "resend_api":
        return _send_hosted_outbound_email_via_resend(message, provider)
    if provider.provider == "postmark_api":
        return _send_hosted_outbound_email_via_postmark(message, provider)
    raise HostedApiError(f"Unsupported hosted outbound email provider: {provider.provider}")


def _send_hosted_outbound_email_via_resend(
    message: HostedOutboundEmailRecord,
    provider: HostedEmailDeliveryProvider,
) -> HostedOutboundEmailSendResult:
    if not provider.api_key:
        raise HostedApiError("Resend email delivery requires an API key.")
    if not provider.from_address:
        raise HostedApiError("Resend email delivery requires a configured from address.")
    payload: dict[str, Any] = {
        "from": provider.from_address,
        "to": [message.recipient_email],
        "subject": message.subject,
        "text": message.text_body,
        "html": message.html_body,
        "tags": [{"name": "category", "value": message.template_key}],
    }
    if provider.reply_to:
        payload["reply_to"] = provider.reply_to
    response = _post_json(
        "https://api.resend.com/emails",
        headers={
            "Authorization": f"Bearer {provider.api_key}",
            "Idempotency-Key": message.id,
        },
        payload=payload,
    )
    provider_message_id = _blank_to_none(response.get("id"))
    if provider_message_id is None:
        raise HostedApiError("Resend email delivery did not return an email id.")
    return HostedOutboundEmailSendResult(
        provider_message_id=provider_message_id,
        status_detail="Accepted by Resend.",
    )


def _send_hosted_outbound_email_via_postmark(
    message: HostedOutboundEmailRecord,
    provider: HostedEmailDeliveryProvider,
) -> HostedOutboundEmailSendResult:
    if not provider.api_key:
        raise HostedApiError("Postmark email delivery requires a server token.")
    if not provider.from_address:
        raise HostedApiError("Postmark email delivery requires a configured from address.")
    payload: dict[str, Any] = {
        "From": provider.from_address,
        "To": message.recipient_email,
        "Subject": message.subject,
        "TextBody": message.text_body,
        "HtmlBody": message.html_body or "",
        "Tag": message.template_key,
        "Metadata": message.metadata,
        "MessageStream": "outbound",
    }
    if provider.reply_to:
        payload["ReplyTo"] = provider.reply_to
    response = _post_json(
        "https://api.postmarkapp.com/email",
        headers={
            "Accept": "application/json",
            "X-Postmark-Server-Token": provider.api_key,
        },
        payload=payload,
    )
    provider_message_id = _blank_to_none(response.get("MessageID"))
    if provider_message_id is None:
        raise HostedApiError("Postmark email delivery did not return a MessageID.")
    return HostedOutboundEmailSendResult(
        provider_message_id=provider_message_id,
        status_detail=_blank_to_none(response.get("Message")) or "Accepted by Postmark.",
    )


def _normalize_hosted_outbound_email_send_result(result: Any) -> HostedOutboundEmailSendResult:
    if isinstance(result, HostedOutboundEmailSendResult):
        return result
    if isinstance(result, Mapping):
        return HostedOutboundEmailSendResult(
            provider_message_id=_blank_to_none(result.get("provider_message_id")),
            status_detail=_blank_to_none(result.get("status_detail")),
        )
    raise HostedApiError(f"Unsupported hosted email sender result: {type(result)!r}")


def _post_json(url: str, *, headers: Optional[Mapping[str, str]] = None, payload: Mapping[str, Any]) -> dict[str, Any]:
    request_headers = {
        "Content-Type": "application/json",
        **({} if headers is None else {key: value for key, value in headers.items() if value is not None}),
    }
    request = UrlRequest(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=request_headers,
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            body = response.read().decode("utf-8")
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise HostedApiError(f"Hosted email provider request failed with HTTP {error.code}: {detail}") from error
    except URLError as error:
        raise HostedApiError(f"Hosted email provider request failed: {error.reason}") from error
    try:
        decoded = json.loads(body)
    except json.JSONDecodeError as error:
        raise HostedApiError("Hosted email provider returned invalid JSON.") from error
    if not isinstance(decoded, dict):
        raise HostedApiError("Hosted email provider returned an unexpected response payload.")
    return decoded


def _render_account_verification_email_text(verification: AccountEmailVerificationTokenRecord) -> str:
    return (
        "Use this verification token to confirm your Post Relay account email.\n\n"
        f"Token: {verification.token}\n"
        f"Expires at: {verification.expires_at}\n\n"
        "Confirm with:\n"
        "POST /api/accounts/verify-email/confirm\n"
        f'{{"token": "{verification.token}"}}\n'
    )


def _render_account_verification_email_html(verification: AccountEmailVerificationTokenRecord) -> str:
    token = escape(verification.token)
    expires_at = escape(verification.expires_at)
    return (
        "<html><body>"
        "<p>Use this verification token to confirm your Post Relay account email.</p>"
        f"<p><strong>Token:</strong> <code>{token}</code></p>"
        f"<p><strong>Expires at:</strong> {expires_at}</p>"
        "<p>Confirm with <code>POST /api/accounts/verify-email/confirm</code>.</p>"
        "</body></html>"
    )


def create_account_meta_oauth_state(
    connection,
    *,
    account_id: str,
    redirect_uri: str,
    ttl_minutes: int = _META_OAUTH_STATE_TTL_MINUTES,
) -> AccountMetaOAuthStateRecord:
    account = get_account(connection, account_id)
    if account is None:
        raise HostedApiError(f"Unknown account {account_id}")
    normalized_redirect_uri = (redirect_uri or "").strip()
    if not normalized_redirect_uri:
        raise HostedApiError("Meta OAuth redirect_uri must not be empty.")
    now = _now_iso()
    expires_at = (datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)).isoformat(timespec="seconds")
    state = secrets.token_urlsafe(24)
    connection.execute(
        """
        insert into account_meta_oauth_states (
            state, account_id, redirect_uri, created_at, expires_at, consumed_at
        ) values (?, ?, ?, ?, ?, null)
        """,
        (state, account_id, normalized_redirect_uri, now, expires_at),
    )
    connection.commit()
    row = connection.execute(
        """
        select state, account_id, redirect_uri, created_at, expires_at, consumed_at
        from account_meta_oauth_states
        where state = ?
        """,
        (state,),
    ).fetchone()
    return _account_meta_oauth_state_from_row(row)


def get_account_meta_oauth_state(connection, *, state: str) -> Optional[AccountMetaOAuthStateRecord]:
    row = connection.execute(
        """
        select state, account_id, redirect_uri, created_at, expires_at, consumed_at
        from account_meta_oauth_states
        where state = ?
        """,
        (state.strip(),),
    ).fetchone()
    return None if row is None else _account_meta_oauth_state_from_row(row)


def validate_account_meta_oauth_state(
    connection,
    *,
    account_id: str,
    state: str,
    redirect_uri: str,
) -> AccountMetaOAuthStateRecord:
    record = get_account_meta_oauth_state(connection, state=state)
    if record is None or record.account_id != account_id:
        raise HostedApiError("Meta OAuth state is invalid for this account.")
    if record.redirect_uri != redirect_uri.strip():
        raise HostedApiError("Meta OAuth redirect_uri does not match the issued state.")
    if record.consumed_at is not None:
        raise HostedApiError("Meta OAuth state has already been used.")
    if datetime.fromisoformat(record.expires_at) < datetime.now(timezone.utc).astimezone():
        raise HostedApiError("Meta OAuth state has expired. Start the connection flow again.")
    return record


def consume_account_meta_oauth_state(connection, *, state: str) -> None:
    connection.execute(
        "update account_meta_oauth_states set consumed_at = ? where state = ? and consumed_at is null",
        (_now_iso(), state.strip()),
    )


def _required_meta_oauth_selection_value(value: Optional[str], field_name: str) -> str:
    resolved = (value or "").strip()
    if not resolved:
        raise HostedApiError(f"Hosted Meta OAuth {field_name} is required.")
    return resolved


def connect_meta_via_oauth_callback(
    connection,
    *,
    account_id: str,
    account_tier: str,
    oauth_code: str,
    oauth_state: str,
    redirect_uri: str,
    requested_page_id: Optional[str],
    requested_instagram_account_id: Optional[str],
    status: str,
    master_key: str,
    meta_key_provider: Optional[HostedMetaKeyProvider],
    encryption_algorithm: str,
    client_factory,
) -> dict[str, Any]:
    state_record = validate_account_meta_oauth_state(
        connection,
        account_id=account_id,
        state=oauth_state,
        redirect_uri=redirect_uri,
    )
    exchange_client = client_factory(access_token="")
    token_result = exchange_client.exchange_oauth_authorization_code(
        code=oauth_code,
        redirect_uri=redirect_uri,
    )
    discovery_client = client_factory(access_token=token_result.access_token)
    discovered = discovery_client.discover_accounts()
    selection = select_discovered_meta_account(
        discovered.pages,
        requested_page_id=requested_page_id,
        requested_instagram_account_id=requested_instagram_account_id,
    )
    record = upsert_meta_connection(
        connection,
        account_id=account_id,
        account_tier=account_tier,
        access_token=token_result.access_token,
        page_id=selection["page_id"],
        instagram_account_id=selection["instagram_account_id"],
        status=status,
        master_key=master_key,
        meta_key_provider=meta_key_provider,
        encryption_algorithm=encryption_algorithm,
    )
    consume_account_meta_oauth_state(connection, state=state_record.state)
    connection.commit()
    return {
        "connection": record,
        "oauth_state": state_record.state,
        "access_token_expires_at": None if token_result.expires_at is None else token_result.expires_at.isoformat(),
        "page_name": selection["page_name"],
        "instagram_username": selection["instagram_username"],
    }


def select_discovered_meta_account(
    pages: list[Any],
    *,
    requested_page_id: Optional[str],
    requested_instagram_account_id: Optional[str],
) -> dict[str, Optional[str]]:
    candidates = [
        {
            "page_id": str(getattr(item, "page_id", "") or ""),
            "page_name": None if getattr(item, "page_name", None) is None else str(getattr(item, "page_name")),
            "instagram_account_id": None
            if getattr(item, "instagram_account_id", None) is None
            else str(getattr(item, "instagram_account_id")),
            "instagram_username": None
            if getattr(item, "instagram_username", None) is None
            else str(getattr(item, "instagram_username")),
        }
        for item in pages
        if getattr(item, "instagram_account_id", None)
    ]
    if not candidates:
        raise HostedApiError("Meta OAuth discovery did not find a linked Instagram professional account.")
    normalized_page_id = _blank_to_none(requested_page_id)
    normalized_instagram_account_id = _blank_to_none(requested_instagram_account_id)
    if normalized_page_id or normalized_instagram_account_id:
        matches = [
            item
            for item in candidates
            if (normalized_page_id is None or item["page_id"] == normalized_page_id)
            and (
                normalized_instagram_account_id is None
                or item["instagram_account_id"] == normalized_instagram_account_id
            )
        ]
        if len(matches) != 1:
            raise HostedApiError("Meta OAuth selection did not match a discovered Page/Instagram account pair.")
        return matches[0]
    if len(candidates) != 1:
        raise HostedApiError(
            "Multiple Meta Pages were discovered. Re-submit the callback with page_id and instagram_account_id."
        )
    return candidates[0]


def get_billing_subscription(connection, *, account_id: str) -> Optional[BillingSubscriptionRecord]:
    row = connection.execute(
        """
        select account_id, stripe_customer_id, stripe_subscription_id, tier, status,
               current_period_end, cancel_at_period_end, payment_grace_ends_at,
               last_event_id, updated_at
        from billing_subscriptions
        where account_id = ?
        """,
        (account_id,),
    ).fetchone()
    return None if row is None else _billing_subscription_from_row(row)


def get_account_deletion(connection, *, account_id: str) -> Optional[AccountDeletionRecord]:
    row = connection.execute(
        """
        select account_id, requested_at, scheduled_purge_at, canceled_at, purged_at
        from account_deletions
        where account_id = ?
        """,
        (account_id,),
    ).fetchone()
    return None if row is None else _account_deletion_from_row(row)


def get_hosted_onboarding_profile(connection, *, account_id: str) -> Optional[HostedOnboardingProfileRecord]:
    row = connection.execute(
        """
        select account_id, title, goal_statement, target_audience, content_pillars_json,
               desired_cadence, success_metrics_json, strategy_notes, constraints_json,
               reviewed_by, updated_at
        from hosted_onboarding_profiles
        where account_id = ?
        """,
        (account_id,),
    ).fetchone()
    return None if row is None else _hosted_onboarding_profile_from_row(row)


def upsert_hosted_onboarding_profile(
    connection,
    *,
    account_id: str,
    title: str,
    goal_statement: str,
    target_audience: Optional[str],
    content_pillars: list[str],
    desired_cadence: Optional[str],
    success_metrics: list[str],
    strategy_notes: Optional[str],
    constraints: list[str],
    reviewed_by: Optional[str],
    change_note: Optional[str],
) -> HostedOnboardingProfileRecord:
    if get_account(connection, account_id) is None:
        raise HostedApiError(f"Unknown account {account_id}")
    connection.execute(
        """
        insert into hosted_onboarding_profiles (
            account_id, title, goal_statement, target_audience, content_pillars_json,
            desired_cadence, success_metrics_json, strategy_notes, constraints_json,
            reviewed_by, updated_at
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        on conflict(account_id) do update set
            title = excluded.title,
            goal_statement = excluded.goal_statement,
            target_audience = excluded.target_audience,
            content_pillars_json = excluded.content_pillars_json,
            desired_cadence = excluded.desired_cadence,
            success_metrics_json = excluded.success_metrics_json,
            strategy_notes = excluded.strategy_notes,
            constraints_json = excluded.constraints_json,
            reviewed_by = excluded.reviewed_by,
            updated_at = excluded.updated_at
        """,
        (
            account_id,
            title.strip(),
            goal_statement.strip(),
            _blank_to_none(target_audience),
            json.dumps(_clean_string_list(content_pillars)),
            _blank_to_none(desired_cadence),
            json.dumps(_clean_string_list(success_metrics)),
            _blank_to_none(strategy_notes),
            json.dumps(_clean_string_list(constraints)),
            _blank_to_none(reviewed_by),
            _now_iso(),
        ),
    )
    profile = get_hosted_onboarding_profile(connection, account_id=account_id)
    if profile is None:
        raise HostedApiError(f"Failed to save hosted onboarding profile for {account_id}")
    _record_hosted_onboarding_profile_version(
        connection,
        profile=profile,
        changed_by=_blank_to_none(reviewed_by),
        change_note=_blank_to_none(change_note),
    )
    connection.commit()
    return profile


def _record_hosted_onboarding_profile_version(
    connection,
    *,
    profile: HostedOnboardingProfileRecord,
    changed_by: Optional[str],
    change_note: Optional[str],
) -> None:
    row = connection.execute(
        "select coalesce(max(version_number), 0) + 1 from hosted_onboarding_profile_versions where account_id = ?",
        (profile.account_id,),
    ).fetchone()
    version_number = int(row[0])
    connection.execute(
        """
        insert into hosted_onboarding_profile_versions (
            account_id, version_number, snapshot_json, changed_by, change_note, created_at
        ) values (?, ?, ?, ?, ?, ?)
        """,
        (
            profile.account_id,
            version_number,
            json.dumps(_hosted_onboarding_profile_snapshot(profile), sort_keys=True),
            changed_by,
            change_note,
            _now_iso(),
        ),
    )


def upsert_billing_subscription(
    connection,
    *,
    account_id: str,
    stripe_customer_id: str,
    stripe_subscription_id: Optional[str],
    tier: str,
    status: str,
    current_period_end: Optional[str],
    cancel_at_period_end: bool,
    payment_grace_ends_at: Optional[str],
    last_event_id: Optional[str],
) -> BillingSubscriptionRecord:
    connection.execute(
        """
        insert into billing_subscriptions (
            account_id, stripe_customer_id, stripe_subscription_id, tier, status,
            current_period_end, cancel_at_period_end, payment_grace_ends_at,
            last_event_id, updated_at
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        on conflict(account_id) do update set
            stripe_customer_id = excluded.stripe_customer_id,
            stripe_subscription_id = excluded.stripe_subscription_id,
            tier = excluded.tier,
            status = excluded.status,
            current_period_end = excluded.current_period_end,
            cancel_at_period_end = excluded.cancel_at_period_end,
            payment_grace_ends_at = excluded.payment_grace_ends_at,
            last_event_id = excluded.last_event_id,
            updated_at = excluded.updated_at
        """,
        (
            account_id,
            stripe_customer_id,
            stripe_subscription_id,
            tier,
            status,
            current_period_end,
            1 if cancel_at_period_end else 0,
            payment_grace_ends_at,
            last_event_id,
            _now_iso(),
        ),
    )
    row = connection.execute(
        """
        select account_id, stripe_customer_id, stripe_subscription_id, tier, status,
               current_period_end, cancel_at_period_end, payment_grace_ends_at,
               last_event_id, updated_at
        from billing_subscriptions
        where account_id = ?
        """,
        (account_id,),
    ).fetchone()
    return _billing_subscription_from_row(row)


def update_account_subscription_state(
    connection,
    *,
    account_id: str,
    tier: str,
    stripe_customer_id: Optional[str],
    trial_ends_at: Optional[str] = None,
) -> AccountRecord:
    connection.execute(
        """
        update accounts
        set tier = ?,
            stripe_customer_id = coalesce(?, stripe_customer_id),
            trial_ends_at = ?,
            updated_at = ?
        where id = ?
        """,
        (tier, stripe_customer_id, trial_ends_at, _now_iso(), account_id),
    )
    account = get_account(connection, account_id)
    if account is None:
        raise HostedApiError(f"Unknown account {account_id}")
    return account


def record_billing_webhook_event(
    connection,
    *,
    event_id: str,
    event_type: str,
    account_id: Optional[str],
    payload: Mapping[str, Any],
) -> bool:
    existing = connection.execute(
        "select 1 from billing_webhook_events where stripe_event_id = ?",
        (event_id,),
    ).fetchone()
    if existing is not None:
        return False
    connection.execute(
        """
        insert into billing_webhook_events (
            stripe_event_id, event_type, account_id, payload_json, processed_at
        ) values (?, ?, ?, ?, ?)
        """,
        (event_id, event_type, account_id, json.dumps(payload, sort_keys=True), _now_iso()),
    )
    return True


def process_stripe_webhook_event(
    connection,
    payload: Mapping[str, Any],
    *,
    received_at: Optional[datetime] = None,
) -> dict[str, Any]:
    event_id = str(payload.get("id") or "").strip()
    event_type = str(payload.get("type") or "").strip()
    data = payload.get("data")
    if not event_id or not event_type or not isinstance(data, Mapping):
        raise HostedApiError("Stripe webhook payload is missing id, type, or data.object.")
    obj = data.get("object")
    if not isinstance(obj, Mapping):
        raise HostedApiError("Stripe webhook data.object must be present.")
    event_time = received_at or datetime.now(timezone.utc)
    account_id = resolve_billing_event_account_id(connection, obj)
    if not record_billing_webhook_event(
        connection,
        event_id=event_id,
        event_type=event_type,
        account_id=account_id,
        payload=payload,
    ):
        connection.commit()
        return {"received": True, "duplicate": True, "event_id": event_id}
    if account_id is None:
        raise HostedApiError("Stripe webhook could not be matched to an account.")
    if event_type == "checkout.session.completed":
        outcome = _handle_checkout_session_completed(connection, account_id=account_id, obj=obj, event_id=event_id)
    elif event_type == "customer.subscription.updated":
        outcome = _handle_subscription_updated(connection, account_id=account_id, obj=obj, event_id=event_id)
    elif event_type == "customer.subscription.deleted":
        outcome = _handle_subscription_deleted(connection, account_id=account_id, obj=obj, event_id=event_id)
    elif event_type == "invoice.payment_failed":
        outcome = _handle_invoice_payment_failed(
            connection,
            account_id=account_id,
            obj=obj,
            event_id=event_id,
            received_at=event_time,
        )
    else:
        raise HostedApiError(f"Unsupported Stripe webhook event type: {event_type}")
    connection.commit()
    return {"received": True, "duplicate": False, "event_id": event_id, **outcome}


def resolve_billing_event_account_id(connection, obj: Mapping[str, Any]) -> Optional[str]:
    metadata = obj.get("metadata")
    if isinstance(metadata, Mapping):
        account_id = str(metadata.get("account_id") or "").strip()
        if account_id:
            return account_id
    customer_id = str(obj.get("customer") or "").strip()
    if customer_id:
        row = connection.execute(
            """
            select account_id
            from billing_subscriptions
            where stripe_customer_id = ?
            union
            select id
            from accounts
            where stripe_customer_id = ?
            limit 1
            """,
            (customer_id, customer_id),
        ).fetchone()
        if row is not None:
            return str(row[0])
    subscription_id = str(obj.get("subscription") or obj.get("id") or "").strip()
    if subscription_id:
        row = connection.execute(
            """
            select account_id
            from billing_subscriptions
            where stripe_subscription_id = ?
            limit 1
            """,
            (subscription_id,),
        ).fetchone()
        if row is not None:
            return str(row[0])
    return None


def reconcile_account_billing_state(
    connection,
    *,
    account_id: str,
    now: Optional[datetime] = None,
) -> Optional[BillingSubscriptionRecord]:
    record = get_billing_subscription(connection, account_id=account_id)
    if record is None or record.payment_grace_ends_at is None:
        return record
    reference = now or datetime.now(timezone.utc)
    grace_ends = datetime.fromisoformat(record.payment_grace_ends_at)
    if grace_ends.tzinfo is None:
        grace_ends = grace_ends.replace(tzinfo=timezone.utc)
    if record.status == "past_due" and grace_ends <= reference:
        upsert_billing_subscription(
            connection,
            account_id=record.account_id,
            stripe_customer_id=record.stripe_customer_id,
            stripe_subscription_id=record.stripe_subscription_id,
            tier="trial",
            status="grace_expired",
            current_period_end=record.current_period_end,
            cancel_at_period_end=record.cancel_at_period_end,
            payment_grace_ends_at=None,
            last_event_id=record.last_event_id,
        )
        update_account_subscription_state(
            connection,
            account_id=record.account_id,
            tier="trial",
            stripe_customer_id=record.stripe_customer_id,
            trial_ends_at=None,
        )
        connection.commit()
        return get_billing_subscription(connection, account_id=account_id)
    return record


def build_account_export(
    connection,
    *,
    account_id: str,
    key_provider: Optional[HostedMetaKeyProvider] = None,
) -> dict[str, Any]:
    account = get_account(connection, account_id)
    if account is None:
        raise HostedApiError(f"Unknown account {account_id}")
    billing = get_billing_subscription(connection, account_id=account_id)
    deletion = get_account_deletion(connection, account_id=account_id)
    onboarding = get_hosted_onboarding_profile(connection, account_id=account_id)
    meta_connections = list_meta_connections(connection, account_id=account_id)
    verification_tokens = connection.execute(
        """
        select token, account_id, email, created_at, expires_at, verified_at, superseded_at
        from account_email_verification_tokens
        where account_id = ?
        order by created_at asc, token asc
        """,
        (account_id,),
    ).fetchall()
    oauth_states = connection.execute(
        """
        select state, account_id, redirect_uri, created_at, expires_at, consumed_at
        from account_meta_oauth_states
        where account_id = ?
        order by created_at asc, state asc
        """,
        (account_id,),
    ).fetchall()
    outbound_emails = list_hosted_outbound_emails(connection, account_id=account_id)
    meta_key_rotations = list_hosted_meta_key_rotations(connection, account_id=account_id, limit=500)
    active_meta_key_version = get_active_hosted_meta_key_version(connection)
    assets = list_hosted_media_assets(connection, account_id=account_id)
    drafts = connection.execute(
        """
        select id, account_id, post_type, caption, status, scheduled_for, created_at, updated_at
        from hosted_drafts
        where account_id = ?
        order by created_at asc, id asc
        """,
        (account_id,),
    ).fetchall()
    publish_attempts = connection.execute(
        """
        select id, draft_id, account_id, meta_connection_id, instagram_account_id,
               post_type, caption, media_urls_json, status, status_message,
               published_media_id, published_url, claim_worker_id, claimed_at, claim_expires_at, created_at, updated_at
        from hosted_publish_attempts
        where account_id = ?
        order by created_at asc, id asc
        """,
        (account_id,),
    ).fetchall()
    worker_runs = list_hosted_worker_runs(connection, account_id=account_id, limit=500)
    return {
        "exported_at": _now_iso(),
        "account": {
            "account_id": account.id,
            "email": account.email,
            "email_verified_at": account.email_verified_at,
            "tier": account.tier,
            "trial_ends_at": account.trial_ends_at,
            "stripe_customer_id": account.stripe_customer_id,
        },
        "email_verification_tokens": [
            {
                "created_at": str(row[3]),
                "expires_at": str(row[4]),
                "verified_at": row[5],
                "superseded_at": row[6],
            }
            for row in verification_tokens
        ],
        "meta_oauth_states": [
            {
                "redirect_uri": str(row[2]),
                "created_at": str(row[3]),
                "expires_at": str(row[4]),
                "consumed_at": row[5],
            }
            for row in oauth_states
        ],
        "outbound_emails": [
            _serialize_hosted_outbound_email(item)
            for item in reversed(outbound_emails)
        ],
        "onboarding_goal": None if onboarding is None else _serialize_hosted_onboarding_profile(onboarding),
        "billing_subscription": None if billing is None else _serialize_billing_subscription(billing),
        "deletion": None if deletion is None else _serialize_account_deletion(deletion),
        "meta_connections": [
            {
                "connection_id": item.id,
                "page_id": item.page_id,
                "instagram_account_id": item.instagram_account_id,
                "status": item.status,
                "connected_at": item.connected_at,
                "updated_at": item.updated_at,
                "has_encrypted_token": True,
                "encryption_dek_version": item.encryption_dek_version,
                "encryption_algorithm": item.encryption_algorithm,
                "encryption_provider_mode": item.encryption_provider_mode,
                "encryption_key_reference": item.encryption_key_reference,
            }
            for item in meta_connections
        ],
        "meta_token_security": {
            "provider_mode": "legacy_master_key" if key_provider is None else key_provider.provider_mode,
            "provider_reference": None if key_provider is None else key_provider.provider_reference,
            "kms_backed": bool(
                key_provider is not None and key_provider.provider_mode in {"kms_backed_keyring", "external_kms_envelope"}
            ),
            "available_provider_versions": [] if key_provider is None else key_provider.available_versions,
            "available_provider_references": {}
            if key_provider is None
            else {
                str(version): key_provider.key_references.get(version)
                for version in key_provider.available_versions
            },
            "active_dek_version": active_meta_key_version.dek_version,
            "rotation_compliance": evaluate_hosted_meta_key_rotation_compliance(active_meta_key_version),
            "rotations": [
                _serialize_hosted_meta_key_rotation(item)
                for item in meta_key_rotations
            ],
        },
        "hosted_media_assets": [
            {
                "asset_id": item.id,
                "filename": item.original_filename,
                "storage_provider": item.storage_provider,
                "storage_object_key": item.stored_path,
                "media_type": item.media_type,
                "content_type": item.content_type,
                "byte_size": item.byte_size,
                "sha256": item.sha256,
                "width": item.width,
                "height": item.height,
                "status": item.status,
                "created_at": item.created_at,
            }
            for item in assets
        ],
        "hosted_drafts": [
            {
                "draft_id": str(row[0]),
                "post_type": str(row[2]),
                "caption": row[3],
                "status": str(row[4]),
                "scheduled_for": row[5],
                "created_at": str(row[6]),
                "updated_at": str(row[7]),
                "media_asset_ids": [asset.id for asset in list_hosted_draft_assets(connection, account_id=account_id, draft_id=str(row[0]))],
                "active_approvals": [
                    _serialize_hosted_draft_approval(approval)
                    for approval in list_active_hosted_draft_approvals(connection, draft_id=str(row[0]))
                ],
            }
            for row in drafts
        ],
        "hosted_publish_attempts": [
            _serialize_hosted_publish_attempt(_hosted_publish_attempt_from_row(row))
            for row in publish_attempts
        ],
        "hosted_publish_worker_runs": [
            _serialize_hosted_worker_run(item)
            for item in worker_runs
        ],
    }


def schedule_account_deletion(
    connection,
    *,
    account_id: str,
    requested_at: Optional[datetime] = None,
) -> AccountDeletionRecord:
    if get_account(connection, account_id) is None:
        raise HostedApiError(f"Unknown account {account_id}")
    now = requested_at or datetime.now(timezone.utc)
    scheduled = now + timedelta(days=_ACCOUNT_DELETION_GRACE_DAYS)
    connection.execute(
        """
        insert into account_deletions (
            account_id, requested_at, scheduled_purge_at, canceled_at, purged_at
        ) values (?, ?, ?, null, null)
        on conflict(account_id) do update set
            requested_at = excluded.requested_at,
            scheduled_purge_at = excluded.scheduled_purge_at,
            canceled_at = null
        """,
        (
            account_id,
            now.isoformat(timespec="seconds"),
            scheduled.isoformat(timespec="seconds"),
        ),
    )
    connection.commit()
    deletion = get_account_deletion(connection, account_id=account_id)
    if deletion is None:
        raise HostedApiError(f"Could not schedule account deletion for {account_id}")
    return deletion


def purge_due_deleted_accounts(
    connection,
    *,
    storage_root: Path,
    media_object_store_client: Optional[Any] = None,
    now: Optional[datetime] = None,
) -> list[str]:
    media_storage_provider = HostedMediaStorageProvider(
        provider="managed_object_storage" if media_object_store_client is not None else "local_filesystem",
        storage_root=storage_root,
        object_store_client=media_object_store_client,
        key_prefix=None,
    )
    reference = now or datetime.now(timezone.utc)
    rows = connection.execute(
        """
        select account_id, requested_at, scheduled_purge_at, canceled_at, purged_at
        from account_deletions
        where canceled_at is null
          and purged_at is null
          and scheduled_purge_at <= ?
        order by scheduled_purge_at asc, account_id asc
        """,
        (reference.isoformat(timespec="seconds"),),
    ).fetchall()
    purged: list[str] = []
    for row in rows:
        deletion = _account_deletion_from_row(row)
        assets = list_hosted_media_assets(connection, account_id=deletion.account_id)
        draft_ids = [
            str(item[0])
            for item in connection.execute(
                "select id from hosted_drafts where account_id = ?",
                (deletion.account_id,),
            ).fetchall()
        ]
        media_root = storage_root / deletion.account_id
        if media_root.exists():
            shutil.rmtree(media_root)
        for asset in assets:
            delete_hosted_media_asset_bytes(
                media_storage_provider,
                storage_root=storage_root,
                asset=asset,
            )
        if draft_ids:
            connection.executemany(
                "delete from hosted_draft_media where draft_id = ?",
                [(draft_id,) for draft_id in draft_ids],
            )
        connection.execute("delete from hosted_draft_approvals where account_id = ?", (deletion.account_id,))
        connection.execute("delete from hosted_meta_key_rotations where account_id = ?", (deletion.account_id,))
        connection.execute("delete from hosted_publish_worker_runs where account_id = ?", (deletion.account_id,))
        connection.execute("delete from hosted_publish_attempts where account_id = ?", (deletion.account_id,))
        connection.execute("delete from hosted_drafts where account_id = ?", (deletion.account_id,))
        connection.execute("delete from hosted_media_assets where account_id = ?", (deletion.account_id,))
        connection.execute("delete from hosted_outbound_emails where account_id = ?", (deletion.account_id,))
        connection.execute("delete from hosted_onboarding_profile_versions where account_id = ?", (deletion.account_id,))
        connection.execute("delete from hosted_onboarding_profiles where account_id = ?", (deletion.account_id,))
        connection.execute("delete from billing_webhook_events where account_id = ?", (deletion.account_id,))
        connection.execute("delete from meta_connections where account_id = ?", (deletion.account_id,))
        connection.execute("delete from account_meta_oauth_states where account_id = ?", (deletion.account_id,))
        connection.execute("delete from account_email_verification_tokens where account_id = ?", (deletion.account_id,))
        connection.execute("delete from account_sessions where account_id = ?", (deletion.account_id,))
        connection.execute("delete from billing_subscriptions where account_id = ?", (deletion.account_id,))
        connection.execute("delete from accounts where id = ?", (deletion.account_id,))
        connection.execute(
            "update account_deletions set purged_at = ? where account_id = ?",
            (_now_iso(), deletion.account_id),
        )
        purged.append(deletion.account_id)
    connection.commit()
    return purged


def resolve_meta_key_provider_mode(meta_key_provider: Optional[HostedMetaKeyProvider]) -> str:
    if meta_key_provider is None:
        return "legacy_master_key"
    return meta_key_provider.provider_mode


def resolve_meta_key_reference(
    *,
    dek_version: int,
    meta_key_provider: Optional[HostedMetaKeyProvider],
) -> Optional[str]:
    if meta_key_provider is None:
        return f"legacy-master-key:v{int(dek_version)}"
    explicit_reference = meta_key_provider.key_references.get(int(dek_version))
    if explicit_reference:
        return explicit_reference
    if meta_key_provider.provider_mode == "legacy_master_key":
        return f"legacy-master-key:v{int(dek_version)}"
    return None


def normalize_meta_token_encryption_algorithm(algorithm: str) -> str:
    resolved = str(algorithm or "").strip() or "pbkdf2_hmac_xor_v1"
    if resolved not in _META_TOKEN_ENCRYPTION_ALGORITHMS:
        raise HostedApiError(f"Unsupported hosted Meta token encryption algorithm: {resolved}")
    return resolved


def _load_secretbox_dependencies():
    try:
        secret_module = importlib.import_module("nacl.secret")
    except ImportError as error:
        raise HostedApiError(
            "PyNaCl is required for hosted Meta token encryption algorithm libsodium_secretbox_v1."
        ) from error
    secret_box = getattr(secret_module, "SecretBox", None)
    if secret_box is None:
        raise HostedApiError("PyNaCl SecretBox is unavailable.")
    return secret_box


def upsert_meta_connection(
    connection,
    *,
    account_id: str,
    account_tier: str,
    access_token: str,
    page_id: str,
    instagram_account_id: str,
    status: str,
    master_key: str,
    meta_key_provider: Optional[HostedMetaKeyProvider] = None,
    encryption_algorithm: str = "pbkdf2_hmac_xor_v1",
) -> MetaConnectionRecord:
    if not access_token.strip():
        raise HostedApiError("Access token must not be empty.")
    if connection.execute("select 1 from accounts where id = ?", (account_id,)).fetchone() is None:
        raise HostedApiError(f"Unknown account {account_id}")
    active_key_version = get_active_hosted_meta_key_version(connection)
    encrypted_token = encrypt_meta_access_token(
        access_token.strip(),
        account_id=account_id,
        master_key=master_key,
        dek_version=active_key_version.dek_version,
        meta_key_provider=meta_key_provider,
        encryption_algorithm=encryption_algorithm,
    )
    encryption_provider_mode = resolve_meta_key_provider_mode(meta_key_provider)
    encryption_key_reference = resolve_meta_key_reference(
        dek_version=active_key_version.dek_version,
        meta_key_provider=meta_key_provider,
    )
    existing = connection.execute(
        "select id from meta_connections where account_id = ? and instagram_account_id = ?",
        (account_id, instagram_account_id.strip()),
    ).fetchone()
    if existing is None:
        enforce_meta_connection_cap(connection, account_id=account_id, account_tier=account_tier)
    connection_id = str(existing[0]) if existing is not None else str(uuid4())
    now = _now_iso()
    connection.execute(
        """
        insert into meta_connections (
            id, account_id, encrypted_token, encryption_dek_version, encryption_algorithm, encryption_provider_mode, encryption_key_reference,
            page_id, instagram_account_id, connected_at, updated_at, status
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        on conflict(id) do update set
            encrypted_token = excluded.encrypted_token,
            encryption_dek_version = excluded.encryption_dek_version,
            encryption_algorithm = excluded.encryption_algorithm,
            encryption_provider_mode = excluded.encryption_provider_mode,
            encryption_key_reference = excluded.encryption_key_reference,
            page_id = excluded.page_id,
            instagram_account_id = excluded.instagram_account_id,
            updated_at = excluded.updated_at,
            status = excluded.status
        """,
        (
            connection_id,
            account_id,
            encrypted_token,
            active_key_version.dek_version,
            encryption_algorithm,
            encryption_provider_mode,
            encryption_key_reference,
            page_id.strip(),
            instagram_account_id.strip(),
            now,
            now,
            status.strip(),
        ),
    )
    row = connection.execute(
        """
        select id, account_id, encrypted_token, encryption_dek_version, encryption_algorithm, encryption_provider_mode, encryption_key_reference,
               page_id, instagram_account_id, connected_at, updated_at, status
        from meta_connections
        where id = ?
        """,
        (connection_id,),
    ).fetchone()
    connection.commit()
    return _meta_connection_from_row(row)


def rotate_account_meta_tokens(
    connection,
    *,
    account_id: str,
    master_key: str,
    meta_key_provider: Optional[HostedMetaKeyProvider],
    target_dek_version: int,
    note: Optional[str],
    encryption_algorithm: str = "pbkdf2_hmac_xor_v1",
) -> HostedMetaKeyRotationRecord:
    account = get_account(connection, account_id)
    if account is None:
        raise HostedApiError(f"Unknown account {account_id}")
    existing_versions = {item.dek_version: item for item in list_hosted_meta_key_versions(connection)}
    previous_active = get_active_hosted_meta_key_version(connection)
    target_version = int(target_dek_version)
    if target_version < previous_active.dek_version:
        raise HostedApiError(
            f"Target DEK version {target_version} must be greater than or equal to active version {previous_active.dek_version}."
        )
    if meta_key_provider is not None and meta_key_provider.available_versions:
        if target_version not in meta_key_provider.available_versions:
            if meta_key_provider.uses_explicit_keyring:
                raise HostedApiError(
                    f"Target DEK version {target_version} is unavailable in the configured hosted Meta keyring."
                )
            raise HostedApiError(
                f"Target DEK version {target_version} is unavailable in the configured hosted Meta key provider."
            )
    if target_version != previous_active.dek_version:
        connection.execute(
            "update hosted_meta_key_versions set status = 'retired', retired_at = ? where status = 'active'",
            (_now_iso(),),
        )
        if target_version in existing_versions:
            connection.execute(
                """
                update hosted_meta_key_versions
                set status = 'active',
                    activated_at = ?,
                    retired_at = null,
                    rotation_note = coalesce(?, rotation_note)
                where dek_version = ?
                """,
                (_now_iso(), _blank_to_none(note), target_version),
            )
        else:
            connection.execute(
                """
                insert into hosted_meta_key_versions (
                    dek_version, status, activated_at, retired_at, rotation_note
                ) values (?, 'active', ?, null, ?)
                """,
                (target_version, _now_iso(), _blank_to_none(note)),
            )
    rows = connection.execute(
        """
        select id, account_id, encrypted_token, encryption_dek_version, encryption_algorithm, encryption_provider_mode, encryption_key_reference,
               page_id, instagram_account_id, connected_at, updated_at, status
        from meta_connections
        where account_id = ?
        order by connected_at asc, id asc
        """,
        (account_id,),
    ).fetchall()
    rotated_count = 0
    for row in rows:
        record = _meta_connection_from_row(row)
        access_token = decrypt_meta_access_token(
            record.encrypted_token,
            account_id=account_id,
            master_key=master_key,
            meta_key_provider=meta_key_provider,
        )
        encrypted_token = encrypt_meta_access_token(
            access_token,
            account_id=account_id,
            master_key=master_key,
            dek_version=target_version,
            meta_key_provider=meta_key_provider,
            encryption_algorithm=encryption_algorithm,
        )
        connection.execute(
            """
            update meta_connections
            set encrypted_token = ?,
                encryption_dek_version = ?,
                encryption_algorithm = ?,
                encryption_provider_mode = ?,
                encryption_key_reference = ?,
                updated_at = ?
            where id = ?
            """,
            (
                encrypted_token,
                target_version,
                encryption_algorithm,
                resolve_meta_key_provider_mode(meta_key_provider),
                resolve_meta_key_reference(dek_version=target_version, meta_key_provider=meta_key_provider),
                _now_iso(),
                record.id,
            ),
        )
        rotated_count += 1
    requested_at = _now_iso()
    connection.execute(
        """
        insert into hosted_meta_key_rotations (
            account_id, previous_dek_version, target_dek_version, rotated_connection_count, requested_at, note
        ) values (?, ?, ?, ?, ?, ?)
        """,
        (account_id, previous_active.dek_version, target_version, rotated_count, requested_at, _blank_to_none(note)),
    )
    row = connection.execute(
        """
        select id, account_id, previous_dek_version, target_dek_version, rotated_connection_count, requested_at, note
        from hosted_meta_key_rotations
        where account_id = ?
          and previous_dek_version = ?
          and target_dek_version = ?
          and rotated_connection_count = ?
          and requested_at = ?
        order by id desc
        limit 1
        """,
        (account_id, previous_active.dek_version, target_version, rotated_count, requested_at),
    ).fetchone()
    connection.commit()
    if row is None:
        raise HostedApiError(f"Failed to record Meta token rotation for {account.id}")
    return _hosted_meta_key_rotation_from_row(row)


def list_meta_connections(connection, *, account_id: str) -> list[MetaConnectionRecord]:
    rows = connection.execute(
        """
        select id, account_id, encrypted_token, encryption_dek_version, encryption_algorithm, encryption_provider_mode, encryption_key_reference,
               page_id, instagram_account_id, connected_at, updated_at, status
        from meta_connections
        where account_id = ?
        order by connected_at asc, id asc
        """,
        (account_id,),
    ).fetchall()
    return [_meta_connection_from_row(row) for row in rows]


def list_hosted_meta_key_versions(connection) -> list[HostedMetaKeyVersionRecord]:
    rows = connection.execute(
        """
        select dek_version, status, activated_at, retired_at, rotation_note
        from hosted_meta_key_versions
        order by dek_version asc
        """
    ).fetchall()
    return [_hosted_meta_key_version_from_row(row) for row in rows]


def list_hosted_meta_key_rotations(connection, *, account_id: str, limit: int = 50) -> list[HostedMetaKeyRotationRecord]:
    rows = connection.execute(
        """
        select id, account_id, previous_dek_version, target_dek_version, rotated_connection_count, requested_at, note
        from hosted_meta_key_rotations
        where account_id = ?
        order by requested_at desc, id desc
        limit ?
        """,
        (account_id, limit),
    ).fetchall()
    return [_hosted_meta_key_rotation_from_row(row) for row in rows]


def get_active_hosted_meta_key_version(connection) -> HostedMetaKeyVersionRecord:
    row = connection.execute(
        """
        select dek_version, status, activated_at, retired_at, rotation_note
        from hosted_meta_key_versions
        where status = 'active'
        order by dek_version desc
        limit 1
        """
    ).fetchone()
    if row is None:
        connection.execute(
            """
            insert into hosted_meta_key_versions (
                dek_version, status, activated_at, retired_at, rotation_note
            ) values (?, 'active', ?, null, ?)
            on conflict(dek_version) do nothing
            """,
            (_DEK_VERSION, _now_iso(), "bootstrap"),
        )
        connection.commit()
        row = connection.execute(
            """
            select dek_version, status, activated_at, retired_at, rotation_note
            from hosted_meta_key_versions
            where dek_version = ?
            """,
            (_DEK_VERSION,),
        ).fetchone()
    return _hosted_meta_key_version_from_row(row)


def sync_hosted_meta_key_versions(connection, *, key_provider: HostedMetaKeyProvider) -> None:
    if not key_provider.available_versions:
        return
    now = _now_iso()
    for version in key_provider.available_versions:
        existing = connection.execute(
            "select dek_version from hosted_meta_key_versions where dek_version = ?",
            (version,),
        ).fetchone()
        if existing is None:
            status = "active" if version == key_provider.active_dek_version else "retired"
            connection.execute(
                """
                insert into hosted_meta_key_versions (
                    dek_version, status, activated_at, retired_at, rotation_note
                ) values (?, ?, ?, ?, ?)
                """,
                (
                    version,
                    status,
                    now,
                    None if status == "active" else now,
                    "configured keyring bootstrap",
                ),
            )
    connection.execute(
        "update hosted_meta_key_versions set status = 'retired', retired_at = coalesce(retired_at, ?) where dek_version <> ? and status = 'active'",
        (now, key_provider.active_dek_version),
    )
    connection.execute(
        """
        update hosted_meta_key_versions
        set status = 'active',
            activated_at = coalesce(activated_at, ?),
            retired_at = null,
            rotation_note = coalesce(rotation_note, ?)
        where dek_version = ?
        """,
        (now, "configured keyring active version", key_provider.active_dek_version),
    )
    connection.commit()


def build_hosted_meta_key_status(
    connection,
    *,
    account_id: str,
    key_provider: Optional[HostedMetaKeyProvider] = None,
) -> dict[str, Any]:
    active_version = get_active_hosted_meta_key_version(connection)
    compliance = evaluate_hosted_meta_key_rotation_compliance(active_version)
    return {
        "provider_mode": "legacy_master_key" if key_provider is None else key_provider.provider_mode,
        "provider_reference": None if key_provider is None else key_provider.provider_reference,
        "kms_backed": bool(
            key_provider is not None and key_provider.provider_mode in {"kms_backed_keyring", "external_kms_envelope"}
        ),
        "active_dek_version": active_version.dek_version,
        "rotation_compliance": compliance,
        "available_provider_versions": [] if key_provider is None else key_provider.available_versions,
        "available_provider_references": {}
        if key_provider is None
        else {
            str(version): key_provider.key_references.get(version)
            for version in key_provider.available_versions
        },
        "versions": [_serialize_hosted_meta_key_version(item) for item in list_hosted_meta_key_versions(connection)],
        "rotations": [
            _serialize_hosted_meta_key_rotation(item)
            for item in list_hosted_meta_key_rotations(connection, account_id=account_id)
        ],
    }


def evaluate_hosted_meta_key_rotation_compliance(active_version: HostedMetaKeyVersionRecord) -> dict[str, Any]:
    activated_at = datetime.fromisoformat(active_version.activated_at)
    if activated_at.tzinfo is None:
        activated_at = activated_at.replace(tzinfo=timezone.utc)
    age_days = max((datetime.now(timezone.utc) - activated_at).days, 0)
    due = age_days >= _QUARTERLY_DEK_ROTATION_DAYS
    return {
        "max_rotation_age_days": _QUARTERLY_DEK_ROTATION_DAYS,
        "active_version_age_days": age_days,
        "rotation_due": due,
        "compliant": not due,
    }


def count_meta_connections(connection, *, account_id: str) -> int:
    row = connection.execute(
        "select count(*) from meta_connections where account_id = ?",
        (account_id,),
    ).fetchone()
    return 0 if row is None else int(row[0])


def store_hosted_media_assets(
    connection,
    *,
    account: AccountRecord,
    storage_root: Path,
    media_storage_provider: HostedMediaStorageProvider,
    uploads: list[HostedUploadItemRequest],
) -> list[HostedMediaAssetRecord]:
    pending_payloads = [_decode_upload_item(item) for item in uploads]
    bytes_used = get_hosted_storage_bytes_used(connection, account_id=account.id)
    bytes_pending = 0
    seen_batch_keys: set[tuple[str, int, str]] = set()
    for payload in pending_payloads:
        dedupe_key = (
            payload["sha256"],
            len(payload["content"]),
            payload["filename"],
        )
        if dedupe_key in seen_batch_keys:
            continue
        seen_batch_keys.add(dedupe_key)
        existing = connection.execute(
            """
            select 1
            from hosted_media_assets
            where account_id = ? and sha256 = ? and byte_size = ? and original_filename = ? and deleted_at is null
            """,
            (
                account.id,
                payload["sha256"],
                len(payload["content"]),
                payload["filename"],
            ),
        ).fetchone()
        if existing is None:
            bytes_pending += len(payload["content"])
    storage_limit = _storage_limit_bytes_for_tier(account.tier)
    if bytes_used + bytes_pending > storage_limit:
        raise HostedApiError(
            f"Storage quota exceeded for tier {account.tier}: "
            f"{bytes_used + bytes_pending} > {storage_limit} bytes."
        )

    records: list[HostedMediaAssetRecord] = []
    for payload in pending_payloads:
        existing = connection.execute(
            """
            select id, account_id, original_filename, storage_provider, stored_path, media_type, content_type,
                   byte_size, sha256, width, height, duration_ms, status, created_at, deleted_at
            from hosted_media_assets
            where account_id = ? and sha256 = ? and byte_size = ? and original_filename = ? and deleted_at is null
            """,
            (
                account.id,
                payload["sha256"],
                len(payload["content"]),
                payload["filename"],
            ),
        ).fetchone()
        if existing is not None:
            records.append(_hosted_media_asset_from_row(existing))
            continue

        asset_id = str(uuid4())
        extension = _normalized_extension(
            filename=payload["filename"],
            content_type=payload["content_type"],
            media_type=payload["media_type"],
        )
        stored_path = build_hosted_media_object_key(
            account_id=account.id,
            asset_id=asset_id,
            extension=extension,
            key_prefix=media_storage_provider.key_prefix,
        )
        write_hosted_media_asset_bytes(
            media_storage_provider,
            storage_root=storage_root,
            stored_path=stored_path,
            content=payload["content"],
            content_type=payload["content_type"],
        )
        now = _now_iso()
        connection.execute(
            """
            insert into hosted_media_assets (
                id, account_id, original_filename, storage_provider, stored_path, media_type, content_type,
                byte_size, sha256, width, height, duration_ms, status, created_at, deleted_at
            ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, null)
            """,
            (
                asset_id,
                account.id,
                payload["filename"],
                media_storage_provider.provider,
                stored_path,
                payload["media_type"],
                payload["content_type"],
                len(payload["content"]),
                payload["sha256"],
                payload["width"],
                payload["height"],
                None,
                now,
            ),
        )
        row = connection.execute(
            """
            select id, account_id, original_filename, storage_provider, stored_path, media_type, content_type,
                   byte_size, sha256, width, height, duration_ms, status, created_at, deleted_at
            from hosted_media_assets
            where id = ?
            """,
            (asset_id,),
        ).fetchone()
        records.append(_hosted_media_asset_from_row(row))
    connection.commit()
    return records


def list_hosted_media_assets(connection, *, account_id: str) -> list[HostedMediaAssetRecord]:
    rows = connection.execute(
        """
        select id, account_id, original_filename, storage_provider, stored_path, media_type, content_type,
               byte_size, sha256, width, height, duration_ms, status, created_at, deleted_at
        from hosted_media_assets
        where account_id = ? and deleted_at is null
        order by created_at asc, id asc
        """,
        (account_id,),
    ).fetchall()
    return [_hosted_media_asset_from_row(row) for row in rows]


def get_hosted_media_asset(connection, *, account_id: str, asset_id: str) -> Optional[HostedMediaAssetRecord]:
    row = connection.execute(
        """
        select id, account_id, original_filename, storage_provider, stored_path, media_type, content_type,
               byte_size, sha256, width, height, duration_ms, status, created_at, deleted_at
        from hosted_media_assets
        where account_id = ? and id = ? and deleted_at is null
        """,
        (account_id, asset_id),
    ).fetchone()
    return None if row is None else _hosted_media_asset_from_row(row)


def get_hosted_media_asset_by_id(connection, *, asset_id: str) -> Optional[HostedMediaAssetRecord]:
    row = connection.execute(
        """
        select id, account_id, original_filename, storage_provider, stored_path, media_type, content_type,
               byte_size, sha256, width, height, duration_ms, status, created_at, deleted_at
        from hosted_media_assets
        where id = ? and deleted_at is null
        """,
        (asset_id,),
    ).fetchone()
    return None if row is None else _hosted_media_asset_from_row(row)


def count_hosted_drafts(connection, *, account_id: str) -> int:
    row = connection.execute(
        "select count(*) from hosted_drafts where account_id = ?",
        (account_id,),
    ).fetchone()
    return int(row[0]) if row is not None else 0


def list_hosted_drafts(
    connection,
    *,
    account_id: str,
    status: Optional[str] = None,
    post_type: Optional[str] = None,
    limit: int = 50,
) -> list[HostedDraftRecord]:
    clauses = ["account_id = ?"]
    params: list[Any] = [account_id]
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    if post_type is not None:
        clauses.append("post_type = ?")
        params.append(post_type)
    params.append(limit)
    rows = connection.execute(
        f"""
        select id, account_id, post_type, caption, status, scheduled_for, created_at, updated_at
        from hosted_drafts
        where {' and '.join(clauses)}
        order by
            case when scheduled_for is null then 1 else 0 end asc,
            scheduled_for asc,
            updated_at desc,
            id asc
        limit ?
        """,
        tuple(params),
    ).fetchall()
    return [_hosted_draft_from_row(row) for row in rows]


def get_hosted_storage_bytes_used(connection, *, account_id: str) -> int:
    row = connection.execute(
        "select coalesce(sum(byte_size), 0) from hosted_media_assets where account_id = ? and deleted_at is null",
        (account_id,),
    ).fetchone()
    return int(row[0]) if row is not None else 0


def create_hosted_draft(
    connection,
    *,
    account_id: str,
    media_asset_ids: list[str],
    post_type: Optional[str],
    caption: Optional[str],
) -> tuple[HostedDraftRecord, list[HostedMediaAssetRecord]]:
    if not media_asset_ids:
        raise HostedApiError("Hosted draft requires at least one uploaded asset.")
    normalized_asset_ids = [asset_id.strip() for asset_id in media_asset_ids if asset_id.strip()]
    if len(normalized_asset_ids) != len(media_asset_ids):
        raise HostedApiError("Hosted draft asset ids must not be empty.")
    if len(set(normalized_asset_ids)) != len(normalized_asset_ids):
        raise HostedApiError("Hosted draft asset ids must be unique.")
    assets = list_hosted_assets_by_ids(connection, account_id=account_id, asset_ids=normalized_asset_ids)
    if len(assets) != len(normalized_asset_ids):
        raise HostedApiError("Hosted draft references missing or cross-tenant media assets.")
    resolved_post_type = infer_hosted_post_type(assets, requested_post_type=post_type)
    draft_id = str(uuid4())
    now = _now_iso()
    connection.execute(
        """
        insert into hosted_drafts (
            id, account_id, post_type, caption, status, scheduled_for, created_at, updated_at
        ) values (?, ?, ?, ?, 'drafting', null, ?, ?)
        """,
        (draft_id, account_id, resolved_post_type, caption, now, now),
    )
    role_by_index = _draft_roles_for_assets(assets, post_type=resolved_post_type)
    for sort_order, asset in enumerate(assets, start=1):
        connection.execute(
            """
            insert into hosted_draft_media (draft_id, asset_id, sort_order, role)
            values (?, ?, ?, ?)
            """,
            (draft_id, asset.id, sort_order, role_by_index[sort_order - 1]),
        )
    row = connection.execute(
        """
        select id, account_id, post_type, caption, status, scheduled_for, created_at, updated_at
        from hosted_drafts
        where id = ?
        """,
        (draft_id,),
    ).fetchone()
    connection.commit()
    return _hosted_draft_from_row(row), assets


def get_hosted_draft(connection, *, account_id: str, draft_id: str) -> Optional[HostedDraftRecord]:
    row = connection.execute(
        """
        select id, account_id, post_type, caption, status, scheduled_for, created_at, updated_at
        from hosted_drafts
        where account_id = ? and id = ?
        """,
        (account_id, draft_id),
    ).fetchone()
    return None if row is None else _hosted_draft_from_row(row)


def update_hosted_draft_content(
    connection,
    *,
    account_id: str,
    draft_id: str,
    caption: Optional[str],
    post_type: Optional[str],
) -> HostedDraftRecord:
    draft = get_hosted_draft(connection, account_id=account_id, draft_id=draft_id)
    if draft is None:
        raise HostedApiError(f"Unknown hosted draft {draft_id}")
    updates: list[str] = []
    params: list[Any] = []
    material_change = False
    if caption is not None and caption != draft.caption:
        updates.append("caption = ?")
        params.append(caption)
        material_change = True
    if post_type is not None and post_type.strip() and post_type.strip() != draft.post_type:
        assets = list_hosted_draft_assets(connection, account_id=account_id, draft_id=draft_id)
        resolved_post_type = infer_hosted_post_type(assets, requested_post_type=post_type)
        updates.append("post_type = ?")
        params.append(resolved_post_type)
        material_change = True
    if not updates:
        return draft
    new_status = draft.status
    if material_change and list_active_hosted_draft_approvals(connection, draft_id=draft_id):
        invalidate_active_hosted_draft_approvals(connection, draft_id=draft_id, reason="material hosted draft edit")
        try:
            new_status = transition_draft_state(DraftState(draft.status), DraftState.NEEDS_EDITS).value
        except InvalidStateTransition:
            new_status = DraftState.NEEDS_EDITS.value
    updates.extend(["status = ?", "updated_at = ?"])
    params.extend([new_status, _now_iso(), account_id, draft_id])
    connection.execute(
        f"""
        update hosted_drafts
        set {", ".join(updates)}
        where account_id = ? and id = ?
        """,
        tuple(params),
    )
    connection.commit()
    refreshed = get_hosted_draft(connection, account_id=account_id, draft_id=draft_id)
    if refreshed is None:
        raise HostedApiError(f"Unknown hosted draft {draft_id}")
    return refreshed


def transition_hosted_draft_to_review(connection, *, account_id: str, draft_id: str) -> HostedDraftRecord:
    draft = _require_hosted_draft(connection, account_id=account_id, draft_id=draft_id)
    try:
        next_state = transition_draft_state(DraftState(draft.status), DraftState.AWAITING_REVIEW).value
    except InvalidStateTransition as error:
        raise HostedApiError(str(error)) from error
    updated = _update_hosted_draft_state(connection, account_id=account_id, draft_id=draft_id, status=next_state)
    connection.commit()
    return updated


def approve_hosted_draft_content(
    connection,
    *,
    account_id: str,
    draft_id: str,
    approved_by: Optional[str],
    notes: Optional[str],
) -> HostedDraftRecord:
    draft = _require_hosted_draft(connection, account_id=account_id, draft_id=draft_id)
    if draft.status != DraftState.AWAITING_REVIEW.value:
        raise HostedApiError(
            f"Hosted draft {draft_id} must be awaiting_review before content approval; current status is {draft.status}"
        )
    _create_hosted_draft_approval(
        connection,
        draft_id=draft_id,
        account_id=account_id,
        approval_type=ApprovalType.DRAFT.value,
        approved_by=approved_by,
        notes=notes,
    )
    updated = _update_hosted_draft_state(
        connection,
        account_id=account_id,
        draft_id=draft_id,
        status=DraftState.APPROVED_FOR_QUEUE.value,
    )
    connection.commit()
    return updated


def schedule_hosted_draft(
    connection,
    *,
    account_id: str,
    draft_id: str,
    scheduled_for: str,
) -> HostedDraftRecord:
    draft = _require_hosted_draft(connection, account_id=account_id, draft_id=draft_id)
    if draft.status != DraftState.APPROVED_FOR_QUEUE.value:
        raise HostedApiError(
            f"Hosted draft {draft_id} must be approved_for_queue before scheduling; current status is {draft.status}"
        )
    try:
        next_state = transition_draft_state(DraftState(draft.status), DraftState.SCHEDULED).value
    except InvalidStateTransition as error:
        raise HostedApiError(str(error)) from error
    connection.execute(
        """
        update hosted_drafts
        set scheduled_for = ?,
            status = ?,
            updated_at = ?
        where account_id = ? and id = ?
        """,
        (scheduled_for, next_state, _now_iso(), account_id, draft_id),
    )
    connection.commit()
    refreshed = get_hosted_draft(connection, account_id=account_id, draft_id=draft_id)
    if refreshed is None:
        raise HostedApiError(f"Unknown hosted draft {draft_id}")
    return refreshed


def approve_hosted_draft_publish(
    connection,
    *,
    account_id: str,
    draft_id: str,
    approved_by: Optional[str],
    notes: Optional[str],
) -> HostedDraftRecord:
    draft = _require_hosted_draft(connection, account_id=account_id, draft_id=draft_id)
    if draft.status != DraftState.SCHEDULED.value:
        raise HostedApiError(
            f"Hosted draft {draft_id} must be scheduled before final publish approval; current status is {draft.status}"
        )
    _create_hosted_draft_approval(
        connection,
        draft_id=draft_id,
        account_id=account_id,
        approval_type=ApprovalType.PUBLISH.value,
        approved_by=approved_by,
        notes=notes,
    )
    updated = _update_hosted_draft_state(
        connection,
        account_id=account_id,
        draft_id=draft_id,
        status=DraftState.READY_TO_PUBLISH.value,
    )
    connection.commit()
    return updated


def list_hosted_draft_assets(connection, *, account_id: str, draft_id: str) -> list[HostedMediaAssetRecord]:
    rows = connection.execute(
        """
        select a.id, a.account_id, a.original_filename, a.storage_provider, a.stored_path, a.media_type, a.content_type,
               a.byte_size, a.sha256, a.width, a.height, a.duration_ms, a.status, a.created_at, a.deleted_at
        from hosted_draft_media dm
        join hosted_media_assets a on a.id = dm.asset_id
        join hosted_drafts d on d.id = dm.draft_id
        where d.account_id = ? and d.id = ? and a.deleted_at is null
        order by dm.sort_order asc, a.id asc
        """,
        (account_id, draft_id),
    ).fetchall()
    return [_hosted_media_asset_from_row(row) for row in rows]


def list_active_hosted_draft_approvals(connection, *, draft_id: str) -> list[HostedDraftApprovalRecord]:
    rows = connection.execute(
        """
        select id, draft_id, account_id, approval_type, approved_by, approved_at, notes, invalidated_at, invalidation_reason
        from hosted_draft_approvals
        where draft_id = ?
          and invalidated_at is null
        order by approved_at asc, id asc
        """,
        (draft_id,),
    ).fetchall()
    return [_hosted_draft_approval_from_row(row) for row in rows]


def list_hosted_publish_attempts(
    connection,
    *,
    account_id: str,
    draft_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: Optional[int] = None,
) -> list[HostedPublishAttemptRecord]:
    clauses = ["account_id = ?"]
    params: list[Any] = [account_id]
    if draft_id is not None:
        clauses.append("draft_id = ?")
        params.append(draft_id)
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    limit_clause = ""
    if limit is not None:
        limit_clause = "limit ?"
        params.append(limit)
    rows = connection.execute(
        f"""
        select id, draft_id, account_id, meta_connection_id, instagram_account_id,
               post_type, caption, media_urls_json, status, status_message,
               published_media_id, published_url, claim_worker_id, claimed_at, claim_expires_at, created_at, updated_at
        from hosted_publish_attempts
        where {' and '.join(clauses)}
        order by created_at asc, id asc
        {limit_clause}
        """,
        tuple(params),
    ).fetchall()
    return [_hosted_publish_attempt_from_row(row) for row in rows]


def get_hosted_publish_attempt(connection, *, attempt_id: str) -> Optional[HostedPublishAttemptRecord]:
    row = connection.execute(
        """
        select id, draft_id, account_id, meta_connection_id, instagram_account_id,
               post_type, caption, media_urls_json, status, status_message,
               published_media_id, published_url, claim_worker_id, claimed_at, claim_expires_at, created_at, updated_at
        from hosted_publish_attempts
        where id = ?
        """,
        (attempt_id,),
    ).fetchone()
    return None if row is None else _hosted_publish_attempt_from_row(row)


def update_hosted_publish_attempt(
    connection,
    *,
    attempt_id: str,
    status: str,
    status_message: Optional[str] = None,
    published_media_id: Optional[str] = None,
    published_url: Optional[str] = None,
    status_code: Optional[str] = None,
    clear_claim: bool = False,
) -> HostedPublishAttemptRecord:
    connection.execute(
        """
        update hosted_publish_attempts
        set status = ?,
            status_message = coalesce(?, status_message),
            published_media_id = coalesce(?, published_media_id),
            published_url = coalesce(?, published_url),
            claim_worker_id = case when ? then null else claim_worker_id end,
            claimed_at = case when ? then null else claimed_at end,
            claim_expires_at = case when ? then null else claim_expires_at end,
            updated_at = ?
        where id = ?
        """,
        (
            status,
            status_message,
            published_media_id,
            published_url,
            1 if clear_claim else 0,
            1 if clear_claim else 0,
            1 if clear_claim else 0,
            _now_iso(),
            attempt_id,
        ),
    )
    attempt = get_hosted_publish_attempt(connection, attempt_id=attempt_id)
    if attempt is None:
        raise HostedApiError(f"Unknown hosted publish attempt {attempt_id}")
    return attempt


def list_due_queued_hosted_publish_attempts(
    connection,
    *,
    now: Optional[datetime] = None,
) -> list[HostedPublishAttemptRecord]:
    reference = now or datetime.now(timezone.utc)
    recover_expired_hosted_publish_attempt_claims(connection, now=reference)
    rows = connection.execute(
        """
        select a.id, a.draft_id, a.account_id, a.meta_connection_id, a.instagram_account_id,
               a.post_type, a.caption, a.media_urls_json, a.status, a.status_message,
               a.published_media_id, a.published_url, a.claim_worker_id, a.claimed_at, a.claim_expires_at, a.created_at, a.updated_at
        from hosted_publish_attempts a
        join hosted_drafts d on d.id = a.draft_id
        where a.status = 'queued'
          and (a.claim_expires_at is null or a.claim_expires_at <= ?)
          and d.status = ?
          and d.scheduled_for is not null
          and d.scheduled_for <= ?
        order by d.scheduled_for asc, a.created_at asc, a.id asc
        """,
        (
            reference.isoformat(timespec="seconds"),
            DraftState.READY_TO_PUBLISH.value,
            reference.isoformat(timespec="seconds"),
        ),
    ).fetchall()
    return [_hosted_publish_attempt_from_row(row) for row in rows]


def list_account_due_queued_hosted_publish_attempts(
    connection,
    *,
    account_id: str,
    now: Optional[datetime] = None,
    limit: int = 50,
) -> list[HostedPublishAttemptRecord]:
    reference = now or datetime.now(timezone.utc)
    recover_expired_hosted_publish_attempt_claims(connection, now=reference)
    rows = connection.execute(
        """
        select a.id, a.draft_id, a.account_id, a.meta_connection_id, a.instagram_account_id,
               a.post_type, a.caption, a.media_urls_json, a.status, a.status_message,
               a.published_media_id, a.published_url, a.claim_worker_id, a.claimed_at, a.claim_expires_at, a.created_at, a.updated_at
        from hosted_publish_attempts a
        join hosted_drafts d on d.id = a.draft_id
        where a.account_id = ?
          and a.status = 'queued'
          and (a.claim_expires_at is null or a.claim_expires_at <= ?)
          and d.status = ?
          and d.scheduled_for is not null
          and d.scheduled_for <= ?
        order by d.scheduled_for asc, a.created_at asc, a.id asc
        limit ?
        """,
        (
            account_id,
            reference.isoformat(timespec="seconds"),
            DraftState.READY_TO_PUBLISH.value,
            reference.isoformat(timespec="seconds"),
            limit,
        ),
    ).fetchall()
    return [_hosted_publish_attempt_from_row(row) for row in rows]


def count_account_hosted_publish_attempts(
    connection,
    *,
    account_id: str,
    status: Optional[str] = None,
) -> int:
    clauses = ["account_id = ?"]
    params: list[Any] = [account_id]
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    row = connection.execute(
        f"""
        select count(*)
        from hosted_publish_attempts
        where {' and '.join(clauses)}
        """,
        tuple(params),
    ).fetchone()
    return 0 if row is None else int(row[0])


def count_account_due_queued_hosted_publish_attempts(
    connection,
    *,
    account_id: str,
    now: Optional[datetime] = None,
) -> int:
    reference = now or datetime.now(timezone.utc)
    recover_expired_hosted_publish_attempt_claims(connection, now=reference)
    row = connection.execute(
        """
        select count(*)
        from hosted_publish_attempts a
        join hosted_drafts d on d.id = a.draft_id
        where a.account_id = ?
          and a.status = 'queued'
          and (a.claim_expires_at is null or a.claim_expires_at <= ?)
          and d.status = ?
          and d.scheduled_for is not null
          and d.scheduled_for <= ?
        """,
        (
            account_id,
            reference.isoformat(timespec="seconds"),
            DraftState.READY_TO_PUBLISH.value,
            reference.isoformat(timespec="seconds"),
        ),
    ).fetchone()
    return 0 if row is None else int(row[0])


def count_account_claimed_hosted_publish_attempts(
    connection,
    *,
    account_id: str,
    now: Optional[datetime] = None,
) -> int:
    reference = now or datetime.now(timezone.utc)
    row = connection.execute(
        """
        select count(*)
        from hosted_publish_attempts
        where account_id = ?
          and status = 'queued'
          and claim_expires_at is not null
          and claim_expires_at > ?
        """,
        (account_id, reference.isoformat(timespec="seconds")),
    ).fetchone()
    return 0 if row is None else int(row[0])


def recover_expired_hosted_publish_attempt_claims(
    connection,
    *,
    now: Optional[datetime] = None,
) -> list[str]:
    reference = now or datetime.now(timezone.utc)
    rows = connection.execute(
        """
        select a.id, a.account_id, a.draft_id, d.status
        from hosted_publish_attempts a
        join hosted_drafts d on d.id = a.draft_id
        where a.status = 'queued'
          and a.claim_expires_at is not null
          and a.claim_expires_at <= ?
        order by a.claim_expires_at asc, a.id asc
        """,
        (reference.isoformat(timespec="seconds"),),
    ).fetchall()
    recovered_attempt_ids: list[str] = []
    for attempt_id, account_id, draft_id, draft_status in rows:
        connection.execute(
            """
            update hosted_publish_attempts
            set claim_worker_id = null,
                claimed_at = null,
                claim_expires_at = null,
                updated_at = ?
            where id = ?
            """,
            (_now_iso(), str(attempt_id)),
        )
        if str(draft_status) == DraftState.POSTING.value:
            _update_hosted_draft_state(
                connection,
                account_id=str(account_id),
                draft_id=str(draft_id),
                status=DraftState.READY_TO_PUBLISH.value,
            )
        recovered_attempt_ids.append(str(attempt_id))
    if recovered_attempt_ids:
        connection.commit()
    return recovered_attempt_ids


def get_next_account_due_hosted_publish_attempt(
    connection,
    *,
    account_id: str,
    now: Optional[datetime] = None,
) -> Optional[HostedPublishAttemptRecord]:
    recover_expired_hosted_publish_attempt_claims(connection, now=now)
    attempts = list_account_due_queued_hosted_publish_attempts(connection, account_id=account_id, now=now, limit=1)
    if not attempts:
        return None
    return attempts[0]


def enqueue_hosted_publish_attempt(
    broker: HostedPublishQueueBroker,
    *,
    attempt_id: str,
    available_at: Optional[str],
) -> None:
    if broker.provider == "db_only":
        return
    if available_at is None:
        raise HostedApiError(f"Hosted publish attempt {attempt_id} is missing scheduled availability.")
    client = broker.queue_client
    if client is None:
        raise HostedApiError("External hosted publish queue client is not configured.")
    enqueue = getattr(client, "enqueue_publish_attempt", None)
    if not callable(enqueue):
        raise HostedApiError("External hosted publish queue client does not provide enqueue_publish_attempt().")
    try:
        enqueue(queue_name=broker.queue_name, attempt_id=attempt_id, available_at=available_at)
    except Exception as error:
        raise HostedApiError(f"External hosted publish queue enqueue failed for {attempt_id}: {error}") from error


def dequeue_hosted_publish_attempt(
    broker: HostedPublishQueueBroker,
    *,
    now: datetime,
) -> Optional[str]:
    if broker.provider == "db_only":
        return None
    client = broker.queue_client
    if client is None:
        raise HostedApiError("External hosted publish queue client is not configured.")
    dequeue = getattr(client, "dequeue_publish_attempt", None)
    if not callable(dequeue):
        raise HostedApiError("External hosted publish queue client does not provide dequeue_publish_attempt().")
    try:
        attempt_id = dequeue(queue_name=broker.queue_name, now=now.isoformat(timespec="seconds"))
    except Exception as error:
        raise HostedApiError(f"External hosted publish queue dequeue failed: {error}") from error
    return None if attempt_id is None else str(attempt_id)


def claim_queued_hosted_publish_attempt_by_id(
    connection,
    *,
    attempt_id: str,
    worker_id: str,
    lease_seconds: int = _HOSTED_WORKER_LEASE_SECONDS,
    now: Optional[datetime] = None,
) -> Optional[HostedPublishAttemptRecord]:
    reference = now or datetime.now(timezone.utc)
    recover_expired_hosted_publish_attempt_claims(connection, now=reference)
    row = connection.execute(
        """
        select a.id, a.draft_id, a.account_id, a.meta_connection_id, a.instagram_account_id,
               a.post_type, a.caption, a.media_urls_json, a.status, a.status_message,
               a.published_media_id, a.published_url, a.claim_worker_id, a.claimed_at, a.claim_expires_at, a.created_at, a.updated_at
        from hosted_publish_attempts a
        join hosted_drafts d on d.id = a.draft_id
        where a.id = ?
          and a.status = 'queued'
          and (a.claim_expires_at is null or a.claim_expires_at <= ?)
          and d.status = ?
          and d.scheduled_for is not null
          and d.scheduled_for <= ?
        """,
        (
            attempt_id,
            reference.isoformat(timespec="seconds"),
            DraftState.READY_TO_PUBLISH.value,
            reference.isoformat(timespec="seconds"),
        ),
    ).fetchone()
    if row is None:
        return None
    claimed_at = reference.isoformat(timespec="seconds")
    claim_expires_at = (reference + timedelta(seconds=max(lease_seconds, 1))).isoformat(timespec="seconds")
    cursor = connection.execute(
        """
        update hosted_publish_attempts
        set claim_worker_id = ?,
            claimed_at = ?,
            claim_expires_at = ?,
            updated_at = ?
        where id = ?
          and status = 'queued'
          and (claim_expires_at is null or claim_expires_at <= ?)
        """,
        (
            worker_id,
            claimed_at,
            claim_expires_at,
            _now_iso(),
            attempt_id,
            reference.isoformat(timespec="seconds"),
        ),
    )
    if not cursor.rowcount:
        return None
    return get_hosted_publish_attempt(connection, attempt_id=attempt_id)


def claim_next_due_hosted_publish_attempt_from_broker(
    connection,
    *,
    publish_queue_broker: HostedPublishQueueBroker,
    worker_id: str,
    lease_seconds: int = _HOSTED_WORKER_LEASE_SECONDS,
    now: Optional[datetime] = None,
) -> Optional[HostedPublishAttemptRecord]:
    reference = now or datetime.now(timezone.utc)
    while True:
        attempt_id = dequeue_hosted_publish_attempt(publish_queue_broker, now=reference)
        if attempt_id is None:
            return None
        claimed = claim_queued_hosted_publish_attempt_by_id(
            connection,
            attempt_id=attempt_id,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
            now=reference,
        )
        if claimed is not None:
            return claimed


def claim_next_due_hosted_publish_attempt(
    connection,
    *,
    worker_id: str,
    lease_seconds: int = _HOSTED_WORKER_LEASE_SECONDS,
    now: Optional[datetime] = None,
) -> Optional[HostedPublishAttemptRecord]:
    reference = now or datetime.now(timezone.utc)
    due_attempts = list_due_queued_hosted_publish_attempts(connection, now=reference)
    for attempt in due_attempts:
        claimed_at = reference.isoformat(timespec="seconds")
        claim_expires_at = (reference + timedelta(seconds=max(lease_seconds, 1))).isoformat(timespec="seconds")
        cursor = connection.execute(
            """
            update hosted_publish_attempts
            set claim_worker_id = ?,
                claimed_at = ?,
                claim_expires_at = ?,
                updated_at = ?
            where id = ?
              and status = 'queued'
              and (claim_expires_at is null or claim_expires_at <= ?)
            """,
            (
                worker_id,
                claimed_at,
                claim_expires_at,
                _now_iso(),
                attempt.id,
                reference.isoformat(timespec="seconds"),
            ),
        )
        if cursor.rowcount:
            return get_hosted_publish_attempt(connection, attempt_id=attempt.id)
    return None


def record_hosted_worker_run(
    connection,
    *,
    account_id: Optional[str],
    draft_id: Optional[str],
    publish_attempt_id: Optional[str],
    status: str,
    detail: str,
    started_at: str,
    finished_at: str,
) -> HostedWorkerRunRecord:
    connection.execute(
        """
        insert into hosted_publish_worker_runs (
            account_id, draft_id, publish_attempt_id, status, detail, started_at, finished_at
        ) values (?, ?, ?, ?, ?, ?, ?)
        """,
        (account_id, draft_id, publish_attempt_id, status, detail, started_at, finished_at),
    )
    row = connection.execute(
        """
        select id, account_id, draft_id, publish_attempt_id, status, detail, started_at, finished_at
        from hosted_publish_worker_runs
        where ((account_id = ?) or (account_id is null and ? is null))
          and ((draft_id = ?) or (draft_id is null and ? is null))
          and ((publish_attempt_id = ?) or (publish_attempt_id is null and ? is null))
          and status = ?
          and detail = ?
          and started_at = ?
          and finished_at = ?
        order by id desc
        limit 1
        """,
        (
            account_id,
            account_id,
            draft_id,
            draft_id,
            publish_attempt_id,
            publish_attempt_id,
            status,
            detail,
            started_at,
            finished_at,
        ),
    ).fetchone()
    if row is None:
        raise HostedApiError("Failed to record hosted publish worker run.")
    return _hosted_worker_run_from_row(row)


def list_hosted_worker_runs(
    connection,
    *,
    account_id: str,
    status: Optional[str] = None,
    limit: int = 50,
) -> list[HostedWorkerRunRecord]:
    clauses = ["account_id = ?"]
    params: list[Any] = [account_id]
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    params.append(limit)
    rows = connection.execute(
        f"""
        select id, account_id, draft_id, publish_attempt_id, status, detail, started_at, finished_at
        from hosted_publish_worker_runs
        where {' and '.join(clauses)}
        order by started_at desc, id desc
        limit ?
        """,
        tuple(params),
    ).fetchall()
    return [_hosted_worker_run_from_row(row) for row in rows]


def build_hosted_worker_status(
    connection,
    *,
    account_id: str,
    runtime: Optional[HostedBackgroundWorkerRuntimeRecord] = None,
) -> dict[str, Any]:
    claimed_count = count_account_claimed_hosted_publish_attempts(connection, account_id=account_id)
    queued_count = count_account_hosted_publish_attempts(connection, account_id=account_id, status="queued")
    due_count = count_account_due_queued_hosted_publish_attempts(connection, account_id=account_id)
    next_due = get_next_account_due_hosted_publish_attempt(connection, account_id=account_id)
    latest_run = list_hosted_worker_runs(connection, account_id=account_id, limit=1)
    return {
        "queued_attempt_count": queued_count,
        "claimed_attempt_count": claimed_count,
        "due_attempt_count": due_count,
        "next_due_attempt": None if next_due is None else _serialize_hosted_publish_attempt(next_due),
        "latest_worker_run": None if not latest_run else _serialize_hosted_worker_run(latest_run[0]),
        "worker_execution_mode": "background" if runtime is not None and runtime.enabled else "manual",
        "background_worker_enabled": bool(runtime.enabled) if runtime is not None else False,
    }


def invalidate_active_hosted_draft_approvals(connection, *, draft_id: str, reason: str) -> None:
    connection.execute(
        """
        update hosted_draft_approvals
        set invalidated_at = ?,
            invalidation_reason = ?
        where draft_id = ?
          and invalidated_at is null
        """,
        (_now_iso(), reason, draft_id),
    )


def _create_hosted_draft_approval(
    connection,
    *,
    draft_id: str,
    account_id: str,
    approval_type: str,
    approved_by: Optional[str],
    notes: Optional[str],
) -> HostedDraftApprovalRecord:
    approved_at = _now_iso()
    connection.execute(
        """
        insert into hosted_draft_approvals (
            draft_id, account_id, approval_type, approved_by, approved_at, notes, invalidated_at, invalidation_reason
        ) values (?, ?, ?, ?, ?, ?, null, null)
        """,
        (draft_id, account_id, approval_type, _blank_to_none(approved_by), approved_at, _blank_to_none(notes)),
    )
    row = connection.execute(
        """
        select id, draft_id, account_id, approval_type, approved_by, approved_at, notes, invalidated_at, invalidation_reason
        from hosted_draft_approvals
        where draft_id = ?
          and account_id = ?
          and approval_type = ?
          and ((approved_by = ?) or (approved_by is null and ? is null))
          and approved_at = ?
          and ((notes = ?) or (notes is null and ? is null))
        order by id desc
        limit 1
        """,
        (
            draft_id,
            account_id,
            approval_type,
            _blank_to_none(approved_by),
            _blank_to_none(approved_by),
            approved_at,
            _blank_to_none(notes),
            _blank_to_none(notes),
        ),
    ).fetchone()
    return _hosted_draft_approval_from_row(row)


def _update_hosted_draft_state(connection, *, account_id: str, draft_id: str, status: str) -> HostedDraftRecord:
    connection.execute(
        """
        update hosted_drafts
        set status = ?,
            updated_at = ?
        where account_id = ? and id = ?
        """,
        (status, _now_iso(), account_id, draft_id),
    )
    refreshed = get_hosted_draft(connection, account_id=account_id, draft_id=draft_id)
    if refreshed is None:
        raise HostedApiError(f"Unknown hosted draft {draft_id}")
    return refreshed


def _require_hosted_draft(connection, *, account_id: str, draft_id: str) -> HostedDraftRecord:
    draft = get_hosted_draft(connection, account_id=account_id, draft_id=draft_id)
    if draft is None:
        raise HostedApiError(f"Unknown hosted draft {draft_id}")
    return draft


def run_hosted_publish_worker_once(
    connection,
    *,
    storage_root: Path,
    media_storage_provider: HostedMediaStorageProvider,
    publish_queue_broker: HostedPublishQueueBroker,
    master_key: str,
    meta_key_provider: Optional[HostedMetaKeyProvider] = None,
    publish_executor=None,
    worker_id: Optional[str] = None,
    lease_seconds: int = _HOSTED_WORKER_LEASE_SECONDS,
    now: Optional[datetime] = None,
    record_idle_run: bool = True,
) -> HostedWorkerRunResult:
    started_at = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    resolved_worker_id = worker_id or f"worker-{uuid4()}"
    claimed_attempt = claim_next_due_hosted_publish_attempt_from_broker(
        connection,
        publish_queue_broker=publish_queue_broker,
        worker_id=resolved_worker_id,
        lease_seconds=lease_seconds,
        now=now,
    )
    if claimed_attempt is None:
        claimed_attempt = claim_next_due_hosted_publish_attempt(
            connection,
            worker_id=resolved_worker_id,
            lease_seconds=lease_seconds,
            now=now,
        )
    if claimed_attempt is None:
        if record_idle_run:
            record_hosted_worker_run(
                connection,
                account_id=None,
                draft_id=None,
                publish_attempt_id=None,
                status="idle",
                detail="No due queued hosted publish attempts were found.",
                started_at=started_at,
                finished_at=_now_iso(),
            )
        connection.commit()
        return HostedWorkerRunResult(
            processed_attempt_id=None,
            status="idle",
            detail="No due queued hosted publish attempts were found.",
        )
    job = build_hosted_publish_job(
        connection,
        attempt_id=claimed_attempt.id,
        master_key=master_key,
        meta_key_provider=meta_key_provider,
    )
    executor = publish_executor or execute_hosted_publish_job_via_meta_graph
    _update_hosted_draft_state(
        connection,
        account_id=job.attempt.account_id,
        draft_id=job.draft.id,
        status=DraftState.POSTING.value,
    )
    connection.commit()
    try:
        result = executor(job)
    except Exception as error:
        safe_message = redact_secrets(str(error), [job.access_token, *job.media_urls])
        if _looks_like_meta_reauth_error(safe_message):
            update_meta_connection_status(connection, connection_id=job.connection.id, status="reauth_required")
        update_hosted_publish_attempt(
            connection,
            attempt_id=job.attempt.id,
            status="failed",
            status_message=safe_message,
            clear_claim=True,
        )
        _update_hosted_draft_state(
            connection,
            account_id=job.attempt.account_id,
            draft_id=job.draft.id,
            status=DraftState.FAILED.value,
        )
        record_hosted_worker_run(
            connection,
            account_id=job.attempt.account_id,
            draft_id=job.draft.id,
            publish_attempt_id=job.attempt.id,
            status="failed",
            detail=safe_message,
            started_at=started_at,
            finished_at=_now_iso(),
        )
        connection.commit()
        return HostedWorkerRunResult(
            processed_attempt_id=job.attempt.id,
            status="failed",
            detail=safe_message,
        )
    update_hosted_publish_attempt(
        connection,
        attempt_id=job.attempt.id,
        status="published",
        status_message=result.status_message or "Hosted publish worker completed successfully.",
        published_media_id=result.published_media_id,
        published_url=result.published_url,
        clear_claim=True,
    )
    _update_hosted_draft_state(
        connection,
        account_id=job.attempt.account_id,
        draft_id=job.draft.id,
        status=DraftState.POSTED.value,
    )
    mark_hosted_media_assets_deleted(
        connection,
        storage_root=storage_root,
        media_storage_provider=media_storage_provider,
        asset_ids=[asset.id for asset in job.media_assets],
        reason="published",
    )
    record_hosted_worker_run(
        connection,
        account_id=job.attempt.account_id,
        draft_id=job.draft.id,
        publish_attempt_id=job.attempt.id,
        status="published",
        detail=result.status_message or "Hosted publish worker completed successfully.",
        started_at=started_at,
        finished_at=_now_iso(),
    )
    connection.commit()
    return HostedWorkerRunResult(
        processed_attempt_id=job.attempt.id,
        status="published",
        detail=result.status_message or "Hosted publish worker completed successfully.",
    )


def run_hosted_publish_worker_batch(
    connection,
    *,
    storage_root: Path,
    media_storage_provider: HostedMediaStorageProvider,
    publish_queue_broker: HostedPublishQueueBroker,
    master_key: str,
    meta_key_provider: Optional[HostedMetaKeyProvider] = None,
    publish_executor=None,
    max_attempts: int,
    worker_id: Optional[str] = None,
    lease_seconds: int = _HOSTED_WORKER_LEASE_SECONDS,
    now: Optional[datetime] = None,
    record_idle_run: bool = True,
) -> HostedWorkerBatchResult:
    resolved_worker_id = worker_id or f"worker-batch-{uuid4()}"
    results: list[HostedWorkerRunResult] = []
    for _ in range(max_attempts):
        result = run_hosted_publish_worker_once(
            connection,
            storage_root=storage_root,
            media_storage_provider=media_storage_provider,
            publish_queue_broker=publish_queue_broker,
            master_key=master_key,
            meta_key_provider=meta_key_provider,
            publish_executor=publish_executor,
            worker_id=resolved_worker_id,
            lease_seconds=lease_seconds,
            now=now,
            record_idle_run=record_idle_run,
        )
        if result.status == "idle":
            break
        results.append(result)
    return HostedWorkerBatchResult(
        requested_max_attempts=max_attempts,
        processed_count=len(results),
        results=results,
    )


def build_hosted_publish_job(
    connection,
    *,
    attempt_id: str,
    master_key: str,
    meta_key_provider: Optional[HostedMetaKeyProvider] = None,
) -> HostedPublishJob:
    attempt = get_hosted_publish_attempt(connection, attempt_id=attempt_id)
    if attempt is None:
        raise HostedApiError(f"Unknown hosted publish attempt {attempt_id}")
    draft = _require_hosted_draft(connection, account_id=attempt.account_id, draft_id=attempt.draft_id)
    row = connection.execute(
        """
        select id, account_id, encrypted_token, encryption_dek_version, encryption_algorithm, encryption_provider_mode, encryption_key_reference,
               page_id, instagram_account_id, connected_at, updated_at, status
        from meta_connections
        where id = ? and account_id = ?
        """,
        (attempt.meta_connection_id, attempt.account_id),
    ).fetchone()
    if row is None:
        raise HostedApiError(f"Hosted publish attempt {attempt.id} references a missing Meta connection.")
    meta_connection = _meta_connection_from_row(row)
    access_token = decrypt_meta_access_token(
        meta_connection.encrypted_token,
        account_id=attempt.account_id,
        master_key=master_key,
        meta_key_provider=meta_key_provider,
    )
    media_assets = list_hosted_draft_assets(connection, account_id=attempt.account_id, draft_id=attempt.draft_id)
    return HostedPublishJob(
        attempt=attempt,
        draft=draft,
        connection=meta_connection,
        media_assets=media_assets,
        media_urls=list(attempt.media_urls),
        access_token=access_token,
    )


def execute_hosted_publish_job_via_meta_graph(job: HostedPublishJob) -> HostedPublishExecutionResult:
    client = MetaGraphClient(
        MetaGraphConfig(
            access_token=job.access_token,
            page_id=job.connection.page_id,
            instagram_account_id=job.connection.instagram_account_id,
        )
    )
    if job.draft.post_type == "single_image":
        payload = client.create_image_container(
            job.connection.instagram_account_id,
            image_url=job.media_urls[0],
            caption=job.draft.caption or "",
        )
        container_id = str(payload.get("id") or "")
        if not container_id:
            raise MetaGraphRequestError("Meta Graph did not return a media container id")
        status_payload = client.get_media_container_status(container_id)
        status_code = str(status_payload.get("status_code") or "")
        if status_code != "FINISHED":
            raise MetaGraphRequestError(f"Meta media container {container_id} is not ready: {status_code or '<unknown>'}")
        publish_payload = client.publish_media(job.connection.instagram_account_id, creation_id=container_id)
        published_media_id = str(publish_payload.get("id") or "")
        if not published_media_id:
            raise MetaGraphRequestError("Meta Graph did not return a published media id")
        return HostedPublishExecutionResult(
            published_media_id=published_media_id,
            status_code=status_code,
            status_message="Hosted single-image publish succeeded.",
        )
    if job.draft.post_type == "carousel":
        child_ids: list[str] = []
        for media_url in job.media_urls:
            child = client.create_carousel_item_container(job.connection.instagram_account_id, image_url=media_url)
            child_id = str(child.get("id") or "")
            if not child_id:
                raise MetaGraphRequestError("Meta Graph did not return a carousel child container id")
            child_ids.append(child_id)
        payload = client.create_carousel_container(
            job.connection.instagram_account_id,
            child_container_ids=child_ids,
            caption=job.draft.caption or "",
        )
        container_id = str(payload.get("id") or "")
        if not container_id:
            raise MetaGraphRequestError("Meta Graph did not return a carousel container id")
        status_payload = client.get_media_container_status(container_id)
        status_code = str(status_payload.get("status_code") or "")
        if status_code != "FINISHED":
            raise MetaGraphRequestError(f"Meta carousel container {container_id} is not ready: {status_code or '<unknown>'}")
        publish_payload = client.publish_media(job.connection.instagram_account_id, creation_id=container_id)
        published_media_id = str(publish_payload.get("id") or "")
        if not published_media_id:
            raise MetaGraphRequestError("Meta Graph did not return a published media id")
        return HostedPublishExecutionResult(
            published_media_id=published_media_id,
            status_code=status_code,
            status_message="Hosted carousel publish succeeded.",
        )
    if job.draft.post_type == "reel":
        payload = client.create_reel_container(
            job.connection.instagram_account_id,
            video_url=job.media_urls[0],
            caption=job.draft.caption or "",
        )
        container_id = str(payload.get("id") or "")
        if not container_id:
            raise MetaGraphRequestError("Meta Graph did not return a reel container id")
        status_payload = client.get_media_container_status(container_id)
        status_code = str(status_payload.get("status_code") or "")
        if status_code != "FINISHED":
            raise MetaGraphRequestError(f"Meta reel container {container_id} is not ready: {status_code or '<unknown>'}")
        publish_payload = client.publish_media(job.connection.instagram_account_id, creation_id=container_id)
        published_media_id = str(publish_payload.get("id") or "")
        if not published_media_id:
            raise MetaGraphRequestError("Meta Graph did not return a published media id")
        return HostedPublishExecutionResult(
            published_media_id=published_media_id,
            status_code=status_code,
            status_message="Hosted reel publish succeeded.",
        )
    raise HostedApiError(f"Unsupported hosted publish post type: {job.draft.post_type}")


def mark_hosted_media_assets_deleted(
    connection,
    *,
    storage_root: Path,
    media_storage_provider: HostedMediaStorageProvider,
    asset_ids: list[str],
    reason: str,
) -> None:
    for asset_id in asset_ids:
        asset = get_hosted_media_asset_by_id(connection, asset_id=asset_id)
        if asset is None:
            continue
        delete_hosted_media_asset_bytes(
            media_storage_provider,
            storage_root=storage_root,
            asset=asset,
        )
        connection.execute(
            """
            update hosted_media_assets
            set status = 'deleted',
                deleted_at = ?
            where id = ?
            """,
            (_now_iso(), asset_id),
        )


def update_meta_connection_status(connection, *, connection_id: str, status: str) -> None:
    connection.execute(
        """
        update meta_connections
        set status = ?,
            updated_at = ?
        where id = ?
        """,
        (status, _now_iso(), connection_id),
    )


def _looks_like_meta_reauth_error(message: str) -> bool:
    lowered = message.lower()
    return "oauth" in lowered or "access token" in lowered or "invalid token" in lowered


def create_hosted_publish_attempt(
    connection,
    *,
    request: Request,
    account: AccountRecord,
    draft: HostedDraftRecord,
    assets: list[HostedMediaAssetRecord],
    master_key: str,
    execute: bool,
    meta_connection_id: Optional[str],
    publish_queue_broker: HostedPublishQueueBroker,
) -> HostedPublishAttemptRecord:
    if not assets:
        raise HostedApiError(f"Hosted draft {draft.id} has no uploaded media.")
    if execute and draft.status != DraftState.READY_TO_PUBLISH.value:
        raise HostedApiError(
            f"Hosted draft {draft.id} must be ready_to_publish before execute=true publish; current status is {draft.status}"
        )
    connection_record = resolve_meta_connection_for_publish(
        connection,
        account_id=account.id,
        meta_connection_id=meta_connection_id,
    )
    enforce_hosted_publish_cap(connection, account=account)
    media_urls = [
        build_hosted_asset_signed_url(request, asset_id=asset.id, master_key=master_key)
        for asset in assets
    ]
    attempt_id = str(uuid4())
    status = "queued" if execute else "validated"
    status_message = (
        "Queued for hosted publish worker execution."
        if execute
        else "Validated locally; no live Meta publish was executed."
    )
    now = _now_iso()
    connection.execute(
        """
        insert into hosted_publish_attempts (
            id, draft_id, account_id, meta_connection_id, instagram_account_id,
            post_type, caption, media_urls_json, status, status_message,
            published_media_id, published_url, created_at, updated_at
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, null, null, ?, ?)
        """,
        (
            attempt_id,
            draft.id,
            account.id,
            connection_record.id,
            connection_record.instagram_account_id,
            draft.post_type,
            draft.caption,
            json.dumps(media_urls),
            status,
            status_message,
            now,
            now,
        ),
    )
    row = connection.execute(
        """
        select id, draft_id, account_id, meta_connection_id, instagram_account_id,
               post_type, caption, media_urls_json, status, status_message,
               published_media_id, published_url, claim_worker_id, claimed_at, claim_expires_at, created_at, updated_at
        from hosted_publish_attempts
        where id = ?
        """,
        (attempt_id,),
    ).fetchone()
    if status == "queued":
        try:
            enqueue_hosted_publish_attempt(
                publish_queue_broker,
                attempt_id=attempt_id,
                available_at=draft.scheduled_for,
            )
        except HostedApiError:
            rollback = getattr(connection, "rollback", None)
            if callable(rollback):
                rollback()
            raise
    connection.commit()
    return _hosted_publish_attempt_from_row(row)


def resolve_meta_connection_for_publish(
    connection,
    *,
    account_id: str,
    meta_connection_id: Optional[str],
) -> MetaConnectionRecord:
    if meta_connection_id:
        row = connection.execute(
            """
            select id, account_id, encrypted_token, encryption_dek_version, encryption_algorithm, encryption_provider_mode, encryption_key_reference,
                   page_id, instagram_account_id, connected_at, updated_at, status
            from meta_connections
            where id = ? and account_id = ?
            """,
            (meta_connection_id, account_id),
        ).fetchone()
        if row is None:
            raise HostedApiError(f"Unknown Meta connection {meta_connection_id} for this account.")
        record = _meta_connection_from_row(row)
        if record.status != "active":
            raise HostedApiError(f"Meta connection {meta_connection_id} is not active.")
        return record
    connections = [
        connection_record
        for connection_record in list_meta_connections(connection, account_id=account_id)
        if connection_record.status == "active"
    ]
    if not connections:
        raise HostedApiError("Hosted publish requires an active Meta connection.")
    return connections[0]


def enforce_hosted_publish_cap(connection, *, account: AccountRecord) -> None:
    publish_cap = _publish_cap_for_tier(account.tier)
    if publish_cap is None:
        return
    used = count_hosted_publish_attempts_for_cap(connection, account=account)
    if used >= publish_cap:
        raise HostedApiError(
            f"Publish quota reached for tier {account.tier}: {used}/{publish_cap}. Upgrade required."
        )


def enforce_meta_connection_cap(connection, *, account_id: str, account_tier: str) -> None:
    connection_cap = _meta_connection_cap_for_tier(account_tier)
    if connection_cap is None:
        return
    used = count_meta_connections(connection, account_id=account_id)
    if used >= connection_cap:
        raise HostedApiError(
            f"Meta connection quota reached for tier {account_tier}: {used}/{connection_cap}. Upgrade required."
        )


def count_hosted_publish_attempts_for_cap(connection, *, account: AccountRecord) -> int:
    if account.tier == "trial":
        row = connection.execute(
            """
            select count(*)
            from hosted_publish_attempts
            where account_id = ?
              and status in ('queued', 'published')
            """,
            (account.id,),
        ).fetchone()
        return int(row[0]) if row is not None else 0
    month_start = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    row = connection.execute(
        """
        select count(*)
        from hosted_publish_attempts
        where account_id = ?
          and status in ('queued', 'published')
          and created_at >= ?
        """,
        (account.id, month_start.isoformat(timespec="seconds")),
    ).fetchone()
    return int(row[0]) if row is not None else 0


def _handle_checkout_session_completed(
    connection,
    *,
    account_id: str,
    obj: Mapping[str, Any],
    event_id: str,
) -> dict[str, Any]:
    metadata = obj.get("metadata")
    metadata_map = metadata if isinstance(metadata, Mapping) else {}
    tier = _normalize_billing_tier(str(metadata_map.get("tier") or "hobby"))
    customer_id = str(obj.get("customer") or "").strip()
    subscription_id = str(obj.get("subscription") or "").strip() or None
    if not customer_id:
        raise HostedApiError("checkout.session.completed is missing customer.")
    update_account_subscription_state(connection, account_id=account_id, tier=tier, stripe_customer_id=customer_id, trial_ends_at=None)
    subscription = upsert_billing_subscription(
        connection,
        account_id=account_id,
        stripe_customer_id=customer_id,
        stripe_subscription_id=subscription_id,
        tier=tier,
        status="active",
        current_period_end=None,
        cancel_at_period_end=False,
        payment_grace_ends_at=None,
        last_event_id=event_id,
    )
    return {"account_id": account_id, "tier": subscription.tier, "billing_status": subscription.status}


def _handle_subscription_updated(
    connection,
    *,
    account_id: str,
    obj: Mapping[str, Any],
    event_id: str,
) -> dict[str, Any]:
    metadata = obj.get("metadata")
    metadata_map = metadata if isinstance(metadata, Mapping) else {}
    existing = get_billing_subscription(connection, account_id=account_id)
    customer_id = str(obj.get("customer") or (existing.stripe_customer_id if existing else "")).strip()
    if not customer_id:
        raise HostedApiError("customer.subscription.updated is missing customer.")
    raw_status = str(obj.get("status") or "active").strip() or "active"
    tier = _normalize_billing_tier(str(metadata_map.get("tier") or (existing.tier if existing else "hobby")))
    subscription = upsert_billing_subscription(
        connection,
        account_id=account_id,
        stripe_customer_id=customer_id,
        stripe_subscription_id=str(obj.get("id") or (existing.stripe_subscription_id if existing else "")).strip() or None,
        tier=tier,
        status=raw_status,
        current_period_end=_stripe_timestamp_to_iso(obj.get("current_period_end")),
        cancel_at_period_end=bool(obj.get("cancel_at_period_end")),
        payment_grace_ends_at=existing.payment_grace_ends_at if existing else None,
        last_event_id=event_id,
    )
    if raw_status in {"active", "trialing"}:
        update_account_subscription_state(connection, account_id=account_id, tier=tier, stripe_customer_id=customer_id, trial_ends_at=None)
    elif raw_status in {"canceled", "unpaid", "incomplete_expired"}:
        update_account_subscription_state(connection, account_id=account_id, tier="churned", stripe_customer_id=customer_id, trial_ends_at=None)
    return {"account_id": account_id, "tier": get_account(connection, account_id).tier, "billing_status": subscription.status}


def _handle_subscription_deleted(
    connection,
    *,
    account_id: str,
    obj: Mapping[str, Any],
    event_id: str,
) -> dict[str, Any]:
    existing = get_billing_subscription(connection, account_id=account_id)
    customer_id = str(obj.get("customer") or (existing.stripe_customer_id if existing else "")).strip()
    if not customer_id:
        raise HostedApiError("customer.subscription.deleted is missing customer.")
    subscription = upsert_billing_subscription(
        connection,
        account_id=account_id,
        stripe_customer_id=customer_id,
        stripe_subscription_id=str(obj.get("id") or (existing.stripe_subscription_id if existing else "")).strip() or None,
        tier="churned",
        status="canceled",
        current_period_end=_stripe_timestamp_to_iso(obj.get("current_period_end")),
        cancel_at_period_end=bool(obj.get("cancel_at_period_end")),
        payment_grace_ends_at=None,
        last_event_id=event_id,
    )
    update_account_subscription_state(connection, account_id=account_id, tier="churned", stripe_customer_id=customer_id, trial_ends_at=None)
    return {"account_id": account_id, "tier": "churned", "billing_status": subscription.status}


def _handle_invoice_payment_failed(
    connection,
    *,
    account_id: str,
    obj: Mapping[str, Any],
    event_id: str,
    received_at: datetime,
) -> dict[str, Any]:
    existing = get_billing_subscription(connection, account_id=account_id)
    customer_id = str(obj.get("customer") or (existing.stripe_customer_id if existing else "")).strip()
    if not customer_id:
        raise HostedApiError("invoice.payment_failed is missing customer.")
    active_tier = existing.tier if existing is not None else get_account(connection, account_id).tier
    grace_ends_at = (received_at + timedelta(days=_PAYMENT_GRACE_PERIOD_DAYS)).isoformat(timespec="seconds")
    subscription = upsert_billing_subscription(
        connection,
        account_id=account_id,
        stripe_customer_id=customer_id,
        stripe_subscription_id=str(obj.get("subscription") or (existing.stripe_subscription_id if existing else "")).strip() or None,
        tier=active_tier,
        status="past_due",
        current_period_end=existing.current_period_end if existing else None,
        cancel_at_period_end=existing.cancel_at_period_end if existing else False,
        payment_grace_ends_at=grace_ends_at,
        last_event_id=event_id,
    )
    return {
        "account_id": account_id,
        "tier": get_account(connection, account_id).tier,
        "billing_status": subscription.status,
        "payment_grace_ends_at": grace_ends_at,
    }


def list_hosted_assets_by_ids(
    connection,
    *,
    account_id: str,
    asset_ids: list[str],
) -> list[HostedMediaAssetRecord]:
    assets: list[HostedMediaAssetRecord] = []
    for asset_id in asset_ids:
        asset = get_hosted_media_asset(connection, account_id=account_id, asset_id=asset_id)
        if asset is None:
            continue
        assets.append(asset)
    assets_by_id = {asset.id: asset for asset in assets}
    return [assets_by_id[asset_id] for asset_id in asset_ids if asset_id in assets_by_id]


def infer_hosted_post_type(
    assets: list[HostedMediaAssetRecord],
    *,
    requested_post_type: Optional[str],
) -> str:
    resolved_post_type = (requested_post_type or "").strip()
    if not resolved_post_type:
        if len(assets) == 1 and assets[0].media_type == "video":
            return "reel"
        if len(assets) == 1:
            return "single_image"
        return "carousel"
    if resolved_post_type == "single_image":
        if len(assets) != 1 or assets[0].media_type != "image":
            raise HostedApiError("single_image drafts require exactly one uploaded image.")
        return resolved_post_type
    if resolved_post_type == "reel":
        if len(assets) != 1 or assets[0].media_type != "video":
            raise HostedApiError("reel drafts require exactly one uploaded video.")
        return resolved_post_type
    if resolved_post_type == "carousel":
        if len(assets) < 2:
            raise HostedApiError("carousel drafts require at least two uploaded assets.")
        return resolved_post_type
    raise HostedApiError(f"Unsupported hosted draft post type: {resolved_post_type}")


def resolve_hosted_media_path(storage_root: Path, asset: HostedMediaAssetRecord) -> Path:
    return storage_root / asset.stored_path


def build_hosted_media_object_key(
    *,
    account_id: str,
    asset_id: str,
    extension: str,
    key_prefix: Optional[str] = None,
) -> str:
    prefix = _blank_to_none(key_prefix)
    base = f"{account_id}/{asset_id}{extension}"
    return base if prefix is None else f"{prefix.rstrip('/')}/{base}"


def check_hosted_media_storage_ready(provider: HostedMediaStorageProvider) -> bool:
    if provider.provider == "local_filesystem":
        if provider.storage_root is None:
            raise HostedApiError("Hosted API readiness failed: local storage root is not configured.")
        storage_parent = provider.storage_root.parent
        if provider.storage_root.exists() or storage_parent.exists():
            return True
        raise HostedApiError("Hosted API readiness failed: storage root parent is missing.")
    if provider.object_store_client is None:
        raise HostedApiError("Hosted API readiness failed: managed object storage client is missing.")
    healthcheck = getattr(provider.object_store_client, "healthcheck", None)
    if callable(healthcheck):
        try:
            healthcheck()
        except Exception as error:
            raise HostedApiError(f"Hosted API readiness failed: managed object storage healthcheck failed: {error}") from error
    return True


def check_hosted_publish_queue_broker_ready(broker: HostedPublishQueueBroker) -> bool:
    if broker.provider == "db_only":
        return True
    client = broker.queue_client
    if client is None:
        raise HostedApiError("Hosted API readiness failed: external hosted publish queue client is missing.")
    healthcheck = getattr(client, "healthcheck", None)
    if callable(healthcheck):
        try:
            healthcheck()
        except Exception as error:
            raise HostedApiError(f"Hosted API readiness failed: external hosted publish queue healthcheck failed: {error}") from error
    queue_depth = getattr(client, "queue_depth", None)
    if callable(queue_depth):
        try:
            queue_depth(queue_name=broker.queue_name)
        except TypeError:
            try:
                queue_depth(broker.queue_name)
            except Exception as error:
                raise HostedApiError(
                    f"Hosted API readiness failed: external hosted publish queue depth check failed: {error}"
                ) from error
        except Exception as error:
            raise HostedApiError(
                f"Hosted API readiness failed: external hosted publish queue depth check failed: {error}"
            ) from error
    return True


def write_hosted_media_asset_bytes(
    provider: HostedMediaStorageProvider,
    *,
    storage_root: Path,
    stored_path: str,
    content: bytes,
    content_type: Optional[str],
) -> None:
    if provider.provider == "local_filesystem":
        absolute_path = storage_root / stored_path
        absolute_path.parent.mkdir(parents=True, exist_ok=True)
        absolute_path.write_bytes(content)
        return
    client = provider.object_store_client
    if client is None:
        raise HostedApiError("Managed object storage client is not configured.")
    put_object = getattr(client, "put_object", None)
    if not callable(put_object):
        raise HostedApiError("Managed object storage client does not provide put_object().")
    try:
        put_object(stored_path, content, content_type=content_type)
    except Exception as error:
        raise HostedApiError(f"Managed object storage write failed for {stored_path}: {error}") from error


def read_hosted_media_asset_bytes(
    provider: HostedMediaStorageProvider,
    *,
    storage_root: Path,
    asset: HostedMediaAssetRecord,
) -> bytes:
    if asset.storage_provider == "local_filesystem":
        media_path = resolve_hosted_media_path(storage_root, asset)
        if not media_path.exists():
            raise HostedApiError(f"Hosted media file missing for {asset.id}")
        return media_path.read_bytes()
    if asset.storage_provider == "managed_object_storage":
        client = provider.object_store_client
        if client is None:
            raise HostedApiError(f"Managed object storage client is not configured for {asset.id}")
        get_object = getattr(client, "get_object", None)
        if not callable(get_object):
            raise HostedApiError("Managed object storage client does not provide get_object().")
        try:
            return bytes(get_object(asset.stored_path))
        except FileNotFoundError as error:
            raise HostedApiError(f"Hosted media object missing for {asset.id}") from error
        except Exception as error:
            raise HostedApiError(f"Managed object storage read failed for {asset.id}: {error}") from error
    raise HostedApiError(f"Unsupported hosted media storage provider on asset {asset.id}: {asset.storage_provider}")


def delete_hosted_media_asset_bytes(
    provider: HostedMediaStorageProvider,
    *,
    storage_root: Path,
    asset: HostedMediaAssetRecord,
) -> None:
    if asset.storage_provider == "local_filesystem":
        media_path = resolve_hosted_media_path(storage_root, asset)
        if media_path.exists():
            media_path.unlink()
        return
    if asset.storage_provider == "managed_object_storage":
        client = provider.object_store_client
        if client is None:
            raise HostedApiError(f"Managed object storage client is not configured for {asset.id}")
        delete_object = getattr(client, "delete_object", None)
        if not callable(delete_object):
            raise HostedApiError("Managed object storage client does not provide delete_object().")
        try:
            delete_object(asset.stored_path)
        except Exception as error:
            raise HostedApiError(f"Managed object storage delete failed for {asset.id}: {error}") from error
        return
    raise HostedApiError(f"Unsupported hosted media storage provider on asset {asset.id}: {asset.storage_provider}")


def build_hosted_asset_signed_url(
    request: Request,
    *,
    asset_id: str,
    master_key: str,
    ttl_seconds: int = _DEFAULT_SIGNED_URL_TTL_SECONDS,
) -> str:
    expires_at = (
        datetime.now(timezone.utc) + timedelta(seconds=max(ttl_seconds, 1))
    ).isoformat(timespec="seconds")
    signature = sign_hosted_asset_url(asset_id=asset_id, expires_at=expires_at, master_key=master_key)
    return str(
        request.url_for("download_hosted_media_asset", asset_id=asset_id).include_query_params(
            expires_at=expires_at,
            signature=signature,
        )
    )


def sign_hosted_asset_url(*, asset_id: str, expires_at: str, master_key: str) -> str:
    digest = hmac.new(
        hashlib.sha256(master_key.encode("utf-8")).digest(),
        f"{asset_id}:{expires_at}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return digest


def verify_hosted_asset_signature(*, asset_id: str, expires_at: str, signature: str, master_key: str) -> None:
    try:
        expires = datetime.fromisoformat(expires_at)
    except ValueError as error:
        raise HostedApiError("Signed media URL expiry is invalid.") from error
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires < datetime.now(timezone.utc):
        raise HostedApiError("Signed media URL has expired.")
    expected = sign_hosted_asset_url(asset_id=asset_id, expires_at=expires_at, master_key=master_key)
    if not secrets.compare_digest(signature, expected):
        raise HostedApiError("Signed media URL failed verification.")


def decrypt_meta_access_token(
    encrypted_token: bytes,
    *,
    account_id: str,
    master_key: str,
    meta_key_provider: Optional[HostedMetaKeyProvider] = None,
) -> str:
    payload = json.loads(encrypted_token.decode("utf-8"))
    if int(payload.get("v") or 0) != _TOKEN_ENVELOPE_VERSION:
        raise HostedApiError("Unsupported token envelope version.")
    algorithm = normalize_meta_token_encryption_algorithm(str(payload.get("alg") or "pbkdf2_hmac_xor_v1"))
    dek_version = int(payload["dek_version"])
    root_key = _resolve_payload_envelope_root_key(
        payload=payload,
        account_id=account_id,
        dek_version=dek_version,
        master_key=master_key,
        meta_key_provider=meta_key_provider,
    )
    if algorithm == "libsodium_secretbox_v1":
        _auth_key, enc_key = _derive_envelope_keys_from_root(
            root_key=root_key,
            account_id=account_id,
            dek_version=dek_version,
        )
        nonce = bytes.fromhex(str(payload["nonce"]))
        ciphertext = bytes.fromhex(str(payload["ciphertext"]))
        secret_box = _load_secretbox_dependencies()
        try:
            plaintext = secret_box(enc_key).decrypt(ciphertext, nonce)
        except Exception as error:
            raise HostedApiError("Encrypted token failed integrity verification.") from error
        return plaintext.decode("utf-8")
    nonce = bytes.fromhex(str(payload["nonce"]))
    ciphertext = bytes.fromhex(str(payload["ciphertext"]))
    expected_tag = bytes.fromhex(str(payload["tag"]))
    auth_key, enc_key = _derive_envelope_keys_from_root(
        root_key=root_key,
        account_id=account_id,
        dek_version=dek_version,
    )
    aad = _aad(account_id=account_id, dek_version=dek_version)
    actual_tag = hmac.new(auth_key, aad + nonce + ciphertext, hashlib.sha256).digest()
    if not secrets.compare_digest(expected_tag, actual_tag):
        raise HostedApiError("Encrypted token failed integrity verification.")
    plaintext = _xor_bytes(ciphertext, _keystream(enc_key=enc_key, nonce=nonce, length=len(ciphertext)))
    return plaintext.decode("utf-8")


def encrypt_meta_access_token(
    token: str,
    *,
    account_id: str,
    master_key: str,
    dek_version: int,
    meta_key_provider: Optional[HostedMetaKeyProvider] = None,
    encryption_algorithm: str = "pbkdf2_hmac_xor_v1",
) -> bytes:
    resolved_algorithm = normalize_meta_token_encryption_algorithm(encryption_algorithm)
    root_key, envelope_fields = _prepare_envelope_root_key_for_encrypt(
        account_id=account_id,
        dek_version=dek_version,
        master_key=master_key,
        meta_key_provider=meta_key_provider,
    )
    auth_key, enc_key = _derive_envelope_keys_from_root(
        root_key=root_key,
        account_id=account_id,
        dek_version=dek_version,
    )
    if resolved_algorithm == "libsodium_secretbox_v1":
        secret_box = _load_secretbox_dependencies()
        nonce_size = int(getattr(secret_box, "NONCE_SIZE", 24))
        nonce = secrets.token_bytes(nonce_size)
        ciphertext = secret_box(enc_key).encrypt(token.encode("utf-8"), nonce).ciphertext
        payload = {
            "v": _TOKEN_ENVELOPE_VERSION,
            "alg": resolved_algorithm,
            "dek_version": dek_version,
            "nonce": nonce.hex(),
            "ciphertext": ciphertext.hex(),
            **envelope_fields,
        }
        return json.dumps(payload, sort_keys=True).encode("utf-8")
    nonce = secrets.token_bytes(16)
    plaintext = token.encode("utf-8")
    ciphertext = _xor_bytes(plaintext, _keystream(enc_key=enc_key, nonce=nonce, length=len(plaintext)))
    aad = _aad(account_id=account_id, dek_version=dek_version)
    tag = hmac.new(auth_key, aad + nonce + ciphertext, hashlib.sha256).digest()
    payload = {
        "v": _TOKEN_ENVELOPE_VERSION,
        "alg": resolved_algorithm,
        "dek_version": dek_version,
        "nonce": nonce.hex(),
        "ciphertext": ciphertext.hex(),
        "tag": tag.hex(),
        **envelope_fields,
    }
    return json.dumps(payload, sort_keys=True).encode("utf-8")


def _derive_envelope_keys(
    *,
    master_key: str,
    account_id: str,
    dek_version: int,
    meta_key_provider: Optional[HostedMetaKeyProvider] = None,
) -> tuple[bytes, bytes]:
    root = _resolve_envelope_root_key(
        master_key=master_key,
        dek_version=dek_version,
        meta_key_provider=meta_key_provider,
    )
    return _derive_envelope_keys_from_root(root_key=root, account_id=account_id, dek_version=dek_version)


def _derive_envelope_keys_from_root(
    *,
    root_key: bytes,
    account_id: str,
    dek_version: int,
) -> tuple[bytes, bytes]:
    salt = f"post-relay-hosted::{account_id}::{dek_version}".encode("utf-8")
    material = hashlib.pbkdf2_hmac("sha256", root_key, salt, 100_000, dklen=64)
    return material[:32], material[32:]


def _prepare_envelope_root_key_for_encrypt(
    *,
    account_id: str,
    dek_version: int,
    master_key: str,
    meta_key_provider: Optional[HostedMetaKeyProvider],
) -> tuple[bytes, dict[str, Any]]:
    provider = meta_key_provider or build_hosted_meta_key_provider(master_key=master_key)
    if provider.uses_external_kms:
        key_reference = resolve_meta_key_reference(dek_version=dek_version, meta_key_provider=provider)
        if key_reference is None:
            raise HostedApiError(f"Hosted Meta key reference is unavailable for DEK version {dek_version}.")
        root_key, wrapped_root_key = _generate_external_kms_wrapped_root_key(
            provider=provider,
            key_reference=key_reference,
            account_id=account_id,
            dek_version=dek_version,
        )
        return root_key, {
            "key_reference": key_reference,
            "wrapped_root_key": wrapped_root_key.hex(),
        }
    root = _resolve_envelope_root_key(
        master_key=master_key,
        dek_version=dek_version,
        meta_key_provider=meta_key_provider,
    )
    return root, {}


def _resolve_payload_envelope_root_key(
    *,
    payload: Mapping[str, Any],
    account_id: str,
    dek_version: int,
    master_key: str,
    meta_key_provider: Optional[HostedMetaKeyProvider],
) -> bytes:
    wrapped_root_key = payload.get("wrapped_root_key")
    if wrapped_root_key is not None:
        provider = meta_key_provider or build_hosted_meta_key_provider(master_key=master_key)
        if not provider.uses_external_kms:
            raise HostedApiError("External hosted KMS provider is required to decrypt this token.")
        key_reference = str(payload.get("key_reference") or "")
        if not key_reference:
            raise HostedApiError("Encrypted token is missing its external KMS key reference.")
        return _decrypt_external_kms_wrapped_root_key(
            provider=provider,
            key_reference=key_reference,
            wrapped_root_key=bytes.fromhex(str(wrapped_root_key)),
            account_id=account_id,
            dek_version=dek_version,
        )
    return _resolve_envelope_root_key(
        master_key=master_key,
        dek_version=dek_version,
        meta_key_provider=meta_key_provider,
    )


def _resolve_envelope_root_key(
    *,
    master_key: str,
    dek_version: int,
    meta_key_provider: Optional[HostedMetaKeyProvider] = None,
) -> bytes:
    provider = meta_key_provider or build_hosted_meta_key_provider(master_key=master_key)
    if provider.uses_external_kms:
        raise HostedApiError("External hosted KMS tokens require wrapped root-key envelope metadata.")
    if provider.uses_explicit_keyring:
        secret = provider.keyring.get(int(dek_version))
        if secret is None:
            raise HostedApiError(f"Hosted Meta key version {dek_version} is not available in the configured keyring.")
        return hashlib.sha256(secret.encode("utf-8")).digest()
    return hashlib.sha256(master_key.encode("utf-8")).digest()


def _generate_external_kms_wrapped_root_key(
    *,
    provider: HostedMetaKeyProvider,
    key_reference: str,
    account_id: str,
    dek_version: int,
) -> tuple[bytes, bytes]:
    client = provider.kms_client
    if client is None:
        raise HostedApiError("External hosted KMS client is not configured.")
    context = {
        "account_id": account_id,
        "dek_version": int(dek_version),
        "provider_reference": provider.provider_reference,
    }
    generate_data_key = getattr(client, "generate_data_key", None)
    if callable(generate_data_key):
        result = generate_data_key(key_reference=key_reference, context=context, length=32)
        if not isinstance(result, Mapping):
            raise HostedApiError("External hosted KMS generate_data_key returned an invalid result.")
        plaintext = bytes(result.get("plaintext") or b"")
        ciphertext = bytes(result.get("ciphertext") or b"")
        if len(plaintext) != 32 or not ciphertext:
            raise HostedApiError("External hosted KMS generate_data_key returned incomplete key material.")
        return plaintext, ciphertext
    wrap_key = getattr(client, "wrap_key", None)
    if callable(wrap_key):
        plaintext = secrets.token_bytes(32)
        ciphertext = wrap_key(key_reference=key_reference, plaintext=plaintext, context=context)
        ciphertext_bytes = bytes(ciphertext or b"")
        if not ciphertext_bytes:
            raise HostedApiError("External hosted KMS wrap_key returned an empty ciphertext.")
        return plaintext, ciphertext_bytes
    raise HostedApiError("External hosted KMS client must provide generate_data_key() or wrap_key().")


def _decrypt_external_kms_wrapped_root_key(
    *,
    provider: HostedMetaKeyProvider,
    key_reference: str,
    wrapped_root_key: bytes,
    account_id: str,
    dek_version: int,
) -> bytes:
    client = provider.kms_client
    if client is None:
        raise HostedApiError("External hosted KMS client is not configured.")
    context = {
        "account_id": account_id,
        "dek_version": int(dek_version),
        "provider_reference": provider.provider_reference,
    }
    decrypt_data_key = getattr(client, "decrypt_data_key", None)
    if callable(decrypt_data_key):
        plaintext = decrypt_data_key(key_reference=key_reference, ciphertext=wrapped_root_key, context=context)
        plaintext_bytes = bytes(plaintext or b"")
        if len(plaintext_bytes) != 32:
            raise HostedApiError("External hosted KMS decrypt_data_key returned invalid key material.")
        return plaintext_bytes
    unwrap_key = getattr(client, "unwrap_key", None)
    if callable(unwrap_key):
        plaintext = unwrap_key(key_reference=key_reference, ciphertext=wrapped_root_key, context=context)
        plaintext_bytes = bytes(plaintext or b"")
        if len(plaintext_bytes) != 32:
            raise HostedApiError("External hosted KMS unwrap_key returned invalid key material.")
        return plaintext_bytes
    raise HostedApiError("External hosted KMS client must provide decrypt_data_key() or unwrap_key().")


def _aad(*, account_id: str, dek_version: int) -> bytes:
    return f"{account_id}:{dek_version}".encode("utf-8")


def _keystream(*, enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks: list[bytes] = []
    counter = 0
    while sum(len(block) for block in blocks) < length:
        counter_bytes = counter.to_bytes(4, "big")
        blocks.append(hmac.new(enc_key, nonce + counter_bytes, hashlib.sha256).digest())
        counter += 1
    return b"".join(blocks)[:length]


def _xor_bytes(left: bytes, right: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(left, right))


def _hash_password(password: str, *, salt: bytes) -> str:
    derived = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${derived.hex()}"


def _verify_password(password: str, *, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_hex, digest_hex = encoded.split("$", 3)
    except ValueError as error:
        raise HostedApiError("Stored password hash is invalid.") from error
    if algorithm != "pbkdf2_sha256":
        raise HostedApiError("Unsupported password hash algorithm.")
    derived = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        bytes.fromhex(salt_hex),
        int(iterations),
    )
    return secrets.compare_digest(derived.hex(), digest_hex)


def _resolve_session_token(*, authorization: Optional[str], session_token: Optional[str]) -> str:
    token = _resolve_session_token_or_none(authorization=authorization, session_token=session_token)
    if token is None:
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return token


def _resolve_session_token_or_none(*, authorization: Optional[str], session_token: Optional[str]) -> Optional[str]:
    if authorization and authorization.startswith("Bearer "):
        token = authorization.split(" ", 1)[1].strip()
        return token or None
    stripped = (session_token or "").strip()
    return stripped or None


def _extract_bearer_token(authorization: Optional[str]) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return token


def _set_hosted_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=_HOSTED_SESSION_COOKIE,
        value=token,
        httponly=True,
        samesite="lax",
        secure=False,
        max_age=_HOSTED_SESSION_COOKIE_MAX_AGE_SECONDS,
        path="/",
    )


def _clear_hosted_session_cookie(response: Response) -> None:
    response.delete_cookie(key=_HOSTED_SESSION_COOKIE, path="/")


def _hosted_ui_styles() -> str:
    return """
    body { font-family: -apple-system, BlinkMacSystemFont, sans-serif; margin: 0; background: #101418; color: #eef2f7; }
    a { color: #8fd3ff; }
    .shell { max-width: 1180px; margin: 0 auto; padding: 24px; }
    .bar { display: flex; justify-content: space-between; align-items: center; gap: 16px; margin-bottom: 24px; }
    .title { font-size: 28px; font-weight: 700; }
    .muted { color: #9dafc3; }
    .grid { display: grid; gap: 16px; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); }
    .card { background: #182028; border: 1px solid #273240; border-radius: 12px; padding: 16px; }
    .card h2, .card h3 { margin-top: 0; }
    label { display: block; margin: 12px 0 6px; font-size: 14px; color: #c8d5e3; }
    input, textarea, select, button { width: 100%; box-sizing: border-box; border-radius: 8px; border: 1px solid #3b4a5d; background: #0f151b; color: #eef2f7; padding: 10px 12px; }
    textarea { min-height: 92px; resize: vertical; }
    button { cursor: pointer; background: #285a9f; border-color: #285a9f; font-weight: 600; }
    button.secondary { background: #182028; border-color: #4d6077; }
    button.inline { width: auto; }
    .row { display: flex; gap: 8px; flex-wrap: wrap; }
    .row > * { flex: 1 1 180px; }
    .status { padding: 10px 12px; border-radius: 8px; background: #10253e; color: #c9e6ff; white-space: pre-wrap; }
    .status.error { background: #3b1820; color: #ffd1d8; }
    .list { margin: 0; padding-left: 18px; }
    .pill { display: inline-block; padding: 2px 8px; border-radius: 999px; background: #223246; color: #c9def8; font-size: 12px; margin-right: 6px; }
    .mono { font-family: ui-monospace, SFMono-Regular, monospace; }
    .empty { color: #7f90a4; font-style: italic; }
    .toolbar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
    .media-checklist { display: grid; gap: 8px; }
    .media-item { border: 1px solid #2a3644; border-radius: 10px; padding: 10px; }
    .media-item label { margin: 0; display: flex; gap: 8px; align-items: flex-start; }
    .full { grid-column: 1 / -1; }
    .two-up { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
    """


def _hosted_login_shell() -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Post Relay Hosted Login</title>
  <style>{_hosted_ui_styles()}</style>
</head>
<body>
  <main class="shell">
    <div class="bar">
      <div>
        <div class="title">Post Relay Hosted</div>
        <div class="muted">Cookie-backed browser shell for the hosted PRD 11 workflow.</div>
      </div>
    </div>
    <div class="grid">
      <section class="card">
        <h2>Sign Up</h2>
        <label for="signup-email">Email</label>
        <input id="signup-email" type="email" autocomplete="email" />
        <label for="signup-password">Password</label>
        <input id="signup-password" type="password" autocomplete="new-password" />
        <button id="signup-button">Create Account</button>
      </section>
      <section class="card">
        <h2>Log In</h2>
        <label for="login-email">Email</label>
        <input id="login-email" type="email" autocomplete="email" />
        <label for="login-password">Password</label>
        <input id="login-password" type="password" autocomplete="current-password" />
        <button id="login-button">Log In</button>
      </section>
      <section class="card full">
        <h2>Status</h2>
        <div id="status" class="status">Ready.</div>
      </section>
    </div>
  </main>
  <script>
    const statusNode = document.getElementById("status");
    function setStatus(message, isError = false) {{
      statusNode.textContent = message;
      statusNode.className = isError ? "status error" : "status";
    }}
    async function submitJson(path, payload) {{
      const response = await fetch(path, {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify(payload),
      }});
      const data = await response.json().catch(() => ({{ detail: "Invalid server response." }}));
      if (!response.ok) {{
        throw new Error(data.detail || `Request failed with status ${{response.status}}.`);
      }}
      return data;
    }}
    async function handleSignup() {{
      try {{
        setStatus("Creating account...");
        await submitJson("/api/accounts/signup", {{
          email: document.getElementById("signup-email").value,
          password: document.getElementById("signup-password").value,
        }});
        window.location.href = "/app";
      }} catch (error) {{
        setStatus(error.message, true);
      }}
    }}
    async function handleLogin() {{
      try {{
        setStatus("Logging in...");
        await submitJson("/api/accounts/login", {{
          email: document.getElementById("login-email").value,
          password: document.getElementById("login-password").value,
        }});
        window.location.href = "/app";
      }} catch (error) {{
        setStatus(error.message, true);
      }}
    }}
    document.getElementById("signup-button").addEventListener("click", handleSignup);
    document.getElementById("login-button").addEventListener("click", handleLogin);
  </script>
</body>
</html>"""


def _hosted_dashboard_shell(account: AccountRecord) -> str:
    bootstrap = json.dumps({"accountId": account.id, "email": account.email, "tier": account.tier})
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Post Relay Hosted Dashboard</title>
  <style>{_hosted_ui_styles()}</style>
</head>
<body>
  <main class="shell">
    <div class="bar">
      <div>
        <div class="title">Hosted Dashboard</div>
        <div class="muted">Signed in as <span class="mono">{escape(account.email)}</span></div>
      </div>
      <div class="toolbar">
        <a href="/app">Dashboard</a>
        <button id="logout-button" class="inline secondary">Log Out</button>
      </div>
    </div>
    <div class="grid">
      <section class="card">
        <h2>Account</h2>
        <div id="account-summary" class="status">Loading account summary...</div>
      </section>
      <section class="card">
        <h2>Worker Queue</h2>
        <div id="worker-summary" class="status">Loading worker status...</div>
      </section>
      <section class="card">
        <h2>Meta Connection</h2>
        <label for="meta-token">Access Token</label>
        <input id="meta-token" type="password" />
        <label for="meta-page-id">Page ID</label>
        <input id="meta-page-id" type="text" />
        <label for="meta-instagram-account-id">Instagram Account ID</label>
        <input id="meta-instagram-account-id" type="text" />
        <button id="meta-connect-button">Save Meta Connection</button>
        <div id="meta-connections" class="status" style="margin-top:12px;">Loading connections...</div>
      </section>
      <section class="card">
        <h2>Onboarding Goal</h2>
        <label for="goal-title">Title</label>
        <input id="goal-title" type="text" />
        <label for="goal-statement">Goal Statement</label>
        <textarea id="goal-statement"></textarea>
        <label for="goal-audience">Target Audience</label>
        <input id="goal-audience" type="text" />
        <label for="goal-pillars">Content Pillars (comma-separated)</label>
        <input id="goal-pillars" type="text" />
        <label for="goal-cadence">Desired Cadence</label>
        <input id="goal-cadence" type="text" />
        <button id="goal-save-button">Save Goal</button>
      </section>
      <section class="card full">
        <h2>Uploads</h2>
        <label for="upload-files">Select Images or Videos</label>
        <input id="upload-files" type="file" multiple />
        <button id="upload-button">Upload Media</button>
        <div id="media-assets" class="media-checklist" style="margin-top:12px;"></div>
      </section>
      <section class="card">
        <h2>Create Draft</h2>
        <label for="draft-post-type">Post Type</label>
        <select id="draft-post-type">
          <option value="carousel">carousel</option>
          <option value="single_image">single_image</option>
          <option value="reel">reel</option>
        </select>
        <label for="draft-caption">Caption</label>
        <textarea id="draft-caption"></textarea>
        <button id="create-draft-button">Create Draft From Selected Uploads</button>
      </section>
      <section class="card full">
        <h2>Drafts</h2>
        <div id="drafts-list" class="status">Loading drafts...</div>
      </section>
    </div>
    <section class="card" style="margin-top:16px;">
      <h2>Status</h2>
      <div id="status" class="status">Ready.</div>
    </section>
  </main>
  <script>
    window.POST_RELAY_BOOTSTRAP = {bootstrap};
    const statusNode = document.getElementById("status");
    function setStatus(message, isError = false) {{
      statusNode.textContent = message;
      statusNode.className = isError ? "status error" : "status";
    }}
    async function apiFetch(path, options = {{}}) {{
      const response = await fetch(path, {{
        headers: {{ "Content-Type": "application/json", ...(options.headers || {{}}) }},
        ...options,
      }});
      const data = await response.json().catch(() => ({{ detail: "Invalid server response." }}));
      if (!response.ok) {{
        throw new Error(data.detail || `Request failed with status ${{response.status}}.`);
      }}
      return data;
    }}
    function bytesLabel(value) {{
      if (!value) return "0 B";
      const units = ["B", "KB", "MB", "GB"];
      let size = value;
      let unitIndex = 0;
      while (size >= 1024 && unitIndex < units.length - 1) {{
        size /= 1024;
        unitIndex += 1;
      }}
      return `${{size.toFixed(size >= 10 || unitIndex === 0 ? 0 : 1)}} ${{units[unitIndex]}}`;
    }}
    async function readFileAsBase64(file) {{
      return new Promise((resolve, reject) => {{
        const reader = new FileReader();
        reader.onload = () => {{
          const result = String(reader.result || "");
          const parts = result.split(",", 2);
          resolve(parts.length === 2 ? parts[1] : result);
        }};
        reader.onerror = () => reject(new Error(`Failed to read ${{file.name}}.`));
        reader.readAsDataURL(file);
      }});
    }}
    function selectedAssetIds() {{
      return Array.from(document.querySelectorAll("input[data-asset-id]:checked")).map((node) => node.dataset.assetId);
    }}
    function renderAccount(account) {{
      document.getElementById("account-summary").textContent =
        `Tier: ${{account.tier}}\\nDrafts: ${{account.hosted_draft_count}}\\nStorage: ${{bytesLabel(account.storage_bytes_used)}} / ${{bytesLabel(account.storage_bytes_limit)}}\\nMeta connections: ${{account.meta_connection_count}} / ${{account.meta_connection_limit}}\\nTrial ends: ${{account.trial_ends_at || "n/a"}}`;
    }}
    function renderMetaConnections(payload) {{
      const items = payload.items || [];
      document.getElementById("meta-connections").innerHTML = items.length
        ? `<ul class="list">${{items.map((item) => `<li><span class="mono">${{item.instagram_account_id}}</span> · page ${{item.page_id}} · ${{item.status}}</li>`).join("")}}</ul>`
        : '<div class="empty">No Meta connection saved yet.</div>';
    }}
    function renderMediaAssets(payload) {{
      const container = document.getElementById("media-assets");
      const items = payload.items || [];
      if (!items.length) {{
        container.innerHTML = '<div class="empty">No uploads yet.</div>';
        return;
      }}
      container.innerHTML = items.map((item) => `
        <div class="media-item">
          <label>
            <input type="checkbox" data-asset-id="${{item.asset_id}}">
            <span>
              <strong>${{item.filename}}</strong><br>
              <span class="muted">${{item.media_type}} · ${{bytesLabel(item.byte_size)}} · status ${{item.status}}</span>
            </span>
          </label>
        </div>
      `).join("");
    }}
    function renderDrafts(payload) {{
      const items = payload.items || [];
      document.getElementById("drafts-list").innerHTML = items.length
        ? `<ul class="list">${{items.map((item) => `<li><a href="/app/drafts/${{item.draft_id}}">Draft ${{item.draft_id}}</a> · ${{item.post_type}} · ${{item.status}} · ${{item.media.length}} assets</li>`).join("")}}</ul>`
        : '<div class="empty">No drafts yet.</div>';
    }}
    function renderWorkerStatus(payload) {{
      document.getElementById("worker-summary").textContent =
        `Queued attempts: ${{payload.queued_attempt_count}}\\nLatest queued draft: ${{payload.latest_queued_draft_id || "n/a"}}\\nLatest run: ${{payload.latest_worker_run_status || "n/a"}}`;
    }}
    async function refreshDashboard() {{
      const [account, meta, media, drafts, worker] = await Promise.all([
        apiFetch("/api/account/me"),
        apiFetch("/api/meta/connections"),
        apiFetch("/api/media/assets"),
        apiFetch("/api/drafts"),
        apiFetch("/api/worker/publish/status"),
      ]);
      renderAccount(account);
      renderMetaConnections(meta);
      renderMediaAssets(media);
      renderDrafts(drafts);
      renderWorkerStatus(worker);
      try {{
        const goal = await apiFetch("/api/onboarding/goal");
        document.getElementById("goal-title").value = goal.title || "";
        document.getElementById("goal-statement").value = goal.goal_statement || "";
        document.getElementById("goal-audience").value = goal.target_audience || "";
        document.getElementById("goal-pillars").value = (goal.content_pillars || []).join(", ");
        document.getElementById("goal-cadence").value = goal.desired_cadence || "";
      }} catch (_error) {{
      }}
    }}
    async function handleLogout() {{
      await apiFetch("/api/accounts/logout", {{ method: "POST" }});
      window.location.href = "/app/login";
    }}
    async function handleMetaConnect() {{
      try {{
        setStatus("Saving Meta connection...");
        await apiFetch("/api/connect/meta", {{
          method: "POST",
          body: JSON.stringify({{
            access_token: document.getElementById("meta-token").value,
            page_id: document.getElementById("meta-page-id").value,
            instagram_account_id: document.getElementById("meta-instagram-account-id").value,
          }}),
        }});
        document.getElementById("meta-token").value = "";
        await refreshDashboard();
        setStatus("Meta connection saved.");
      }} catch (error) {{
        setStatus(error.message, true);
      }}
    }}
    async function handleSaveGoal() {{
      try {{
        setStatus("Saving onboarding goal...");
        await apiFetch("/api/onboarding/goal", {{
          method: "PUT",
          body: JSON.stringify({{
            title: document.getElementById("goal-title").value,
            goal_statement: document.getElementById("goal-statement").value,
            target_audience: document.getElementById("goal-audience").value || null,
            content_pillars: document.getElementById("goal-pillars").value.split(",").map((item) => item.trim()).filter(Boolean),
            desired_cadence: document.getElementById("goal-cadence").value || null,
            success_metrics: [],
            strategy_notes: null,
            constraints: [],
            reviewed_by: "hosted-web-shell",
          }}),
        }});
        setStatus("Onboarding goal saved.");
      }} catch (error) {{
        setStatus(error.message, true);
      }}
    }}
    async function handleUpload() {{
      try {{
        const files = Array.from(document.getElementById("upload-files").files || []);
        if (!files.length) {{
          throw new Error("Select at least one file to upload.");
        }}
        setStatus(`Uploading ${{files.length}} file(s)...`);
        const items = [];
        for (const file of files) {{
          items.push({{
            filename: file.name,
            content_base64: await readFileAsBase64(file),
            content_type: file.type || null,
          }});
        }}
        await apiFetch("/api/media/uploads", {{
          method: "POST",
          body: JSON.stringify({{ items }}),
        }});
        document.getElementById("upload-files").value = "";
        await refreshDashboard();
        setStatus("Upload complete.");
      }} catch (error) {{
        setStatus(error.message, true);
      }}
    }}
    async function handleCreateDraft() {{
      try {{
        const assetIds = selectedAssetIds();
        if (!assetIds.length) {{
          throw new Error("Select at least one uploaded asset first.");
        }}
        setStatus("Creating draft...");
        const draft = await apiFetch("/api/drafts", {{
          method: "POST",
          body: JSON.stringify({{
            media_asset_ids: assetIds,
            post_type: document.getElementById("draft-post-type").value,
            caption: document.getElementById("draft-caption").value || null,
          }}),
        }});
        await refreshDashboard();
        setStatus(`Draft created: ${{draft.draft_id}}`);
        window.location.href = `/app/drafts/${{draft.draft_id}}`;
      }} catch (error) {{
        setStatus(error.message, true);
      }}
    }}
    document.getElementById("logout-button").addEventListener("click", handleLogout);
    document.getElementById("meta-connect-button").addEventListener("click", handleMetaConnect);
    document.getElementById("goal-save-button").addEventListener("click", handleSaveGoal);
    document.getElementById("upload-button").addEventListener("click", handleUpload);
    document.getElementById("create-draft-button").addEventListener("click", handleCreateDraft);
    refreshDashboard().catch((error) => setStatus(error.message, true));
  </script>
</body>
</html>"""


def _hosted_draft_shell(account: AccountRecord, *, draft_id: str) -> str:
    bootstrap = json.dumps({"accountId": account.id, "email": account.email, "draftId": draft_id})
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Post Relay Hosted Draft {escape(draft_id)}</title>
  <style>{_hosted_ui_styles()}</style>
</head>
<body>
  <main class="shell">
    <div class="bar">
      <div>
        <div class="title">Hosted Draft <span class="mono">{escape(draft_id)}</span></div>
        <div class="muted">Signed in as <span class="mono">{escape(account.email)}</span></div>
      </div>
      <div class="toolbar">
        <a href="/app">Dashboard</a>
        <button id="logout-button" class="inline secondary">Log Out</button>
      </div>
    </div>
    <div class="grid">
      <section class="card">
        <h2>Draft State</h2>
        <div id="draft-summary" class="status">Loading draft...</div>
      </section>
      <section class="card">
        <h2>Edit Draft</h2>
        <label for="draft-post-type">Post Type</label>
        <select id="draft-post-type">
          <option value="carousel">carousel</option>
          <option value="single_image">single_image</option>
          <option value="reel">reel</option>
        </select>
        <label for="draft-caption">Caption</label>
        <textarea id="draft-caption"></textarea>
        <button id="save-draft-button">Save Draft</button>
      </section>
      <section class="card">
        <h2>Workflow Actions</h2>
        <button id="submit-review-button">Submit Review</button>
        <button id="approve-content-button">Approve Content</button>
        <label for="schedule-at">Schedule For</label>
        <input id="schedule-at" type="text" placeholder="2026-06-01T09:30:00-07:00">
        <button id="schedule-button">Schedule</button>
        <button id="approve-publish-button">Approve Publish</button>
        <button id="queue-publish-button">Queue Publish</button>
        <button id="execute-publish-button">Queue + Execute Publish</button>
      </section>
      <section class="card full">
        <h2>Media</h2>
        <div id="media-list" class="status">Loading media...</div>
      </section>
      <section class="card full">
        <h2>Publish Attempts</h2>
        <div id="attempts-list" class="status">Loading publish attempts...</div>
      </section>
    </div>
    <section class="card" style="margin-top:16px;">
      <h2>Status</h2>
      <div id="status" class="status">Ready.</div>
    </section>
  </main>
  <script>
    window.POST_RELAY_BOOTSTRAP = {bootstrap};
    const statusNode = document.getElementById("status");
    function setStatus(message, isError = false) {{
      statusNode.textContent = message;
      statusNode.className = isError ? "status error" : "status";
    }}
    async function apiFetch(path, options = {{}}) {{
      const response = await fetch(path, {{
        headers: {{ "Content-Type": "application/json", ...(options.headers || {{}}) }},
        ...options,
      }});
      const data = await response.json().catch(() => ({{ detail: "Invalid server response." }}));
      if (!response.ok) {{
        throw new Error(data.detail || `Request failed with status ${{response.status}}.`);
      }}
      return data;
    }}
    function renderDraft(draft) {{
      document.getElementById("draft-summary").textContent =
        `Status: ${{draft.status}}\\nPost type: ${{draft.post_type}}\\nScheduled: ${{draft.scheduled_for || "n/a"}}\\nApprovals: ${{(draft.active_approvals || []).map((item) => item.approval_type).join(", ") || "none"}}`;
      document.getElementById("draft-caption").value = draft.caption || "";
      document.getElementById("draft-post-type").value = draft.post_type;
      const media = draft.media || [];
      document.getElementById("media-list").innerHTML = media.length
        ? `<ul class="list">${{media.map((item) => `<li><span class="mono">${{item.filename}}</span> · ${{item.media_type}} · <a href="${{item.download_url}}" target="_blank" rel="noreferrer">signed URL</a></li>`).join("")}}</ul>`
        : '<div class="empty">No media attached.</div>';
    }}
    function renderAttempts(payload) {{
      const items = payload.items || [];
      document.getElementById("attempts-list").innerHTML = items.length
        ? `<ul class="list">${{items.map((item) => `<li>${{item.status}} · ${{item.created_at}} · ${{item.status_message || ""}}</li>`).join("")}}</ul>`
        : '<div class="empty">No publish attempts yet.</div>';
    }}
    async function refreshDraft() {{
      const draftId = window.POST_RELAY_BOOTSTRAP.draftId;
      const [draft, attempts] = await Promise.all([
        apiFetch(`/api/drafts/${{draftId}}`),
        apiFetch(`/api/drafts/${{draftId}}/publish-attempts`),
      ]);
      renderDraft(draft);
      renderAttempts(attempts);
    }}
    async function postAction(path, payload = {{}}) {{
      const body = Object.keys(payload).length ? JSON.stringify(payload) : undefined;
      return apiFetch(path, {{ method: "POST", body }});
    }}
    async function handleLogout() {{
      await postAction("/api/accounts/logout");
      window.location.href = "/app/login";
    }}
    async function handleSaveDraft() {{
      try {{
        const draftId = window.POST_RELAY_BOOTSTRAP.draftId;
        setStatus("Saving draft...");
        await apiFetch(`/api/drafts/${{draftId}}`, {{
          method: "PATCH",
          body: JSON.stringify({{
            caption: document.getElementById("draft-caption").value || null,
            post_type: document.getElementById("draft-post-type").value,
          }}),
        }});
        await refreshDraft();
        setStatus("Draft updated.");
      }} catch (error) {{
        setStatus(error.message, true);
      }}
    }}
    async function handleSimpleAction(path, successMessage, payload = {{ approved_by: "hosted-web-shell" }}) {{
      try {{
        setStatus(successMessage + "...");
        await postAction(path, payload);
        await refreshDraft();
        setStatus(successMessage + ".");
      }} catch (error) {{
        setStatus(error.message, true);
      }}
    }}
    document.getElementById("logout-button").addEventListener("click", handleLogout);
    document.getElementById("save-draft-button").addEventListener("click", handleSaveDraft);
    document.getElementById("submit-review-button").addEventListener("click", () =>
      handleSimpleAction(`/api/drafts/${{window.POST_RELAY_BOOTSTRAP.draftId}}/submit-review`, "Review submitted", {{ approved_by: "hosted-web-shell" }})
    );
    document.getElementById("approve-content-button").addEventListener("click", () =>
      handleSimpleAction(`/api/drafts/${{window.POST_RELAY_BOOTSTRAP.draftId}}/approve-content`, "Content approved")
    );
    document.getElementById("schedule-button").addEventListener("click", () =>
      handleSimpleAction(
        `/api/drafts/${{window.POST_RELAY_BOOTSTRAP.draftId}}/schedule`,
        "Draft scheduled",
        {{ scheduled_for: document.getElementById("schedule-at").value }}
      )
    );
    document.getElementById("approve-publish-button").addEventListener("click", () =>
      handleSimpleAction(`/api/drafts/${{window.POST_RELAY_BOOTSTRAP.draftId}}/approve-publish`, "Publish approved")
    );
    document.getElementById("queue-publish-button").addEventListener("click", () =>
      handleSimpleAction(`/api/drafts/${{window.POST_RELAY_BOOTSTRAP.draftId}}/publish`, "Publish attempt queued", {{ execute: false }})
    );
    document.getElementById("execute-publish-button").addEventListener("click", () =>
      handleSimpleAction(`/api/drafts/${{window.POST_RELAY_BOOTSTRAP.draftId}}/publish`, "Publish attempt executed", {{ execute: true }})
    );
    refreshDraft().catch((error) => setStatus(error.message, true));
  </script>
</body>
</html>"""


def verify_stripe_signature(payload: bytes, *, signature: Optional[str], webhook_secret: str) -> None:
    if not signature:
        raise HostedApiError("Missing Stripe-Signature header.")
    parsed = _parse_stripe_signature(signature)
    signed_payload = f"{parsed['t']}.{payload.decode('utf-8')}".encode("utf-8")
    expected = hmac.new(webhook_secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    if not secrets.compare_digest(parsed["v1"], expected):
        raise HostedApiError("Stripe webhook signature verification failed.")


def build_stripe_signature_header(payload: bytes, *, webhook_secret: str, timestamp: int) -> str:
    signed_payload = f"{timestamp}.{payload.decode('utf-8')}".encode("utf-8")
    digest = hmac.new(webhook_secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def _parse_stripe_signature(signature: str) -> dict[str, str]:
    parts = {}
    for piece in signature.split(","):
        if "=" not in piece:
            continue
        key, value = piece.split("=", 1)
        parts[key.strip()] = value.strip()
    if "t" not in parts or "v1" not in parts:
        raise HostedApiError("Stripe-Signature header is malformed.")
    return {"t": parts["t"], "v1": parts["v1"]}


def _account_from_row(row) -> AccountRecord:
    return AccountRecord(
        id=str(row[0]),
        email=str(row[1]),
        tier=str(row[2]),
        stripe_customer_id=row[3],
        trial_ends_at=row[4],
        email_verified_at=row[5],
        created_at=str(row[6]),
        updated_at=str(row[7]),
    )


def _session_from_row(row) -> AccountSessionRecord:
    return AccountSessionRecord(
        token=str(row[0]),
        account_id=str(row[1]),
        created_at=str(row[2]),
        last_used_at=str(row[3]),
        expires_at=row[4],
        revoked_at=row[5],
    )


def _account_email_verification_token_from_row(row) -> AccountEmailVerificationTokenRecord:
    return AccountEmailVerificationTokenRecord(
        token=str(row[0]),
        account_id=str(row[1]),
        email=str(row[2]),
        created_at=str(row[3]),
        expires_at=str(row[4]),
        verified_at=row[5],
        superseded_at=row[6],
    )


def _account_meta_oauth_state_from_row(row) -> AccountMetaOAuthStateRecord:
    return AccountMetaOAuthStateRecord(
        state=str(row[0]),
        account_id=str(row[1]),
        redirect_uri=str(row[2]),
        created_at=str(row[3]),
        expires_at=str(row[4]),
        consumed_at=row[5],
    )


def _hosted_outbound_email_from_row(row) -> HostedOutboundEmailRecord:
    return HostedOutboundEmailRecord(
        id=str(row[0]),
        account_id=str(row[1]),
        template_key=str(row[2]),
        provider=str(row[3]),
        recipient_email=str(row[4]),
        from_address=row[5],
        reply_to=row[6],
        subject=str(row[7]),
        text_body=str(row[8]),
        html_body=row[9],
        metadata={} if row[10] is None else json.loads(str(row[10])),
        status=str(row[11]),
        provider_message_id=row[12],
        status_detail=row[13],
        created_at=str(row[14]),
        queued_at=str(row[15]),
        attempted_at=row[16],
        delivered_at=row[17],
        failed_at=row[18],
    )


def _meta_connection_from_row(row) -> MetaConnectionRecord:
    return MetaConnectionRecord(
        id=str(row[0]),
        account_id=str(row[1]),
        encrypted_token=bytes(row[2]),
        encryption_dek_version=int(row[3]),
        encryption_algorithm=str(row[4]),
        encryption_provider_mode=str(row[5]),
        encryption_key_reference=row[6],
        page_id=str(row[7]),
        instagram_account_id=str(row[8]),
        connected_at=str(row[9]),
        updated_at=str(row[10]),
        status=str(row[11]),
    )


def _hosted_media_asset_from_row(row) -> HostedMediaAssetRecord:
    return HostedMediaAssetRecord(
        id=str(row[0]),
        account_id=str(row[1]),
        original_filename=str(row[2]),
        storage_provider=str(row[3]),
        stored_path=str(row[4]),
        media_type=str(row[5]),
        content_type=row[6],
        byte_size=int(row[7]),
        sha256=str(row[8]),
        width=None if row[9] is None else int(row[9]),
        height=None if row[10] is None else int(row[10]),
        duration_ms=None if row[11] is None else int(row[11]),
        status=str(row[12]),
        created_at=str(row[13]),
        deleted_at=row[14],
    )


def _hosted_draft_from_row(row) -> HostedDraftRecord:
    return HostedDraftRecord(
        id=str(row[0]),
        account_id=str(row[1]),
        post_type=str(row[2]),
        caption=row[3],
        status=str(row[4]),
        scheduled_for=row[5],
        created_at=str(row[6]),
        updated_at=str(row[7]),
    )


def _hosted_publish_attempt_from_row(row) -> HostedPublishAttemptRecord:
    return HostedPublishAttemptRecord(
        id=str(row[0]),
        draft_id=str(row[1]),
        account_id=str(row[2]),
        meta_connection_id=str(row[3]),
        instagram_account_id=str(row[4]),
        post_type=str(row[5]),
        caption=row[6],
        media_urls=list(json.loads(row[7] or "[]")),
        status=str(row[8]),
        status_message=row[9],
        published_media_id=row[10],
        published_url=row[11],
        claim_worker_id=row[12],
        claimed_at=row[13],
        claim_expires_at=row[14],
        created_at=str(row[15]),
        updated_at=str(row[16]),
    )


def _hosted_draft_approval_from_row(row) -> HostedDraftApprovalRecord:
    return HostedDraftApprovalRecord(
        id=int(row[0]),
        draft_id=str(row[1]),
        account_id=str(row[2]),
        approval_type=str(row[3]),
        approved_by=row[4],
        approved_at=str(row[5]),
        notes=row[6],
        invalidated_at=row[7],
        invalidation_reason=row[8],
    )


def _billing_subscription_from_row(row) -> BillingSubscriptionRecord:
    return BillingSubscriptionRecord(
        account_id=str(row[0]),
        stripe_customer_id=str(row[1]),
        stripe_subscription_id=row[2],
        tier=str(row[3]),
        status=str(row[4]),
        current_period_end=row[5],
        cancel_at_period_end=bool(row[6]),
        payment_grace_ends_at=row[7],
        last_event_id=row[8],
        updated_at=str(row[9]),
    )


def _account_deletion_from_row(row) -> AccountDeletionRecord:
    return AccountDeletionRecord(
        account_id=str(row[0]),
        requested_at=str(row[1]),
        scheduled_purge_at=str(row[2]),
        canceled_at=row[3],
        purged_at=row[4],
    )


def _hosted_meta_key_version_from_row(row) -> HostedMetaKeyVersionRecord:
    return HostedMetaKeyVersionRecord(
        dek_version=int(row[0]),
        status=str(row[1]),
        activated_at=str(row[2]),
        retired_at=row[3],
        rotation_note=row[4],
    )


def _hosted_meta_key_rotation_from_row(row) -> HostedMetaKeyRotationRecord:
    return HostedMetaKeyRotationRecord(
        id=int(row[0]),
        account_id=str(row[1]),
        previous_dek_version=int(row[2]),
        target_dek_version=int(row[3]),
        rotated_connection_count=int(row[4]),
        requested_at=str(row[5]),
        note=row[6],
    )


def _hosted_worker_run_from_row(row) -> HostedWorkerRunRecord:
    return HostedWorkerRunRecord(
        id=int(row[0]),
        account_id=row[1],
        draft_id=row[2],
        publish_attempt_id=row[3],
        status=str(row[4]),
        detail=str(row[5]),
        started_at=str(row[6]),
        finished_at=str(row[7]),
    )


def _hosted_onboarding_profile_from_row(row) -> HostedOnboardingProfileRecord:
    return HostedOnboardingProfileRecord(
        account_id=str(row[0]),
        title=str(row[1]),
        goal_statement=str(row[2]),
        target_audience=row[3],
        content_pillars=_json_string_list(row[4]),
        desired_cadence=row[5],
        success_metrics=_json_string_list(row[6]),
        strategy_notes=row[7],
        constraints=_json_string_list(row[8]),
        reviewed_by=row[9],
        updated_at=str(row[10]),
    )


def _serialize_hosted_asset(request: Request, asset: HostedMediaAssetRecord, *, master_key: str) -> dict:
    return {
        "asset_id": asset.id,
        "filename": asset.original_filename,
        "storage_provider": asset.storage_provider,
        "media_type": asset.media_type,
        "content_type": asset.content_type,
        "byte_size": asset.byte_size,
        "width": asset.width,
        "height": asset.height,
        "status": asset.status,
        "sha256": asset.sha256,
        "download_url": build_hosted_asset_signed_url(request, asset_id=asset.id, master_key=master_key),
        "created_at": asset.created_at,
    }


def _serialize_hosted_draft(
    request: Request,
    draft: HostedDraftRecord,
    assets: list[HostedMediaAssetRecord],
    approvals: list[HostedDraftApprovalRecord],
    *,
    master_key: str,
) -> dict:
    return {
        "draft_id": draft.id,
        "post_type": draft.post_type,
        "caption": draft.caption,
        "status": draft.status,
        "scheduled_for": draft.scheduled_for,
        "created_at": draft.created_at,
        "updated_at": draft.updated_at,
        "active_approvals": [_serialize_hosted_draft_approval(item) for item in approvals],
        "media": [
            _serialize_hosted_asset(request, asset, master_key=master_key)
            for asset in assets
        ],
    }


def _serialize_hosted_publish_attempt(attempt: HostedPublishAttemptRecord) -> dict:
    return {
        "publish_attempt_id": attempt.id,
        "draft_id": attempt.draft_id,
        "meta_connection_id": attempt.meta_connection_id,
        "instagram_account_id": attempt.instagram_account_id,
        "post_type": attempt.post_type,
        "caption": attempt.caption,
        "media_urls": attempt.media_urls,
        "status": attempt.status,
        "status_message": attempt.status_message,
        "published_media_id": attempt.published_media_id,
        "published_url": attempt.published_url,
        "claim_worker_id": attempt.claim_worker_id,
        "claimed_at": attempt.claimed_at,
        "claim_expires_at": attempt.claim_expires_at,
        "created_at": attempt.created_at,
        "updated_at": attempt.updated_at,
    }


def _serialize_hosted_outbound_email_summary(message: HostedOutboundEmailRecord) -> dict[str, Any]:
    return {
        "email_id": message.id,
        "delivery_mode": message.provider,
        "status": message.status,
        "provider_message_id": message.provider_message_id,
        "status_detail": message.status_detail,
        "queued_at": message.queued_at,
        "delivered_at": message.delivered_at,
        "failed_at": message.failed_at,
    }


def _serialize_hosted_outbound_email(message: HostedOutboundEmailRecord) -> dict[str, Any]:
    return {
        "email_id": message.id,
        "template_key": message.template_key,
        "provider": message.provider,
        "recipient_email": message.recipient_email,
        "from_address": message.from_address,
        "reply_to": message.reply_to,
        "subject": message.subject,
        "text_body": message.text_body,
        "html_body": message.html_body,
        "metadata": message.metadata,
        "status": message.status,
        "provider_message_id": message.provider_message_id,
        "status_detail": message.status_detail,
        "created_at": message.created_at,
        "queued_at": message.queued_at,
        "attempted_at": message.attempted_at,
        "delivered_at": message.delivered_at,
        "failed_at": message.failed_at,
    }


def _serialize_hosted_worker_result(result: HostedWorkerRunResult) -> dict[str, Any]:
    return {
        "processed_attempt_id": result.processed_attempt_id,
        "status": result.status,
        "detail": result.detail,
    }


def _serialize_hosted_worker_run(run: HostedWorkerRunRecord) -> dict[str, Any]:
    return {
        "worker_run_id": run.id,
        "draft_id": run.draft_id,
        "publish_attempt_id": run.publish_attempt_id,
        "status": run.status,
        "detail": run.detail,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
    }


def _serialize_hosted_worker_batch_result(result: HostedWorkerBatchResult) -> dict[str, Any]:
    return {
        "requested_max_attempts": result.requested_max_attempts,
        "processed_count": result.processed_count,
        "results": [_serialize_hosted_worker_result(item) for item in result.results],
    }


def _serialize_hosted_background_worker_runtime(runtime: HostedBackgroundWorkerRuntimeRecord) -> dict[str, Any]:
    return {
        "enabled": runtime.enabled,
        "running": runtime.running,
        "thread_alive": runtime.thread_alive,
        "poll_interval_seconds": runtime.poll_interval_seconds,
        "max_attempts_per_cycle": runtime.max_attempts_per_cycle,
        "worker_id": runtime.worker_id,
        "started_at": runtime.started_at,
        "stopped_at": runtime.stopped_at,
        "last_cycle_started_at": runtime.last_cycle_started_at,
        "last_cycle_finished_at": runtime.last_cycle_finished_at,
        "last_result_status": runtime.last_result_status,
        "last_result_detail": runtime.last_result_detail,
        "last_active_result_status": runtime.last_active_result_status,
        "last_active_result_detail": runtime.last_active_result_detail,
        "last_active_finished_at": runtime.last_active_finished_at,
        "last_batch_processed_count": runtime.last_batch_processed_count,
        "total_processed_count": runtime.total_processed_count,
        "cycle_count": runtime.cycle_count,
        "idle_cycle_count": runtime.idle_cycle_count,
        "last_error": runtime.last_error,
    }


def _serialize_hosted_meta_key_version(record: HostedMetaKeyVersionRecord) -> dict[str, Any]:
    return {
        "dek_version": record.dek_version,
        "status": record.status,
        "activated_at": record.activated_at,
        "retired_at": record.retired_at,
        "rotation_note": record.rotation_note,
    }


def _serialize_hosted_meta_key_rotation(record: HostedMetaKeyRotationRecord) -> dict[str, Any]:
    return {
        "rotation_id": record.id,
        "previous_dek_version": record.previous_dek_version,
        "target_dek_version": record.target_dek_version,
        "rotated_connection_count": record.rotated_connection_count,
        "requested_at": record.requested_at,
        "note": record.note,
    }


def _serialize_billing_subscription(subscription: BillingSubscriptionRecord) -> dict[str, Any]:
    return {
        "stripe_customer_id": subscription.stripe_customer_id,
        "stripe_subscription_id": subscription.stripe_subscription_id,
        "tier": subscription.tier,
        "status": subscription.status,
        "current_period_end": subscription.current_period_end,
        "cancel_at_period_end": subscription.cancel_at_period_end,
        "payment_grace_ends_at": subscription.payment_grace_ends_at,
        "updated_at": subscription.updated_at,
    }


def _serialize_account_deletion(deletion: AccountDeletionRecord) -> dict[str, Any]:
    return {
        "requested_at": deletion.requested_at,
        "scheduled_purge_at": deletion.scheduled_purge_at,
        "canceled_at": deletion.canceled_at,
        "purged_at": deletion.purged_at,
    }


def _serialize_hosted_draft_approval(approval: HostedDraftApprovalRecord) -> dict[str, Any]:
    return {
        "approval_id": approval.id,
        "approval_type": approval.approval_type,
        "approved_by": approval.approved_by,
        "approved_at": approval.approved_at,
        "notes": approval.notes,
    }


def _serialize_hosted_onboarding_profile(profile: HostedOnboardingProfileRecord) -> dict[str, Any]:
    return {
        "title": profile.title,
        "goal_statement": profile.goal_statement,
        "target_audience": profile.target_audience,
        "content_pillars": profile.content_pillars,
        "desired_cadence": profile.desired_cadence,
        "success_metrics": profile.success_metrics,
        "strategy_notes": profile.strategy_notes,
        "constraints": profile.constraints,
        "reviewed_by": profile.reviewed_by,
        "updated_at": profile.updated_at,
    }


def _decode_upload_item(item: HostedUploadItemRequest) -> dict:
    filename = Path(item.filename.strip()).name
    if not filename:
        raise HostedApiError("Hosted upload filename must not be empty.")
    try:
        content = base64.b64decode(item.content_base64.encode("utf-8"), validate=True)
    except ValueError as error:
        raise HostedApiError(f"Hosted upload {filename} is not valid base64.") from error
    if not content:
        raise HostedApiError(f"Hosted upload {filename} must not be empty.")
    content_type = (item.content_type or "").strip() or mimetypes.guess_type(filename)[0]
    extension = Path(filename).suffix.lower()
    media_type = _media_type_for_upload(filename=filename, content_type=content_type)
    width: Optional[int] = None
    height: Optional[int] = None
    if media_type == "image":
        try:
            with Image.open(BytesIO(content)) as image:
                width, height = image.size
        except UnidentifiedImageError as error:
            raise HostedApiError(f"Hosted upload {filename} is not a supported image.") from error
    elif extension not in _SUPPORTED_VIDEO_EXTENSIONS:
        raise HostedApiError(f"Hosted upload {filename} has unsupported extension {extension}.")
    return {
        "filename": filename,
        "content": content,
        "content_type": content_type,
        "media_type": media_type,
        "width": width,
        "height": height,
        "sha256": hashlib.sha256(content).hexdigest(),
    }


def _media_type_for_upload(*, filename: str, content_type: Optional[str]) -> str:
    extension = Path(filename).suffix.lower()
    if extension in _SUPPORTED_IMAGE_EXTENSIONS:
        return "image"
    if extension in _SUPPORTED_VIDEO_EXTENSIONS:
        return "video"
    if content_type and content_type.startswith("image/"):
        return "image"
    if content_type and content_type.startswith("video/"):
        return "video"
    raise HostedApiError(f"Hosted upload {filename} is not a supported image or video.")


def _normalized_extension(*, filename: str, content_type: Optional[str], media_type: str) -> str:
    extension = Path(filename).suffix.lower()
    if extension:
        return extension
    guessed = mimetypes.guess_extension(content_type or "")
    if guessed:
        return guessed
    return ".jpg" if media_type == "image" else ".mp4"


def _draft_roles_for_assets(assets: list[HostedMediaAssetRecord], *, post_type: str) -> list[str]:
    if post_type in {"single_image", "reel"}:
        return ["lead"]
    return ["lead"] + ["support"] * max(len(assets) - 1, 0)


def _storage_limit_bytes_for_tier(tier: str) -> int:
    return _TIER_STORAGE_LIMITS_BYTES.get(tier, _TIER_STORAGE_LIMITS_BYTES["trial"])


def _publish_cap_for_tier(tier: str) -> Optional[int]:
    return _TIER_MONTHLY_PUBLISH_CAPS.get(tier, _TIER_MONTHLY_PUBLISH_CAPS["trial"])


def _meta_connection_cap_for_tier(tier: str) -> Optional[int]:
    return _TIER_META_CONNECTION_CAPS.get(tier, _TIER_META_CONNECTION_CAPS["trial"])


def _normalize_billing_tier(tier: str) -> str:
    normalized = tier.strip().lower()
    if normalized not in _TIER_MONTHLY_PUBLISH_CAPS:
        raise HostedApiError(f"Unsupported billing tier: {tier}")
    return normalized


def _stripe_timestamp_to_iso(value: Any) -> Optional[str]:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat(timespec="seconds")
    if isinstance(value, str):
        try:
            parsed = float(value)
        except ValueError as error:
            raise HostedApiError(f"Stripe timestamp must be numeric, got {value!r}") from error
        return datetime.fromtimestamp(parsed, tz=timezone.utc).isoformat(timespec="seconds")
    raise HostedApiError(f"Unsupported Stripe timestamp value: {value!r}")


def _clean_string_list(values: list[str]) -> list[str]:
    seen: list[str] = []
    for value in values:
        normalized = value.strip()
        if normalized and normalized not in seen:
            seen.append(normalized)
    return seen


def _json_string_list(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    payload = json.loads(value)
    if not isinstance(payload, list):
        return []
    result: list[str] = []
    for item in payload:
        text = str(item).strip()
        if text:
            result.append(text)
    return result


def _blank_to_none(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    normalized = value.strip()
    return normalized or None


def _hosted_onboarding_profile_snapshot(profile: HostedOnboardingProfileRecord) -> dict[str, Any]:
    return {
        "title": profile.title,
        "goal_statement": profile.goal_statement,
        "target_audience": profile.target_audience,
        "content_pillars": list(profile.content_pillars),
        "desired_cadence": profile.desired_cadence,
        "success_metrics": list(profile.success_metrics),
        "strategy_notes": profile.strategy_notes,
        "constraints": list(profile.constraints),
        "reviewed_by": profile.reviewed_by,
        "updated_at": profile.updated_at,
    }


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

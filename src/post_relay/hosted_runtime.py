from __future__ import annotations

import base64
from dataclasses import dataclass
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
from io import BytesIO
import json
from pathlib import Path
import os
import time
from typing import Any, Mapping, Optional
from urllib.parse import urlsplit, urlunsplit

from fastapi.testclient import TestClient
from PIL import Image
from post_relay.hosted_api import (
    HostedApiError,
    HostedPublishExecutionResult,
    HostedPublishJob,
    HostedWorkerBatchResult,
    build_hosted_meta_key_status,
    check_hosted_media_storage_ready,
    check_hosted_publish_queue_broker_ready,
    HostedWorkerRunResult,
    build_hosted_media_storage_provider,
    build_hosted_meta_key_provider,
    build_hosted_publish_queue_broker,
    build_hosted_service_health,
    connect_hosted_runtime_db,
    create_hosted_api_app,
    initialize_hosted_runtime_db,
    run_hosted_publish_worker_batch,
    run_hosted_publish_worker_once,
    summarize_hosted_service_health,
    sync_hosted_meta_key_versions,
)


@dataclass(frozen=True)
class HostedRuntimeSettings:
    db_path: Path
    master_key: str
    host: str
    port: int
    worker_auth_token: Optional[str]
    background_worker_enabled: bool
    background_worker_poll_interval_seconds: float
    background_worker_max_attempts: int
    require_email_verification: bool
    email_delivery_mode: str
    email_from_address: Optional[str]
    email_reply_to: Optional[str]
    email_api_key: Optional[str]
    media_storage_mode: str
    media_storage_root: Optional[Path]
    media_storage_key_prefix: Optional[str]
    media_bucket: Optional[str]
    media_region_name: Optional[str]
    media_endpoint_url: Optional[str]
    media_access_key_id: Optional[str]
    media_secret_access_key: Optional[str]
    publish_queue_mode: str
    publish_queue_name: str
    redis_url: Optional[str]
    publish_executor_mode: str
    meta_active_dek_version: Optional[int]
    meta_key_provider_reference: Optional[str]
    meta_key_references: dict[int, str]
    meta_kms_provider: str
    meta_kms_region_name: Optional[str]
    meta_kms_endpoint_url: Optional[str]
    meta_kms_access_key_id: Optional[str]
    meta_kms_secret_access_key: Optional[str]
    meta_token_encryption_algorithm: str
    meta_oauth_app_id: Optional[str]
    meta_oauth_app_secret: Optional[str]
    stripe_webhook_secret: Optional[str]


@dataclass(frozen=True)
class HostedRuntimeContext:
    storage_root: Path
    meta_key_provider: Any
    media_storage_provider: Any
    publish_queue_broker: Any


@dataclass(frozen=True)
class HostedWorkerLoopSummary:
    total_cycles: int
    active_cycles: int
    idle_cycles: int
    total_processed_count: int
    last_result_status: Optional[str]
    last_result_detail: Optional[str]


@dataclass(frozen=True)
class HostedRuntimeBootstrapReport:
    ready: bool
    db_initialized: bool
    queue_ready: bool
    storage_ready: bool
    bucket_created: bool


@dataclass(frozen=True)
class HostedLocalSmokeReport:
    passed: bool
    account_email: str
    draft_id: str
    publish_attempt_id: str
    worker_status: str
    final_draft_status: str
    publish_attempt_status: str


@dataclass(frozen=True)
class HostedMetaKmsAuditReport:
    generated_at: str
    db_path: str
    meta_kms_provider: str
    provider_mode: str
    provider_reference: Optional[str]
    kms_backed: bool
    active_dek_version: int
    rotation_compliance: dict[str, Any]
    available_provider_versions: list[int]
    available_provider_references: dict[str, Optional[str]]
    kms_round_trip_verified: bool
    verified_provider_versions: list[int]
    failures: tuple[str, ...]

    @property
    def ac11_2_status(self) -> str:
        return "PASS" if not self.failures else "FAIL"

    def to_payload(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "db_path": self.db_path,
            "meta_kms_provider": self.meta_kms_provider,
            "provider_mode": self.provider_mode,
            "provider_reference": self.provider_reference,
            "kms_backed": self.kms_backed,
            "active_dek_version": self.active_dek_version,
            "rotation_compliance": self.rotation_compliance,
            "available_provider_versions": self.available_provider_versions,
            "available_provider_references": self.available_provider_references,
            "kms_round_trip_verified": self.kms_round_trip_verified,
            "verified_provider_versions": self.verified_provider_versions,
            "failures": list(self.failures),
            "ac11_2_status": self.ac11_2_status,
        }


@dataclass(frozen=True)
class HostedSloAuditReport:
    generated_at: str
    db_path: str
    window_days: int
    target_availability: float
    observed_availability: float
    total_checks: int
    successful_checks: int
    failed_checks: int
    average_latency_ms: Optional[float]
    oldest_observation: Optional[dict[str, Any]]
    latest_observation: Optional[dict[str, Any]]
    coverage_span_days: float
    latest_import: Optional[dict[str, Any]]
    failure_kinds: tuple[str, ...]
    missing_health_observations: bool
    insufficient_coverage_span: bool
    missing_latest_import: bool
    failures: tuple[str, ...]

    @property
    def ac11_5_status(self) -> str:
        return "PASS" if not self.failures else "FAIL"

    def to_payload(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "db_path": self.db_path,
            "window_days": self.window_days,
            "target_availability": self.target_availability,
            "observed_availability": self.observed_availability,
            "total_checks": self.total_checks,
            "successful_checks": self.successful_checks,
            "failed_checks": self.failed_checks,
            "average_latency_ms": self.average_latency_ms,
            "oldest_observation": self.oldest_observation,
            "latest_observation": self.latest_observation,
            "coverage_span_days": self.coverage_span_days,
            "latest_import": self.latest_import,
            "failure_kinds": list(self.failure_kinds),
            "missing_health_observations": self.missing_health_observations,
            "insufficient_coverage_span": self.insufficient_coverage_span,
            "missing_latest_import": self.missing_latest_import,
            "failures": list(self.failures),
            "ac11_5_status": self.ac11_5_status,
        }


@dataclass(frozen=True)
class HostedTenantIsolationAuditReport:
    generated_at: str
    db_path: str
    local_checks: dict[str, bool]
    external_attestation_present: bool
    external_attestation_sha256: Optional[str]
    external_attestation_fields: dict[str, str]
    external_attestation_evidence_sha256: Optional[str]
    failure_kinds: tuple[str, ...]
    missing_external_attestation: bool
    incomplete_external_attestation: bool
    external_attestation_failures: tuple[str, ...]
    failures: tuple[str, ...]

    @property
    def local_checks_passed(self) -> bool:
        return bool(self.local_checks) and all(self.local_checks.values())

    @property
    def ac11_3_status(self) -> str:
        return "PASS" if self.local_checks_passed and self.external_attestation_present and not self.failures else "FAIL"

    def to_payload(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "db_path": self.db_path,
            "local_checks": self.local_checks,
            "local_checks_passed": self.local_checks_passed,
            "external_attestation_present": self.external_attestation_present,
            "external_attestation_sha256": self.external_attestation_sha256,
            "external_attestation_fields": self.external_attestation_fields,
            "external_attestation_evidence_sha256": self.external_attestation_evidence_sha256,
            "failure_kinds": list(self.failure_kinds),
            "missing_external_attestation": self.missing_external_attestation,
            "incomplete_external_attestation": self.incomplete_external_attestation,
            "external_attestation_failures": list(self.external_attestation_failures),
            "failures": list(self.failures),
            "ac11_3_status": self.ac11_3_status,
        }


class HostedRedisPublishQueueClient:
    def __init__(self, *, redis_client: Any):
        self.redis_client = redis_client

    def enqueue_publish_attempt(self, *, queue_name: str, attempt_id: str, available_at: str) -> None:
        self.redis_client.zadd(queue_name, {attempt_id: _iso_to_epoch_seconds(available_at)})

    def dequeue_publish_attempt(self, *, queue_name: str, now: str) -> Optional[str]:
        max_score = _iso_to_epoch_seconds(now)
        while True:
            due = self.redis_client.zrangebyscore(queue_name, float("-inf"), max_score, start=0, num=1)
            if not due:
                return None
            first = due[0]
            if isinstance(first, bytes):
                member = first.decode("utf-8")
            else:
                member = str(first)
            if self.redis_client.zrem(queue_name, member):
                return member

    def queue_depth(self, *, queue_name: str, now: str | None = None) -> int:
        if now is None:
            return int(self.redis_client.zcard(queue_name))
        return int(self.redis_client.zcount(queue_name, float("-inf"), _iso_to_epoch_seconds(now)))

    def healthcheck(self) -> None:
        ping = getattr(self.redis_client, "ping", None)
        if callable(ping):
            ping()


class HostedS3ObjectStoreClient:
    def __init__(self, *, bucket: str, s3_client: Any):
        self.bucket = bucket
        self.s3_client = s3_client

    def put_object(self, key: str, content: bytes, *, content_type: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"Bucket": self.bucket, "Key": key, "Body": content}
        if content_type is not None:
            payload["ContentType"] = content_type
        self.s3_client.put_object(**payload)
        return {"bucket": self.bucket, "key": key}

    def get_object(self, key: str) -> bytes:
        response = self.s3_client.get_object(Bucket=self.bucket, Key=key)
        body = response["Body"]
        if hasattr(body, "read"):
            return body.read()
        if isinstance(body, bytes):
            return body
        raise HostedApiError("S3 object store client returned an unreadable response body.")

    def delete_object(self, key: str) -> None:
        self.s3_client.delete_object(Bucket=self.bucket, Key=key)

    def healthcheck(self) -> None:
        self.s3_client.head_bucket(Bucket=self.bucket)

    def ensure_bucket(self) -> bool:
        try:
            self.s3_client.head_bucket(Bucket=self.bucket)
            return False
        except Exception:
            self.s3_client.create_bucket(Bucket=self.bucket)
            return True


class HostedAwsKmsClient:
    def __init__(self, *, kms_client: Any):
        self.kms_client = kms_client

    def generate_data_key(self, *, key_reference: str, context: dict[str, Any], length: int = 32) -> dict[str, bytes]:
        try:
            response = self.kms_client.generate_data_key(
                KeyId=key_reference,
                NumberOfBytes=int(length),
                EncryptionContext=_kms_encryption_context(context),
            )
        except Exception as error:
            raise HostedApiError(f"AWS KMS generate_data_key failed for {key_reference}: {error}") from error
        plaintext = bytes(response.get("Plaintext") or b"")
        ciphertext = bytes(response.get("CiphertextBlob") or b"")
        if len(plaintext) != int(length) or not ciphertext:
            raise HostedApiError("AWS KMS generate_data_key returned incomplete key material.")
        return {"plaintext": plaintext, "ciphertext": ciphertext}

    def decrypt_data_key(self, *, key_reference: str, ciphertext: bytes, context: dict[str, Any]) -> bytes:
        try:
            response = self.kms_client.decrypt(
                KeyId=key_reference,
                CiphertextBlob=bytes(ciphertext),
                EncryptionContext=_kms_encryption_context(context),
            )
        except Exception as error:
            raise HostedApiError(f"AWS KMS decrypt failed for {key_reference}: {error}") from error
        plaintext = bytes(response.get("Plaintext") or b"")
        if len(plaintext) != 32:
            raise HostedApiError("AWS KMS decrypt returned invalid key material.")
        return plaintext


def load_hosted_runtime_settings(
    *,
    env_file: Optional[Path] = Path(".env"),
    environ: Optional[Mapping[str, str]] = None,
) -> HostedRuntimeSettings:
    values = _read_env_file(env_file)
    merged = dict(values)
    if environ is None:
        merged.update(os.environ)
    else:
        merged.update(environ)
    master_key = _require_value(merged, "POST_RELAY_HOSTED_MASTER_KEY")
    db_value = _blank_to_none(merged.get("POST_RELAY_HOSTED_DB"))
    db_path = Path(db_value) if db_value is not None else Path("data/post_relay_hosted.sqlite")
    host = str(_blank_to_none(merged.get("POST_RELAY_HOSTED_HOST")) or "127.0.0.1")
    port = _parse_int(merged.get("POST_RELAY_HOSTED_PORT"), default=8787, minimum=1)
    background_worker_enabled = _parse_bool(merged.get("POST_RELAY_HOSTED_BACKGROUND_WORKER_ENABLED"), default=False)
    background_worker_poll_interval_seconds = _parse_float(
        merged.get("POST_RELAY_HOSTED_BACKGROUND_WORKER_POLL_INTERVAL_SECONDS"),
        default=30.0,
        minimum=0.01,
    )
    background_worker_max_attempts = _parse_int(
        merged.get("POST_RELAY_HOSTED_BACKGROUND_WORKER_MAX_ATTEMPTS"),
        default=10,
        minimum=1,
    )
    require_email_verification = _parse_bool(merged.get("POST_RELAY_HOSTED_REQUIRE_EMAIL_VERIFICATION"), default=False)
    email_delivery_mode = str(_blank_to_none(merged.get("POST_RELAY_HOSTED_EMAIL_DELIVERY_MODE")) or "local_outbox")
    media_storage_mode = str(_blank_to_none(merged.get("POST_RELAY_HOSTED_MEDIA_STORAGE_MODE")) or "local_filesystem")
    publish_queue_mode = str(_blank_to_none(merged.get("POST_RELAY_HOSTED_PUBLISH_QUEUE_MODE")) or "db_only")
    redis_url = _blank_to_none(merged.get("POST_RELAY_HOSTED_REDIS_URL"))
    if publish_queue_mode == "redis_queue" and redis_url is None:
        raise HostedApiError("POST_RELAY_HOSTED_REDIS_URL is required when POST_RELAY_HOSTED_PUBLISH_QUEUE_MODE=redis_queue.")
    media_bucket = _blank_to_none(merged.get("POST_RELAY_HOSTED_MEDIA_BUCKET"))
    media_region_name = _blank_to_none(merged.get("POST_RELAY_HOSTED_MEDIA_REGION"))
    media_endpoint_url = _blank_to_none(merged.get("POST_RELAY_HOSTED_MEDIA_ENDPOINT_URL"))
    media_access_key_id = _blank_to_none(merged.get("POST_RELAY_HOSTED_MEDIA_ACCESS_KEY_ID"))
    media_secret_access_key = _blank_to_none(merged.get("POST_RELAY_HOSTED_MEDIA_SECRET_ACCESS_KEY"))
    if media_storage_mode == "managed_object_storage":
        missing = [
            name
            for name, value in (
                ("POST_RELAY_HOSTED_MEDIA_BUCKET", media_bucket),
                ("POST_RELAY_HOSTED_MEDIA_REGION", media_region_name),
                ("POST_RELAY_HOSTED_MEDIA_ENDPOINT_URL", media_endpoint_url),
                ("POST_RELAY_HOSTED_MEDIA_ACCESS_KEY_ID", media_access_key_id),
                ("POST_RELAY_HOSTED_MEDIA_SECRET_ACCESS_KEY", media_secret_access_key),
            )
            if value is None
        ]
        if missing:
            raise HostedApiError(
                "Managed hosted media storage requires: " + ", ".join(missing) + "."
            )
    meta_active_dek_version = _parse_optional_int(
        merged.get("POST_RELAY_HOSTED_META_ACTIVE_DEK_VERSION"),
        minimum=1,
    )
    meta_key_provider_reference = _blank_to_none(merged.get("POST_RELAY_HOSTED_META_KEY_PROVIDER_REFERENCE"))
    meta_key_references = _parse_key_reference_map(merged.get("POST_RELAY_HOSTED_META_KEY_REFERENCES_JSON"))
    meta_kms_provider = str(_blank_to_none(merged.get("POST_RELAY_HOSTED_META_KMS_PROVIDER")) or "disabled")
    meta_kms_region_name = _blank_to_none(merged.get("POST_RELAY_HOSTED_META_KMS_REGION"))
    meta_kms_endpoint_url = _blank_to_none(merged.get("POST_RELAY_HOSTED_META_KMS_ENDPOINT_URL"))
    meta_kms_access_key_id = _blank_to_none(merged.get("POST_RELAY_HOSTED_META_KMS_ACCESS_KEY_ID"))
    meta_kms_secret_access_key = _blank_to_none(merged.get("POST_RELAY_HOSTED_META_KMS_SECRET_ACCESS_KEY"))
    if meta_kms_provider != "disabled":
        if meta_kms_provider != "aws_kms":
            raise HostedApiError(
                f"Unsupported hosted Meta KMS provider: {meta_kms_provider}. Expected aws_kms or disabled."
            )
        if meta_key_provider_reference is None:
            raise HostedApiError(
                "POST_RELAY_HOSTED_META_KEY_PROVIDER_REFERENCE is required when POST_RELAY_HOSTED_META_KMS_PROVIDER=aws_kms."
            )
        if not meta_key_references:
            raise HostedApiError(
                "POST_RELAY_HOSTED_META_KEY_REFERENCES_JSON is required when POST_RELAY_HOSTED_META_KMS_PROVIDER=aws_kms."
            )
    return HostedRuntimeSettings(
        db_path=db_path,
        master_key=master_key,
        host=host,
        port=port,
        worker_auth_token=_blank_to_none(merged.get("POST_RELAY_HOSTED_WORKER_TOKEN")),
        background_worker_enabled=background_worker_enabled,
        background_worker_poll_interval_seconds=background_worker_poll_interval_seconds,
        background_worker_max_attempts=background_worker_max_attempts,
        require_email_verification=require_email_verification,
        email_delivery_mode=email_delivery_mode,
        email_from_address=_blank_to_none(merged.get("POST_RELAY_HOSTED_EMAIL_FROM_ADDRESS")),
        email_reply_to=_blank_to_none(merged.get("POST_RELAY_HOSTED_EMAIL_REPLY_TO")),
        email_api_key=_blank_to_none(merged.get("POST_RELAY_HOSTED_EMAIL_API_KEY")),
        media_storage_mode=media_storage_mode,
        media_storage_root=_optional_path(merged.get("POST_RELAY_HOSTED_MEDIA_STORAGE_ROOT")),
        media_storage_key_prefix=_blank_to_none(merged.get("POST_RELAY_HOSTED_MEDIA_KEY_PREFIX")),
        media_bucket=media_bucket,
        media_region_name=media_region_name,
        media_endpoint_url=media_endpoint_url,
        media_access_key_id=media_access_key_id,
        media_secret_access_key=media_secret_access_key,
        publish_queue_mode=publish_queue_mode,
        publish_queue_name=str(_blank_to_none(merged.get("POST_RELAY_HOSTED_PUBLISH_QUEUE_NAME")) or "hosted-publish"),
        redis_url=redis_url,
        publish_executor_mode=str(_blank_to_none(merged.get("POST_RELAY_HOSTED_PUBLISH_EXECUTOR_MODE")) or "meta_live"),
        meta_active_dek_version=meta_active_dek_version,
        meta_key_provider_reference=meta_key_provider_reference,
        meta_key_references=meta_key_references,
        meta_kms_provider=meta_kms_provider,
        meta_kms_region_name=meta_kms_region_name,
        meta_kms_endpoint_url=meta_kms_endpoint_url,
        meta_kms_access_key_id=meta_kms_access_key_id,
        meta_kms_secret_access_key=meta_kms_secret_access_key,
        meta_token_encryption_algorithm=str(
            _blank_to_none(merged.get("POST_RELAY_HOSTED_META_TOKEN_ENCRYPTION_ALGORITHM")) or "pbkdf2_hmac_xor_v1"
        ),
        meta_oauth_app_id=_blank_to_none(merged.get("POST_RELAY_HOSTED_META_OAUTH_APP_ID")),
        meta_oauth_app_secret=_blank_to_none(merged.get("POST_RELAY_HOSTED_META_OAUTH_APP_SECRET")),
        stripe_webhook_secret=_blank_to_none(merged.get("POST_RELAY_HOSTED_STRIPE_WEBHOOK_SECRET")),
    )


def create_hosted_api_app_from_settings(settings: HostedRuntimeSettings):
    storage_root = resolve_hosted_media_storage_root(settings)
    publish_queue_mode, publish_queue_client = _resolve_publish_queue_runtime(settings)
    media_object_store_client = _resolve_media_object_store_client(settings)
    publish_executor = build_hosted_publish_executor(settings)
    meta_kms_client = _resolve_meta_kms_client(settings)
    return create_hosted_api_app(
        db_path=settings.db_path,
        master_key=settings.master_key,
        active_meta_dek_version=settings.meta_active_dek_version,
        meta_key_provider_reference=settings.meta_key_provider_reference,
        meta_key_references=settings.meta_key_references or None,
        meta_kms_client=meta_kms_client,
        meta_token_encryption_algorithm=settings.meta_token_encryption_algorithm,
        meta_oauth_app_id=settings.meta_oauth_app_id,
        meta_oauth_app_secret=settings.meta_oauth_app_secret,
        stripe_webhook_secret=settings.stripe_webhook_secret,
        worker_auth_token=settings.worker_auth_token,
        publish_executor=publish_executor,
        background_worker_enabled=settings.background_worker_enabled,
        background_worker_poll_interval_seconds=settings.background_worker_poll_interval_seconds,
        background_worker_max_attempts=settings.background_worker_max_attempts,
        require_email_verification=settings.require_email_verification,
        email_delivery_mode=settings.email_delivery_mode,
        email_from_address=settings.email_from_address,
        email_reply_to=settings.email_reply_to,
        email_api_key=settings.email_api_key,
        media_storage_mode=settings.media_storage_mode,
        storage_root=storage_root,
        media_object_store_client=media_object_store_client,
        media_storage_key_prefix=settings.media_storage_key_prefix,
        publish_queue_mode=publish_queue_mode,
        publish_queue_client=publish_queue_client,
        publish_queue_name=settings.publish_queue_name,
    )


def serve_hosted_api_from_settings(settings: HostedRuntimeSettings) -> None:
    import uvicorn

    app = create_hosted_api_app_from_settings(settings)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning")


def build_hosted_service_health_from_settings(settings: HostedRuntimeSettings) -> dict[str, Any]:
    context = build_hosted_runtime_context(settings)
    return build_hosted_service_health(
        db_path=settings.db_path,
        media_storage_provider=context.media_storage_provider,
        publish_queue_broker=context.publish_queue_broker,
        master_key=settings.master_key,
        key_provider=context.meta_key_provider,
    )


def run_hosted_publish_worker_once_from_settings(
    settings: HostedRuntimeSettings,
    *,
    publish_executor=None,
) -> HostedWorkerRunResult:
    context = build_hosted_runtime_context(settings)
    resolved_publish_executor = publish_executor or build_hosted_publish_executor(settings)
    connection = connect_hosted_runtime_db(settings.db_path)
    try:
        initialize_hosted_runtime_db(connection)
        sync_hosted_meta_key_versions(connection, key_provider=context.meta_key_provider)
        return run_hosted_publish_worker_once(
            connection,
            storage_root=context.storage_root,
            media_storage_provider=context.media_storage_provider,
            publish_queue_broker=context.publish_queue_broker,
            master_key=settings.master_key,
            meta_key_provider=context.meta_key_provider,
            publish_executor=resolved_publish_executor,
        )
    finally:
        close = getattr(connection, "close", None)
        if callable(close):
            close()


def run_hosted_publish_worker_batch_from_settings(
    settings: HostedRuntimeSettings,
    *,
    max_attempts: int,
    publish_executor=None,
) -> HostedWorkerBatchResult:
    context = build_hosted_runtime_context(settings)
    resolved_publish_executor = publish_executor or build_hosted_publish_executor(settings)
    connection = connect_hosted_runtime_db(settings.db_path)
    try:
        initialize_hosted_runtime_db(connection)
        sync_hosted_meta_key_versions(connection, key_provider=context.meta_key_provider)
        return run_hosted_publish_worker_batch(
            connection,
            storage_root=context.storage_root,
            media_storage_provider=context.media_storage_provider,
            publish_queue_broker=context.publish_queue_broker,
            master_key=settings.master_key,
            meta_key_provider=context.meta_key_provider,
            publish_executor=resolved_publish_executor,
            max_attempts=max_attempts,
        )
    finally:
        close = getattr(connection, "close", None)
        if callable(close):
            close()


def run_hosted_publish_worker_loop(
    settings: HostedRuntimeSettings,
    *,
    max_attempts: int,
    poll_interval_seconds: float,
    max_cycles: Optional[int] = None,
    publish_executor=None,
    sleep_fn=None,
) -> HostedWorkerLoopSummary:
    if max_attempts < 1:
        raise HostedApiError("Hosted worker loop max_attempts must be >= 1.")
    if poll_interval_seconds <= 0:
        raise HostedApiError("Hosted worker loop poll_interval_seconds must be > 0.")
    sleeper = sleep_fn or time.sleep
    total_cycles = 0
    active_cycles = 0
    idle_cycles = 0
    total_processed_count = 0
    last_result_status: Optional[str] = None
    last_result_detail: Optional[str] = None
    while True:
        batch = run_hosted_publish_worker_batch_from_settings(
            settings,
            max_attempts=max_attempts,
            publish_executor=publish_executor,
        )
        total_cycles += 1
        total_processed_count += batch.processed_count
        if batch.processed_count > 0:
            active_cycles += 1
            if any(item.status == "failed" for item in batch.results):
                last_result_status = "failed"
                last_result_detail = "At least one hosted publish attempt failed."
            else:
                last_result_status = "published"
                last_result_detail = f"Processed {batch.processed_count} hosted publish attempt(s)."
        else:
            idle_cycles += 1
            last_result_status = "idle"
            last_result_detail = "No due queued hosted publish attempts were found."
        if max_cycles is not None and total_cycles >= max_cycles:
            break
        sleeper(poll_interval_seconds)
    return HostedWorkerLoopSummary(
        total_cycles=total_cycles,
        active_cycles=active_cycles,
        idle_cycles=idle_cycles,
        total_processed_count=total_processed_count,
        last_result_status=last_result_status,
        last_result_detail=last_result_detail,
    )


def bootstrap_hosted_runtime_from_settings(settings: HostedRuntimeSettings) -> HostedRuntimeBootstrapReport:
    context = build_hosted_runtime_context(settings)
    connection = connect_hosted_runtime_db(settings.db_path)
    db_initialized = False
    try:
        initialize_hosted_runtime_db(connection)
        sync_hosted_meta_key_versions(connection, key_provider=context.meta_key_provider)
        db_initialized = True
    finally:
        close = getattr(connection, "close", None)
        if callable(close):
            close()
    bucket_created = False
    object_store_client = context.media_storage_provider.object_store_client
    ensure_bucket = getattr(object_store_client, "ensure_bucket", None)
    if callable(ensure_bucket):
        bucket_created = bool(ensure_bucket())
    queue_ready = check_hosted_publish_queue_broker_ready(context.publish_queue_broker)
    storage_ready = check_hosted_media_storage_ready(context.media_storage_provider)
    return HostedRuntimeBootstrapReport(
        ready=bool(db_initialized and queue_ready and storage_ready),
        db_initialized=db_initialized,
        queue_ready=bool(queue_ready),
        storage_ready=bool(storage_ready),
        bucket_created=bucket_created,
    )


def build_hosted_publish_executor(settings: HostedRuntimeSettings):
    mode = str(settings.publish_executor_mode or "").strip() or "meta_live"
    if mode == "meta_live":
        return None
    if mode == "fake_success":
        return execute_hosted_publish_job_fake_success
    raise HostedApiError(
        "Unsupported hosted publish executor mode: "
        f"{mode}. Expected one of: meta_live, fake_success."
    )


def execute_hosted_publish_job_fake_success(job: HostedPublishJob) -> HostedPublishExecutionResult:
    return HostedPublishExecutionResult(
        published_media_id=f"fake-media-{job.attempt.id}",
        published_url=f"https://local.post-relay.invalid/p/{job.attempt.id}",
        status_code="fake_success",
        status_message="Hosted local smoke publish completed successfully.",
    )


def run_hosted_local_smoke(settings: HostedRuntimeSettings) -> HostedLocalSmokeReport:
    smoke_settings = settings
    if smoke_settings.publish_executor_mode == "meta_live":
        smoke_settings = replace(smoke_settings, publish_executor_mode="fake_success")
    app = create_hosted_api_app_from_settings(smoke_settings)
    worker_headers: dict[str, str] = {}
    if smoke_settings.worker_auth_token:
        worker_headers["X-Worker-Token"] = smoke_settings.worker_auth_token
    account_email = f"smoke-{int(time.time() * 1000)}@example.com"
    password = "smoke-pass-123"
    with TestClient(app) as client:
        signup = _require_smoke_response(
            client.post(
                "/api/accounts/signup",
                json={"email": account_email, "password": password},
            ),
            step="account signup",
        )
        api_token = str(signup["api_token"])
        account_headers = {"Authorization": f"Bearer {api_token}"}
        verification_token = signup.get("email_verification_token_preview")
        if verification_token:
            _require_smoke_response(
                client.post(
                    "/api/accounts/verify-email/confirm",
                    json={"token": verification_token},
                ),
                step="email verification",
            )
        _require_smoke_response(
            client.post(
                "/api/connect/meta",
                headers=account_headers,
                json={
                    "access_token": "smoke-access-token",
                    "page_id": "page-smoke-123",
                    "instagram_account_id": "ig-smoke-123",
                    "status": "active",
                },
            ),
            step="meta connect",
        )
        uploaded = _require_smoke_response(
            client.post(
                "/api/media/uploads",
                headers=account_headers,
                json={
                    "items": [
                        {
                            "filename": "smoke.png",
                            "content_base64": _smoke_png_base64(),
                            "content_type": "image/png",
                        }
                    ]
                },
            ),
            step="media upload",
        )
        asset_id = str(uploaded["items"][0]["asset_id"])
        draft = _require_smoke_response(
            client.post(
                "/api/drafts",
                headers=account_headers,
                json={
                    "media_asset_ids": [asset_id],
                    "caption": "Hosted local smoke caption",
                },
            ),
            step="draft create",
        )
        draft_id = str(draft["draft_id"])
        _require_smoke_response(
            client.post(
                f"/api/drafts/{draft_id}/submit-review",
                headers=account_headers,
            ),
            step="submit review",
        )
        _require_smoke_response(
            client.post(
                f"/api/drafts/{draft_id}/approve-content",
                headers=account_headers,
                json={"approved_by": "smoke-local", "notes": "content approved"},
            ),
            step="content approval",
        )
        scheduled_for = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")
        _require_smoke_response(
            client.post(
                f"/api/drafts/{draft_id}/schedule",
                headers=account_headers,
                json={"scheduled_for": scheduled_for},
            ),
            step="schedule draft",
        )
        _require_smoke_response(
            client.post(
                f"/api/drafts/{draft_id}/approve-publish",
                headers=account_headers,
                json={"approved_by": "smoke-local", "notes": "publish approved"},
            ),
            step="publish approval",
        )
        publish_attempt = _require_smoke_response(
            client.post(
                f"/api/drafts/{draft_id}/publish",
                headers=account_headers,
                json={"execute": True},
            ),
            step="queue publish attempt",
        )
        publish_attempt_id = str(publish_attempt["publish_attempt_id"])
        worker_result = _require_smoke_response(
            client.post(
                "/api/worker/publish/run-once",
                headers=worker_headers,
            ),
            step="worker run-once",
        )
        final_draft = _require_smoke_response(
            client.get(
                f"/api/drafts/{draft_id}",
                headers=account_headers,
            ),
            step="draft readback",
        )
        attempts = _require_smoke_response(
            client.get(
                f"/api/drafts/{draft_id}/publish-attempts",
                headers=account_headers,
            ),
            step="publish attempt readback",
        )
    attempt_items = attempts.get("items") or []
    matching_attempt = next(
        (item for item in attempt_items if str(item.get("publish_attempt_id")) == publish_attempt_id),
        None,
    )
    if matching_attempt is None:
        raise HostedApiError(
            f"Hosted local smoke could not find queued publish attempt {publish_attempt_id} after worker execution."
        )
    worker_status = str(worker_result.get("status") or "")
    final_draft_status = str(final_draft.get("status") or "")
    publish_attempt_status = str(matching_attempt.get("status") or "")
    passed = (
        worker_status == "published"
        and final_draft_status == "posted"
        and publish_attempt_status == "published"
    )
    return HostedLocalSmokeReport(
        passed=passed,
        account_email=account_email,
        draft_id=draft_id,
        publish_attempt_id=publish_attempt_id,
        worker_status=worker_status,
        final_draft_status=final_draft_status,
        publish_attempt_status=publish_attempt_status,
    )


def build_redis_publish_queue_client(*, redis_url: str) -> HostedRedisPublishQueueClient:
    try:
        import redis
    except Exception as error:
        raise HostedApiError("The redis package is required for hosted redis queue mode.") from error

    client = redis.Redis.from_url(redis_url, decode_responses=False)
    return HostedRedisPublishQueueClient(redis_client=client)


def build_s3_object_store_client(
    *,
    bucket: str,
    region_name: str,
    endpoint_url: str,
    access_key_id: str,
    secret_access_key: str,
) -> HostedS3ObjectStoreClient:
    try:
        import boto3
    except Exception as error:
        raise HostedApiError("The boto3 package is required for managed hosted object storage mode.") from error

    session = boto3.session.Session(
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        region_name=region_name,
    )
    client = session.client("s3", endpoint_url=endpoint_url)
    return HostedS3ObjectStoreClient(bucket=bucket, s3_client=client)


def render_hosted_runtime_settings(settings: HostedRuntimeSettings) -> str:
    lines = [
        "Hosted Runtime Config",
        f"DB: {settings.db_path.as_posix()}",
        f"Host: {settings.host}",
        f"Port: {settings.port}",
        f"Background worker: {'enabled' if settings.background_worker_enabled else 'disabled'}",
        f"Queue mode: {settings.publish_queue_mode}",
        f"Queue name: {settings.publish_queue_name}",
        f"Redis URL: {(_redact_url_secret(settings.redis_url) if settings.redis_url is not None else '<none>')}",
        f"Media storage mode: {settings.media_storage_mode}",
        f"Media storage root: {(settings.media_storage_root.as_posix() if settings.media_storage_root is not None else '<default>')}",
        f"Media bucket: {settings.media_bucket or '<none>'}",
        f"Media endpoint: {settings.media_endpoint_url or '<none>'}",
        f"Meta KMS provider: {settings.meta_kms_provider}",
        f"Meta key provider reference: {settings.meta_key_provider_reference or '<none>'}",
        f"Meta key reference versions: {', '.join(str(version) for version in sorted(settings.meta_key_references)) or '<none>'}",
        f"Active Meta DEK version: {settings.meta_active_dek_version if settings.meta_active_dek_version is not None else '<default>'}",
        f"Require email verification: {'yes' if settings.require_email_verification else 'no'}",
        f"Worker token: {'[configured]' if settings.worker_auth_token else '[not set]'}",
        f"Master key: {'[configured]' if settings.master_key else '[missing]'}",
        f"Stripe webhook secret: {'[configured]' if settings.stripe_webhook_secret else '[not set]'}",
    ]
    return "\n".join(lines)


def render_hosted_service_health_report(health: Mapping[str, Any]) -> str:
    return "\n".join(
        [
            "Hosted Runtime Health",
            f"status: {health.get('status')}",
            f"db_ready: {health.get('db_ready')}",
            f"storage_ready: {health.get('storage_ready')}",
            f"queue_ready: {health.get('queue_ready')}",
        ]
    )


def render_hosted_worker_result(result: HostedWorkerRunResult) -> str:
    return "\n".join(
        [
            "Hosted Worker Result",
            f"processed_attempt_id: {result.processed_attempt_id}",
            f"status: {result.status}",
            f"detail: {result.detail}",
        ]
    )


def render_hosted_worker_batch_result(result: HostedWorkerBatchResult) -> str:
    lines = [
        "Hosted Worker Batch Result",
        f"requested_max_attempts: {result.requested_max_attempts}",
        f"processed_count: {result.processed_count}",
    ]
    for index, item in enumerate(result.results, start=1):
        lines.append(f"result_{index}_status: {item.status}")
        lines.append(f"result_{index}_processed_attempt_id: {item.processed_attempt_id}")
    return "\n".join(lines)


def render_hosted_worker_loop_summary(summary: HostedWorkerLoopSummary) -> str:
    return "\n".join(
        [
            "Hosted Worker Loop Summary",
            f"total_cycles: {summary.total_cycles}",
            f"active_cycles: {summary.active_cycles}",
            f"idle_cycles: {summary.idle_cycles}",
            f"total_processed_count: {summary.total_processed_count}",
            f"last_result_status: {summary.last_result_status}",
            f"last_result_detail: {summary.last_result_detail}",
        ]
    )


def render_hosted_runtime_bootstrap_report(report: HostedRuntimeBootstrapReport) -> str:
    return "\n".join(
        [
            "Hosted Runtime Bootstrap",
            f"ready: {report.ready}",
            f"db_initialized: {report.db_initialized}",
            f"queue_ready: {report.queue_ready}",
            f"storage_ready: {report.storage_ready}",
            f"bucket_created: {report.bucket_created}",
        ]
    )


def build_hosted_meta_kms_audit_report(
    settings: HostedRuntimeSettings,
    *,
    kms_client: Optional[Any] = None,
) -> HostedMetaKmsAuditReport:
    resolved_kms_client = kms_client if kms_client is not None else _resolve_meta_kms_client(settings)
    provider = build_hosted_meta_key_provider(
        master_key=settings.master_key,
        active_meta_dek_version=settings.meta_active_dek_version,
        provider_reference=settings.meta_key_provider_reference,
        key_references=settings.meta_key_references or None,
        kms_client=resolved_kms_client,
    )
    connection = connect_hosted_runtime_db(settings.db_path)
    initialize_hosted_runtime_db(connection)
    sync_hosted_meta_key_versions(connection, key_provider=provider)
    status = build_hosted_meta_key_status(connection, account_id="", key_provider=provider)
    failures: list[str] = []
    if settings.meta_kms_provider != "aws_kms":
        failures.append("Hosted runtime is not configured to use POST_RELAY_HOSTED_META_KMS_PROVIDER=aws_kms.")
    if status["provider_mode"] != "external_kms_envelope":
        failures.append(f"Hosted Meta token provider mode is {status['provider_mode']!r}, not 'external_kms_envelope'.")
    if not status["kms_backed"]:
        failures.append("Hosted Meta token status is not marked kms_backed.")
    if not status["provider_reference"]:
        failures.append("Hosted Meta token provider reference is missing.")
    if not status["available_provider_versions"]:
        failures.append("Hosted Meta token provider has no available DEK versions.")
    missing_references = [
        version
        for version, reference in status["available_provider_references"].items()
        if not reference
    ]
    if missing_references:
        failures.append(
            "Hosted Meta token provider references are missing for versions: "
            + ", ".join(str(version) for version in missing_references)
            + "."
        )
    verified_provider_versions, round_trip_failures = _verify_hosted_meta_kms_round_trip(
        resolved_kms_client,
        status["available_provider_references"],
    )
    if status["provider_mode"] == "external_kms_envelope" and not verified_provider_versions:
        failures.append("Hosted Meta KMS round-trip verification did not succeed for any configured DEK version.")
    failures.extend(round_trip_failures)
    if not bool(status["rotation_compliance"].get("compliant")):
        failures.append("Hosted Meta key rotation compliance is not currently passing the quarterly window.")
    failures.extend(_hosted_meta_kms_placeholder_failures(settings))
    return HostedMetaKmsAuditReport(
        generated_at=datetime.now(timezone.utc).isoformat(),
        db_path=settings.db_path.as_posix(),
        meta_kms_provider=settings.meta_kms_provider,
        provider_mode=str(status["provider_mode"]),
        provider_reference=status["provider_reference"],
        kms_backed=bool(status["kms_backed"]),
        active_dek_version=int(status["active_dek_version"]),
        rotation_compliance=dict(status["rotation_compliance"]),
        available_provider_versions=[int(item) for item in status["available_provider_versions"]],
        available_provider_references={
            str(key): (None if value is None else str(value))
            for key, value in dict(status["available_provider_references"]).items()
        },
        kms_round_trip_verified=bool(verified_provider_versions) and not round_trip_failures,
        verified_provider_versions=verified_provider_versions,
        failures=tuple(failures),
    )


def _hosted_meta_kms_placeholder_failures(settings: HostedRuntimeSettings) -> list[str]:
    failures: list[str] = []
    normalized_master_key = settings.master_key.strip().lower()
    if normalized_master_key in {"local-hosted-master-key", "file-master-key", "test-master-key", "changeme"}:
        failures.append("Hosted runtime master key is still using a placeholder local/test value.")
    if settings.meta_key_references:
        for version, reference in settings.meta_key_references.items():
            normalized_reference = str(reference).strip().lower()
            if "123456789012" in normalized_reference:
                failures.append(
                    f"Hosted Meta key reference for version {version} still uses the placeholder AWS account id 123456789012."
                )
    return failures


def _verify_hosted_meta_kms_round_trip(
    kms_client: Optional[Any],
    provider_references: Mapping[Any, Any],
) -> tuple[list[int], list[str]]:
    if not provider_references:
        return [], []
    if kms_client is None:
        return [], ["Hosted Meta KMS client is unavailable for external round-trip verification."]
    verified_versions: list[int] = []
    failures: list[str] = []
    for raw_version, raw_reference in provider_references.items():
        if not raw_reference:
            continue
        version = int(raw_version)
        reference = str(raw_reference)
        context = {
            "account_id": "kms-audit",
            "dek_version": version,
            "purpose": "hosted_meta_kms_audit",
        }
        try:
            generated = kms_client.generate_data_key(key_reference=reference, context=context, length=32)
            plaintext = generated.get("plaintext")
            ciphertext = generated.get("ciphertext")
            if not isinstance(plaintext, bytes) or len(plaintext) != 32:
                raise HostedApiError("Generated data key plaintext was missing or invalid.")
            if not isinstance(ciphertext, bytes) or not ciphertext:
                raise HostedApiError("Generated data key ciphertext was missing or invalid.")
            decrypted = kms_client.decrypt_data_key(
                key_reference=reference,
                ciphertext=ciphertext,
                context=context,
            )
            if not isinstance(decrypted, bytes) or len(decrypted) != 32:
                raise HostedApiError("Decrypted data key plaintext was missing or invalid.")
            if decrypted != plaintext:
                raise HostedApiError("Decrypted data key does not match the generated plaintext.")
        except Exception as error:
            failures.append(f"Hosted Meta KMS round-trip failed for version {version}: {error}")
            continue
        verified_versions.append(version)
    return verified_versions, failures


def render_hosted_meta_kms_audit_report(report: HostedMetaKmsAuditReport) -> str:
    lines = [
        "Hosted Meta KMS Audit",
        f"ac11_2_status: {report.ac11_2_status}",
        f"meta_kms_provider: {report.meta_kms_provider}",
        f"provider_mode: {report.provider_mode}",
        f"provider_reference: {report.provider_reference or '<none>'}",
        f"kms_backed: {report.kms_backed}",
        f"kms_round_trip_verified: {report.kms_round_trip_verified}",
        f"active_dek_version: {report.active_dek_version}",
        f"rotation_compliance: {report.rotation_compliance.get('compliant')}",
    ]
    if report.failures:
        lines.extend(f"- {failure}" for failure in report.failures)
    return "\n".join(lines)


def build_hosted_tenant_attestation_template(*, db_path: Path) -> str:
    return "\n".join(
        [
            "# Hosted Tenant Isolation External Attestation",
            "",
            f"Database path observed during local audit: {db_path.expanduser().as_posix()}",
            "",
            "## Fill in before rerunning tenant-isolation-audit",
            "- Assessor / firm:",
            "- Assessment date:",
            "- Scope:",
            "- Environment / deployment tested:",
            "- Authentication model verified:",
            "- Cross-tenant draft/media access attempts performed:",
            "- Cross-tenant publish history / worker visibility attempts performed:",
            "- Key rotation / token isolation checks performed:",
            "- Findings summary:",
            "- Residual risks / notes:",
            "- Evidence reference:",
            "- Conclusion: PASS only if no cross-tenant data exposure was observed.",
            "",
            "Attach any supporting report excerpts or links below.",
        ]
    )


def write_hosted_tenant_attestation_template(text: str, output_path: Path) -> Path:
    destination = output_path.expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(text.rstrip() + "\n", encoding="utf-8")
    return destination


def _hosted_tenant_attestation_complete(attestation_text: str) -> bool:
    return not _hosted_tenant_attestation_failures(attestation_text)


def _hosted_tenant_attestation_failures(attestation_text: str) -> list[str]:
    text = attestation_text.strip()
    if not text:
        return ["External pen-test attestation body is empty."]
    required_prefixes = (
        "- Assessor / firm:",
        "- Assessment date:",
        "- Scope:",
        "- Environment / deployment tested:",
        "- Authentication model verified:",
        "- Cross-tenant draft/media access attempts performed:",
        "- Cross-tenant publish history / worker visibility attempts performed:",
        "- Key rotation / token isolation checks performed:",
        "- Findings summary:",
        "- Residual risks / notes:",
        "- Evidence reference:",
        "- Conclusion:",
    )
    failures: list[str] = []
    for prefix in required_prefixes:
        matched_line = next((line for line in text.splitlines() if line.strip().startswith(prefix)), None)
        if matched_line is None:
            failures.append(f"External pen-test attestation section is missing: {prefix}")
            continue
        if matched_line.strip() == prefix:
            failures.append(f"External pen-test attestation section is blank: {prefix}")
    if "## Fill in before rerunning tenant-isolation-audit" in text:
        failures.append("External pen-test attestation still contains the generated template instructions.")
    return failures


def _parse_hosted_tenant_attestation_fields(attestation_text: str) -> dict[str, str]:
    placeholder_values = {
        "conclusion": "PASS only if no cross-tenant data exposure was observed.",
    }
    prefixes = {
        "- Assessor / firm:": "assessor_firm",
        "- Assessment date:": "assessment_date",
        "- Scope:": "scope",
        "- Environment / deployment tested:": "environment_tested",
        "- Authentication model verified:": "authentication_model_verified",
        "- Cross-tenant draft/media access attempts performed:": "draft_media_attempts",
        "- Cross-tenant publish history / worker visibility attempts performed:": "worker_visibility_attempts",
        "- Key rotation / token isolation checks performed:": "key_rotation_checks",
        "- Findings summary:": "findings_summary",
        "- Residual risks / notes:": "residual_risks_notes",
        "- Evidence reference:": "evidence_reference",
        "- Conclusion:": "conclusion",
    }
    parsed: dict[str, str] = {}
    for line in attestation_text.splitlines():
        stripped = line.strip()
        for prefix, key in prefixes.items():
            if stripped.startswith(prefix):
                value = stripped[len(prefix) :].strip()
                if value and placeholder_values.get(key) != value:
                    parsed[key] = value
                break
    return parsed


def _resolve_hosted_tenant_evidence_sha256(reference: str | None, *, source_path: Path | None) -> str | None:
    if not reference:
        return None
    if "://" in reference and not reference.startswith("file://"):
        return None
    candidate = Path(reference.replace("file://", "")).expanduser()
    if not candidate.is_absolute() and source_path is not None:
        candidate = source_path.expanduser().parent / candidate
    if not candidate.is_file():
        return None
    return hashlib.sha256(candidate.read_bytes()).hexdigest()


def build_hosted_meta_kms_audit_error_report(
    *,
    failure: str,
    db_path: str = "<unresolved>",
    meta_kms_provider: str = "unconfigured",
) -> HostedMetaKmsAuditReport:
    return HostedMetaKmsAuditReport(
        generated_at=datetime.now(timezone.utc).isoformat(),
        db_path=db_path,
        meta_kms_provider=meta_kms_provider,
        provider_mode="unconfigured",
        provider_reference=None,
        kms_backed=False,
        active_dek_version=0,
        rotation_compliance={"compliant": False, "reason": "runtime configuration unavailable"},
        available_provider_versions=[],
        available_provider_references={},
        kms_round_trip_verified=False,
        verified_provider_versions=[],
        failures=(failure,),
    )


def build_hosted_slo_audit_report(*, db_path: Path, window_days: int = 30) -> HostedSloAuditReport:
    connection = connect_hosted_runtime_db(db_path)
    initialize_hosted_runtime_db(connection)
    summary = summarize_hosted_service_health(connection, window_days=window_days)
    failures: list[str] = []
    failure_kinds: list[str] = []
    if int(summary["window_days"]) < 30:
        failure_kinds.append("window_too_short")
        failures.append("SLO audit window is shorter than the required 30-day evidence window.")
    missing_health_observations = int(summary["total_checks"]) <= 0
    if missing_health_observations:
        failure_kinds.append("missing_health_observations")
        failures.append("Hosted service health observations are missing for the requested SLO window.")
    required_span_days = max(float(window_days) - 1.0, 0.0)
    insufficient_coverage_span = float(summary["coverage_span_days"]) < required_span_days
    if insufficient_coverage_span:
        failure_kinds.append("insufficient_coverage_span")
        failures.append(
            f"Hosted service health observations cover only {summary['coverage_span_days']:.2f} days; at least {required_span_days:.2f} days are required."
        )
    latest_import = summary.get("latest_import")
    missing_latest_import = latest_import is None
    if missing_latest_import:
        failure_kinds.append("missing_latest_import")
        failures.append("Hosted service health import provenance is missing for the requested SLO window.")
    else:
        if not latest_import.get("source_path"):
            failure_kinds.append("incomplete_latest_import")
            failures.append("Hosted service health import source_path is missing.")
        if not latest_import.get("source_sha256"):
            failure_kinds.append("incomplete_latest_import")
            failures.append("Hosted service health import source_sha256 is missing.")
        if int(latest_import.get("imported_count") or 0) <= 0:
            failure_kinds.append("incomplete_latest_import")
            failures.append("Hosted service health import imported_count is not positive.")
    if float(summary["observed_availability"]) < float(summary["target_availability"]):
        failure_kinds.append("availability_below_target")
        failures.append(
            f"Observed availability {summary['observed_availability']!r} is below target {summary['target_availability']!r}."
        )
    return HostedSloAuditReport(
        generated_at=datetime.now(timezone.utc).isoformat(),
        db_path=db_path.expanduser().as_posix(),
        window_days=int(summary["window_days"]),
        target_availability=float(summary["target_availability"]),
        observed_availability=float(summary["observed_availability"]),
        total_checks=int(summary["total_checks"]),
        successful_checks=int(summary["successful_checks"]),
        failed_checks=int(summary["failed_checks"]),
        average_latency_ms=None if summary["average_latency_ms"] is None else float(summary["average_latency_ms"]),
        oldest_observation=None if summary["oldest_observation"] is None else dict(summary["oldest_observation"]),
        latest_observation=None if summary["latest_observation"] is None else dict(summary["latest_observation"]),
        coverage_span_days=float(summary["coverage_span_days"]),
        latest_import=None if latest_import is None else dict(latest_import),
        failure_kinds=tuple(dict.fromkeys(failure_kinds)),
        missing_health_observations=missing_health_observations,
        insufficient_coverage_span=insufficient_coverage_span,
        missing_latest_import=missing_latest_import,
        failures=tuple(failures),
    )


def build_hosted_tenant_isolation_audit_report(
    settings: HostedRuntimeSettings,
    *,
    external_attestation_text: Optional[str] = None,
    external_attestation_source_path: Optional[Path] = None,
    extra_failures: tuple[str, ...] = (),
) -> HostedTenantIsolationAuditReport:
    attestation_text = (external_attestation_text or "").strip()
    attestation_complete = _hosted_tenant_attestation_complete(attestation_text)
    attestation_failures = _hosted_tenant_attestation_failures(attestation_text)
    attestation_fields = _parse_hosted_tenant_attestation_fields(attestation_text)
    attestation_evidence_sha256 = _resolve_hosted_tenant_evidence_sha256(
        attestation_fields.get("evidence_reference"),
        source_path=external_attestation_source_path,
    )
    missing_external_attestation = not bool(attestation_text)
    incomplete_external_attestation = bool(attestation_text) and not attestation_complete
    audit_suffix = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    first_email = f"tenant-a-{audit_suffix}@example.com"
    second_email = f"tenant-b-{audit_suffix}@example.com"
    first_page_id = f"page-a-{audit_suffix}"
    first_instagram_account_id = f"ig-a-{audit_suffix}"

    def fake_publish_executor(_job: HostedPublishJob) -> HostedPublishExecutionResult:
        return HostedPublishExecutionResult(
            published_media_id="ig-tenant-isolation-published",
            published_url="https://instagram.example/p/tenant-isolation",
            status_message="Tenant isolation smoke publish succeeded.",
        )

    app = create_hosted_api_app(
        db_path=settings.db_path,
        master_key=settings.master_key,
        publish_executor=fake_publish_executor,
        stripe_webhook_secret="whsec_local_tenant_isolation_audit",
    )
    with TestClient(app) as client:
        first = _require_smoke_response(
            client.post(
                "/api/accounts/signup",
                json={"email": first_email, "password": "correct-horse-battery"},
            ),
            step="first tenant signup",
        )
        second = _require_smoke_response(
            client.post(
                "/api/accounts/signup",
                json={"email": second_email, "password": "correct-horse-battery"},
            ),
            step="second tenant signup",
        )
        first_auth = {"Authorization": f"Bearer {first['api_token']}"}
        second_auth = {"Authorization": f"Bearer {second['api_token']}"}

        first_connect = _require_smoke_response(
            client.post(
                "/api/connect/meta",
                headers=first_auth,
                json={
                    "access_token": "ig-secret-token-a",
                    "page_id": first_page_id,
                    "instagram_account_id": first_instagram_account_id,
                    "status": "active",
                },
            ),
            step="first tenant meta connect",
        )
        _require_smoke_response(
            client.post(
                "/api/security/meta-token-rotate",
                headers=first_auth,
                json={"target_dek_version": 2, "note": "tenant isolation local audit"},
            ),
            step="first tenant key rotation",
        )
        upload = _require_smoke_response(
            client.post(
                "/api/media/uploads",
                headers=first_auth,
                json={
                    "items": [
                        {"filename": "a1.png", "content_base64": _smoke_png_base64(), "content_type": "image/png"},
                        {"filename": "a2.png", "content_base64": _smoke_png_base64(), "content_type": "image/png"},
                    ]
                },
            ),
            step="first tenant media upload",
        )
        draft = _require_smoke_response(
            client.post(
                "/api/drafts",
                headers=first_auth,
                json={"media_asset_ids": [item["asset_id"] for item in upload["items"]], "post_type": "carousel"},
            ),
            step="first tenant draft create",
        )
        draft_id = draft["draft_id"]
        cross_tenant_draft = client.get(f"/api/drafts/{draft_id}", headers=second_auth)
        cross_tenant_attempts = client.get(f"/api/drafts/{draft_id}/publish-attempts", headers=second_auth)
        _require_smoke_response(
            client.post(f"/api/drafts/{draft_id}/submit-review", headers=first_auth),
            step="submit review",
        )
        _require_smoke_response(
            client.post(f"/api/drafts/{draft_id}/approve-content", headers=first_auth, json={}),
            step="approve content",
        )
        _require_smoke_response(
            client.post(
                f"/api/drafts/{draft_id}/schedule",
                headers=first_auth,
                json={"scheduled_for": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")},
            ),
            step="schedule publish",
        )
        _require_smoke_response(
            client.post(f"/api/drafts/{draft_id}/approve-publish", headers=first_auth, json={}),
            step="approve publish",
        )
        queued = _require_smoke_response(
            client.post(
                f"/api/drafts/{draft_id}/publish",
                headers=first_auth,
                json={"execute": True, "meta_connection_id": first_connect["connection_id"]},
            ),
            step="queue publish",
        )
        _require_smoke_response(
            client.post("/api/worker/publish/run-once"),
            step="worker publish run",
        )
        first_runs = _require_smoke_response(client.get("/api/worker/publish/runs", headers=first_auth), step="first tenant worker runs")
        second_runs = _require_smoke_response(client.get("/api/worker/publish/runs", headers=second_auth), step="second tenant worker runs")
        first_status = _require_smoke_response(client.get("/api/worker/publish/status", headers=first_auth), step="first tenant worker status")
        second_status = _require_smoke_response(client.get("/api/worker/publish/status", headers=second_auth), step="second tenant worker status")
        first_keys = _require_smoke_response(client.get("/api/security/meta-token-keys", headers=first_auth), step="first tenant security status")
        second_keys = _require_smoke_response(client.get("/api/security/meta-token-keys", headers=second_auth), step="second tenant security status")

    local_checks = {
        "cross_tenant_draft_read_denied": cross_tenant_draft.status_code == 404,
        "cross_tenant_publish_attempts_denied": cross_tenant_attempts.status_code == 404,
        "first_tenant_worker_run_visible": first_runs.get("count") == 1
        and first_runs.get("items", [{}])[0].get("publish_attempt_id") == queued.get("publish_attempt_id"),
        "second_tenant_worker_runs_empty": second_runs.get("items") == [],
        "second_tenant_worker_status_empty": second_status.get("queued_attempt_count") == 0
        and second_status.get("due_attempt_count") == 0
        and second_status.get("latest_worker_run") is None,
        "first_tenant_rotation_visible": first_keys.get("active_dek_version") == 2 and len(first_keys.get("rotations", [])) == 1,
        "second_tenant_rotation_hidden": second_keys.get("active_dek_version") == 2 and second_keys.get("rotations") == [],
    }
    failures = list(extra_failures)
    failure_kinds: list[str] = []
    for key, passed in local_checks.items():
        if not passed:
            failure_kinds.append("local_checks_failed")
            failures.append(f"Local tenant-isolation check failed: {key}.")
    if missing_external_attestation:
        failure_kinds.append("missing_external_attestation")
        failures.append("External pen-test attestation is missing.")
    elif incomplete_external_attestation:
        failure_kinds.append("incomplete_external_attestation")
        failures.append("External pen-test attestation is incomplete.")
        failures.extend(attestation_failures)
    return HostedTenantIsolationAuditReport(
        generated_at=datetime.now(timezone.utc).isoformat(),
        db_path=settings.db_path.as_posix(),
        local_checks=local_checks,
        external_attestation_present=attestation_complete,
        external_attestation_sha256=(
            hashlib.sha256(attestation_text.encode("utf-8")).hexdigest() if attestation_text else None
        ),
        external_attestation_fields=attestation_fields,
        external_attestation_evidence_sha256=attestation_evidence_sha256,
        failure_kinds=tuple(dict.fromkeys(failure_kinds)),
        missing_external_attestation=missing_external_attestation,
        incomplete_external_attestation=incomplete_external_attestation,
        external_attestation_failures=tuple(attestation_failures),
        failures=tuple(failures),
    )


def build_hosted_tenant_isolation_audit_error_report(
    *,
    failure: str,
    db_path: str = "<unresolved>",
) -> HostedTenantIsolationAuditReport:
    return HostedTenantIsolationAuditReport(
        generated_at=datetime.now(timezone.utc).isoformat(),
        db_path=db_path,
        local_checks={},
        external_attestation_present=False,
        external_attestation_sha256=None,
        external_attestation_fields={},
        external_attestation_evidence_sha256=None,
        failure_kinds=("runtime_error",),
        missing_external_attestation=False,
        incomplete_external_attestation=False,
        external_attestation_failures=(),
        failures=(failure,),
    )


def render_hosted_tenant_isolation_audit_report(report: HostedTenantIsolationAuditReport) -> str:
    lines = [
        "Hosted Tenant Isolation Audit",
        f"ac11_3_status: {report.ac11_3_status}",
        f"local_checks_passed: {report.local_checks_passed}",
        f"external_attestation_present: {report.external_attestation_present}",
    ]
    for key, passed in sorted(report.local_checks.items()):
        lines.append(f"{key}: {passed}")
    if report.failures:
        lines.extend(f"- {failure}" for failure in report.failures)
    return "\n".join(lines)


def write_hosted_tenant_isolation_audit_report(report: HostedTenantIsolationAuditReport, output_path: Path) -> Path:
    destination = output_path.expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report.to_payload(), indent=2) + "\n", encoding="utf-8")
    return destination


def render_hosted_slo_audit_report(report: HostedSloAuditReport) -> str:
    lines = [
        "Hosted SLO Audit",
        f"ac11_5_status: {report.ac11_5_status}",
        f"window_days: {report.window_days}",
        f"target_availability: {report.target_availability}",
        f"observed_availability: {report.observed_availability}",
        f"total_checks: {report.total_checks}",
        f"failed_checks: {report.failed_checks}",
        f"coverage_span_days: {report.coverage_span_days:.2f}",
    ]
    if report.latest_import is not None:
        lines.append(f"latest_import_source_path: {report.latest_import.get('source_path')}")
        lines.append(f"latest_imported_count: {report.latest_import.get('imported_count')}")
    if report.failures:
        lines.extend(f"- {failure}" for failure in report.failures)
    return "\n".join(lines)


def write_hosted_slo_audit_report(report: HostedSloAuditReport, output_path: Path) -> Path:
    destination = output_path.expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report.to_payload(), indent=2) + "\n", encoding="utf-8")
    return destination


def write_hosted_meta_kms_audit_report(report: HostedMetaKmsAuditReport, output_path: Path) -> Path:
    destination = output_path.expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report.to_payload(), indent=2) + "\n", encoding="utf-8")
    return destination


def render_hosted_local_smoke_report(report: HostedLocalSmokeReport) -> str:
    return "\n".join(
        [
            "Hosted Local Smoke",
            f"passed: {report.passed}",
            f"account_email: {report.account_email}",
            f"draft_id: {report.draft_id}",
            f"publish_attempt_id: {report.publish_attempt_id}",
            f"worker_status: {report.worker_status}",
            f"final_draft_status: {report.final_draft_status}",
            f"publish_attempt_status: {report.publish_attempt_status}",
        ]
    )


def build_hosted_runtime_context(settings: HostedRuntimeSettings) -> HostedRuntimeContext:
    storage_root = resolve_hosted_media_storage_root(settings)
    publish_queue_mode, publish_queue_client = _resolve_publish_queue_runtime(settings)
    media_object_store_client = _resolve_media_object_store_client(settings)
    meta_key_provider = build_hosted_meta_key_provider(
        master_key=settings.master_key,
        active_meta_dek_version=settings.meta_active_dek_version,
        provider_reference=settings.meta_key_provider_reference,
        key_references=settings.meta_key_references or None,
        kms_client=_resolve_meta_kms_client(settings),
    )
    media_storage_provider = build_hosted_media_storage_provider(
        provider=settings.media_storage_mode,
        storage_root=storage_root,
        object_store_client=media_object_store_client,
        key_prefix=settings.media_storage_key_prefix,
    )
    publish_queue_broker = build_hosted_publish_queue_broker(
        provider=publish_queue_mode,
        queue_client=publish_queue_client,
        queue_name=settings.publish_queue_name,
    )
    return HostedRuntimeContext(
        storage_root=storage_root,
        meta_key_provider=meta_key_provider,
        media_storage_provider=media_storage_provider,
        publish_queue_broker=publish_queue_broker,
    )


def resolve_hosted_media_storage_root(settings: HostedRuntimeSettings) -> Path:
    if settings.media_storage_root is not None:
        return settings.media_storage_root
    return settings.db_path.parent / "hosted_uploads"


def _resolve_publish_queue_runtime(settings: HostedRuntimeSettings) -> tuple[str, Optional[Any]]:
    if settings.publish_queue_mode == "db_only":
        return ("db_only", None)
    if settings.publish_queue_mode == "redis_queue":
        return (
            "external_queue",
            build_redis_publish_queue_client(redis_url=_require_present(settings.redis_url, "redis_url")),
        )
    raise HostedApiError(f"Unsupported hosted publish queue mode: {settings.publish_queue_mode}")


def _resolve_media_object_store_client(settings: HostedRuntimeSettings) -> Optional[Any]:
    if settings.media_storage_mode == "local_filesystem":
        return None
    if settings.media_storage_mode != "managed_object_storage":
        raise HostedApiError(f"Unsupported hosted media storage mode: {settings.media_storage_mode}")
    return build_s3_object_store_client(
        bucket=_require_present(settings.media_bucket, "media_bucket"),
        region_name=_require_present(settings.media_region_name, "media_region_name"),
        endpoint_url=_require_present(settings.media_endpoint_url, "media_endpoint_url"),
        access_key_id=_require_present(settings.media_access_key_id, "media_access_key_id"),
        secret_access_key=_require_present(settings.media_secret_access_key, "media_secret_access_key"),
    )


def _resolve_meta_kms_client(settings: HostedRuntimeSettings) -> Optional[Any]:
    if settings.meta_kms_provider == "disabled":
        return None
    if settings.meta_kms_provider != "aws_kms":
        raise HostedApiError(f"Unsupported hosted Meta KMS provider: {settings.meta_kms_provider}")
    return build_aws_kms_client(
        region_name=settings.meta_kms_region_name,
        endpoint_url=settings.meta_kms_endpoint_url,
        access_key_id=settings.meta_kms_access_key_id,
        secret_access_key=settings.meta_kms_secret_access_key,
    )


def build_aws_kms_client(
    *,
    region_name: Optional[str] = None,
    endpoint_url: Optional[str] = None,
    access_key_id: Optional[str] = None,
    secret_access_key: Optional[str] = None,
) -> HostedAwsKmsClient:
    try:
        import boto3
    except Exception as error:
        raise HostedApiError("The boto3 package is required for hosted AWS KMS mode.") from error
    session_kwargs: dict[str, Any] = {}
    if access_key_id is not None:
        session_kwargs["aws_access_key_id"] = access_key_id
    if secret_access_key is not None:
        session_kwargs["aws_secret_access_key"] = secret_access_key
    if region_name is not None:
        session_kwargs["region_name"] = region_name
    session = boto3.session.Session(**session_kwargs)
    client_kwargs: dict[str, Any] = {}
    if endpoint_url is not None:
        client_kwargs["endpoint_url"] = endpoint_url
    return HostedAwsKmsClient(kms_client=session.client("kms", **client_kwargs))


def _require_smoke_response(response, *, step: str) -> dict[str, Any]:
    if response.status_code >= 400:
        detail: Any
        try:
            detail = response.json()
        except Exception:
            detail = response.text
        raise HostedApiError(f"Hosted local smoke failed during {step}: {detail}")
    payload = response.json()
    if not isinstance(payload, dict):
        raise HostedApiError(f"Hosted local smoke expected a JSON object during {step}.")
    return payload


def _smoke_png_base64() -> str:
    image = Image.new("RGB", (64, 48), color=(24, 48, 96))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("utf-8")


def _parse_key_reference_map(raw_value: Optional[str]) -> dict[int, str]:
    if raw_value is None or not str(raw_value).strip():
        return {}
    try:
        payload = json.loads(str(raw_value))
    except json.JSONDecodeError as error:
        raise HostedApiError(
            "POST_RELAY_HOSTED_META_KEY_REFERENCES_JSON must be valid JSON mapping DEK versions to key references."
        ) from error
    if not isinstance(payload, Mapping):
        raise HostedApiError(
            "POST_RELAY_HOSTED_META_KEY_REFERENCES_JSON must be a JSON object mapping DEK versions to key references."
        )
    parsed: dict[int, str] = {}
    for raw_version, raw_reference in payload.items():
        try:
            version = int(raw_version)
        except (TypeError, ValueError) as error:
            raise HostedApiError(f"Hosted Meta key reference version must be an integer; received {raw_version!r}.") from error
        if version < 1:
            raise HostedApiError(f"Hosted Meta key reference version must be >= 1; received {version}.")
        reference = str(raw_reference or "").strip()
        if not reference:
            raise HostedApiError(f"Hosted Meta key reference for version {version} must not be empty.")
        parsed[version] = reference
    return parsed


def _parse_optional_int(raw_value: Optional[str], *, minimum: int = 1) -> Optional[int]:
    if raw_value is None or str(raw_value).strip() == "":
        return None
    try:
        value = int(str(raw_value).strip())
    except ValueError as error:
        raise HostedApiError(f"Expected integer value but received {raw_value!r}.") from error
    if value < minimum:
        raise HostedApiError(f"Expected integer value >= {minimum} but received {value}.")
    return value


def _kms_encryption_context(context: Mapping[str, Any]) -> dict[str, str]:
    return {str(key): str(value) for key, value in context.items()}


def _read_env_file(env_file: Optional[Path]) -> dict[str, str]:
    if env_file is None or not env_file.exists():
        return {}
    values: dict[str, str] = {}
    for raw_line in env_file.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = _strip_optional_quotes(value.strip())
    return values


def _strip_optional_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _blank_to_none(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    stripped = str(value).strip()
    return stripped or None


def _optional_path(value: Optional[str]) -> Optional[Path]:
    normalized = _blank_to_none(value)
    return None if normalized is None else Path(normalized)


def _require_value(values: Mapping[str, str], key: str) -> str:
    normalized = _blank_to_none(values.get(key))
    if normalized is None:
        raise HostedApiError(f"{key} is required for hosted runtime configuration.")
    return normalized


def _require_present(value: Optional[str], field_name: str) -> str:
    if value is None:
        raise HostedApiError(f"Hosted runtime setting {field_name} is required.")
    return value


def _parse_bool(value: Optional[str], *, default: bool) -> bool:
    normalized = _blank_to_none(value)
    if normalized is None:
        return default
    lowered = normalized.lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise HostedApiError(f"Invalid boolean value: {value}")


def _parse_int(value: Optional[str], *, default: int, minimum: int) -> int:
    normalized = _blank_to_none(value)
    if normalized is None:
        return default
    try:
        parsed = int(normalized)
    except ValueError as error:
        raise HostedApiError(f"Invalid integer value: {value}") from error
    if parsed < minimum:
        raise HostedApiError(f"Integer value must be >= {minimum}; received {parsed}.")
    return parsed


def _parse_float(value: Optional[str], *, default: float, minimum: float) -> float:
    normalized = _blank_to_none(value)
    if normalized is None:
        return default
    try:
        parsed = float(normalized)
    except ValueError as error:
        raise HostedApiError(f"Invalid float value: {value}") from error
    if parsed < minimum:
        raise HostedApiError(f"Float value must be >= {minimum}; received {parsed}.")
    return parsed


def _iso_to_epoch_seconds(value: str) -> float:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.timestamp()


def _redact_url_secret(url: Optional[str]) -> str:
    if url is None:
        return "<none>"
    parsed = urlsplit(url)
    if "@" not in parsed.netloc:
        return url
    credentials, _, host = parsed.netloc.rpartition("@")
    username, separator, _password = credentials.partition(":")
    redacted_credentials = f"{username}{separator}***" if separator else "***"
    return urlunsplit((parsed.scheme, f"{redacted_credentials}@{host}", parsed.path, parsed.query, parsed.fragment))

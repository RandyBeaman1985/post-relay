from __future__ import annotations

from io import BytesIO
from pathlib import Path
import sys
import types

import base64
from datetime import datetime, timedelta, timezone
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from post_relay.hosted_api import HostedApiError
from post_relay.hosted_runtime import (
    build_aws_kms_client,
    bootstrap_hosted_runtime_from_settings,
    build_hosted_publish_executor,
    HostedRedisPublishQueueClient,
    HostedS3ObjectStoreClient,
    build_hosted_service_health_from_settings,
    build_redis_publish_queue_client,
    build_s3_object_store_client,
    create_hosted_api_app_from_settings,
    load_hosted_runtime_settings,
    run_hosted_local_smoke,
    run_hosted_publish_worker_loop,
    run_hosted_publish_worker_once_from_settings,
)
from post_relay.hosted_api import HostedPublishExecutionResult, HostedPublishJob


class FakeRedisClient:
    def __init__(self):
        self.sorted_sets: dict[str, dict[str, float]] = {}
        self.ping_calls = 0

    def zadd(self, key: str, mapping: dict[str, float]) -> None:
        bucket = self.sorted_sets.setdefault(key, {})
        bucket.update(mapping)

    def zrangebyscore(self, key: str, minimum: float, maximum: float, start: int = 0, num: int | None = None):
        bucket = self.sorted_sets.get(key, {})
        values = sorted(
            [(member, score) for member, score in bucket.items() if minimum <= score <= maximum],
            key=lambda item: (item[1], item[0]),
        )
        members = [item[0].encode("utf-8") for item in values]
        if num is None:
            return members[start:]
        return members[start : start + num]

    def zrem(self, key: str, member: str) -> int:
        bucket = self.sorted_sets.get(key, {})
        if member in bucket:
            del bucket[member]
            return 1
        return 0

    def zcount(self, key: str, minimum: float, maximum: float) -> int:
        bucket = self.sorted_sets.get(key, {})
        return sum(1 for score in bucket.values() if minimum <= score <= maximum)

    def zcard(self, key: str) -> int:
        return len(self.sorted_sets.get(key, {}))

    def ping(self) -> bool:
        self.ping_calls += 1
        return True


class FakeS3Client:
    def __init__(self):
        self.objects: dict[tuple[str, str], dict[str, object]] = {}
        self.head_bucket_calls: list[str] = []
        self.create_bucket_calls: list[str] = []
        self.fail_head_until_created = False
        self.created_buckets: set[str] = set()

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None) -> dict[str, object]:
        self.objects[(Bucket, Key)] = {"Body": Body, "ContentType": ContentType}
        return {"ETag": "fake"}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, object]:
        item = self.objects[(Bucket, Key)]
        return {"Body": BytesIO(item["Body"])}

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        self.objects.pop((Bucket, Key), None)

    def head_bucket(self, *, Bucket: str) -> None:
        self.head_bucket_calls.append(Bucket)
        if self.fail_head_until_created and Bucket not in self.created_buckets:
            raise FileNotFoundError(Bucket)

    def create_bucket(self, *, Bucket: str) -> None:
        self.create_bucket_calls.append(Bucket)
        self.created_buckets.add(Bucket)


class FakeKmsClient:
    def __init__(self):
        self.generated: list[dict[str, object]] = []

    def generate_data_key(self, *, key_reference: str, context: dict[str, object], length: int = 32) -> dict[str, bytes]:
        plaintext = bytes([7] * length)
        ciphertext = f"wrapped::{key_reference}::{context['account_id']}::{context['dek_version']}".encode("utf-8")
        self.generated.append(
            {
                "key_reference": key_reference,
                "context": dict(context),
                "ciphertext": ciphertext,
            }
        )
        return {"plaintext": plaintext, "ciphertext": ciphertext}

    def decrypt_data_key(self, *, key_reference: str, ciphertext: bytes, context: dict[str, object]) -> bytes:
        prefix = f"wrapped::{key_reference}::{context['account_id']}::{context['dek_version']}".encode("utf-8")
        if ciphertext != prefix:
            raise ValueError("ciphertext mismatch")
        return bytes([7] * 32)


def _png_base64() -> str:
    image = Image.new("RGB", (32, 24), color=(12, 34, 56))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("utf-8")


def test_load_hosted_runtime_settings_reads_env_file_and_allows_environment_override(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=file-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
                "POST_RELAY_HOSTED_PORT=9010",
                "POST_RELAY_HOSTED_BACKGROUND_WORKER_ENABLED=true",
                "POST_RELAY_HOSTED_PUBLISH_QUEUE_MODE=redis_queue",
                "POST_RELAY_HOSTED_REDIS_URL=redis://localhost:6379/2",
            ]
        )
    )

    settings = load_hosted_runtime_settings(
        env_file=env_file,
        environ={"POST_RELAY_HOSTED_PORT": "9022"},
    )

    assert settings.master_key == "file-master-key"
    assert settings.db_path == tmp_path / "hosted.sqlite"
    assert settings.port == 9022
    assert settings.background_worker_enabled is True
    assert settings.publish_queue_mode == "redis_queue"
    assert settings.redis_url == "redis://localhost:6379/2"


def test_load_hosted_runtime_settings_reads_external_kms_env(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=file-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
                "POST_RELAY_HOSTED_META_KMS_PROVIDER=aws_kms",
                "POST_RELAY_HOSTED_META_KEY_PROVIDER_REFERENCE=aws-kms://us-west-2/keyring/post-relay-meta",
                'POST_RELAY_HOSTED_META_KEY_REFERENCES_JSON={"1":"arn:aws:kms:us-west-2:123456789012:key/current","2":"arn:aws:kms:us-west-2:123456789012:key/next"}',
                "POST_RELAY_HOSTED_META_ACTIVE_DEK_VERSION=2",
                "POST_RELAY_HOSTED_META_KMS_REGION=us-west-2",
            ]
        )
    )

    settings = load_hosted_runtime_settings(env_file=env_file)

    assert settings.meta_kms_provider == "aws_kms"
    assert settings.meta_key_provider_reference == "aws-kms://us-west-2/keyring/post-relay-meta"
    assert settings.meta_key_references == {
        1: "arn:aws:kms:us-west-2:123456789012:key/current",
        2: "arn:aws:kms:us-west-2:123456789012:key/next",
    }
    assert settings.meta_active_dek_version == 2
    assert settings.meta_kms_region_name == "us-west-2"


def test_build_redis_publish_queue_client_requires_redis_dependency(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setitem(sys.modules, "redis", None)

    with pytest.raises(HostedApiError) as excinfo:
        build_redis_publish_queue_client(redis_url="redis://localhost:6379/0")

    assert "redis package is required" in str(excinfo.value)


def test_hosted_redis_publish_queue_client_round_trip():
    client = HostedRedisPublishQueueClient(redis_client=FakeRedisClient())

    client.enqueue_publish_attempt(
        queue_name="hosted-publish",
        attempt_id="attempt-1",
        available_at="2026-05-28T10:00:00+00:00",
    )
    client.enqueue_publish_attempt(
        queue_name="hosted-publish",
        attempt_id="attempt-2",
        available_at="2026-05-28T11:00:00+00:00",
    )

    assert client.queue_depth(queue_name="hosted-publish") == 2
    assert client.queue_depth(queue_name="hosted-publish", now="2026-05-28T10:30:00+00:00") == 1
    assert client.dequeue_publish_attempt(queue_name="hosted-publish", now="2026-05-28T10:30:00+00:00") == "attempt-1"
    assert client.dequeue_publish_attempt(queue_name="hosted-publish", now="2026-05-28T10:30:00+00:00") is None
    assert client.dequeue_publish_attempt(queue_name="hosted-publish", now="2026-05-28T11:30:00+00:00") == "attempt-2"
    client.healthcheck()


def test_build_s3_object_store_client_requires_boto3_dependency(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setitem(sys.modules, "boto3", None)

    with pytest.raises(HostedApiError) as excinfo:
        build_s3_object_store_client(
            bucket="post-relay-media",
            region_name="auto",
            endpoint_url="https://example.invalid",
            access_key_id="key",
            secret_access_key="secret",
        )

    assert "boto3 package is required" in str(excinfo.value)


def test_build_aws_kms_client_requires_boto3_dependency(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setitem(sys.modules, "boto3", None)

    with pytest.raises(HostedApiError) as excinfo:
        build_aws_kms_client(region_name="us-west-2")

    assert "boto3 package is required" in str(excinfo.value)


def test_hosted_s3_object_store_client_round_trip():
    client = HostedS3ObjectStoreClient(bucket="post-relay-media", s3_client=FakeS3Client())

    client.put_object("account/asset.png", b"png-bytes", content_type="image/png")
    assert client.get_object("account/asset.png") == b"png-bytes"
    client.healthcheck()
    client.delete_object("account/asset.png")
    assert client.s3_client.head_bucket_calls == ["post-relay-media"]


def test_create_hosted_api_app_from_settings_supports_runtime_bootstrap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_redis = FakeRedisClient()
    fake_s3 = FakeS3Client()
    monkeypatch.setattr(
        "post_relay.hosted_runtime.build_redis_publish_queue_client",
        lambda **_: HostedRedisPublishQueueClient(redis_client=fake_redis),
    )
    monkeypatch.setattr(
        "post_relay.hosted_runtime.build_s3_object_store_client",
        lambda **_: HostedS3ObjectStoreClient(bucket="post-relay-media", s3_client=fake_s3),
    )
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
                "POST_RELAY_HOSTED_MEDIA_STORAGE_MODE=managed_object_storage",
                "POST_RELAY_HOSTED_MEDIA_BUCKET=post-relay-media",
                "POST_RELAY_HOSTED_MEDIA_REGION=auto",
                "POST_RELAY_HOSTED_MEDIA_ENDPOINT_URL=https://r2.example.invalid",
                "POST_RELAY_HOSTED_MEDIA_ACCESS_KEY_ID=key",
                "POST_RELAY_HOSTED_MEDIA_SECRET_ACCESS_KEY=secret",
                "POST_RELAY_HOSTED_PUBLISH_QUEUE_MODE=redis_queue",
                "POST_RELAY_HOSTED_REDIS_URL=redis://localhost:6379/0",
                "POST_RELAY_HOSTED_BACKGROUND_WORKER_ENABLED=true",
            ]
        )
    )
    settings = load_hosted_runtime_settings(env_file=env_file)
    app = create_hosted_api_app_from_settings(settings)

    client = TestClient(app)
    live = client.get("/api/health/live")
    ready = client.get("/api/health/ready")

    assert live.status_code == 200
    assert ready.status_code == 200
    assert ready.json()["queue_ready"] is True
    assert ready.json()["storage_ready"] is True


def test_create_hosted_api_app_from_settings_supports_external_kms_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_kms = FakeKmsClient()
    monkeypatch.setattr(
        "post_relay.hosted_runtime.build_aws_kms_client",
        lambda **_: fake_kms,
    )
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
                "POST_RELAY_HOSTED_META_KMS_PROVIDER=aws_kms",
                "POST_RELAY_HOSTED_META_KEY_PROVIDER_REFERENCE=aws-kms://us-west-2/keyring/post-relay-meta",
                'POST_RELAY_HOSTED_META_KEY_REFERENCES_JSON={"1":"arn:aws:kms:us-west-2:123456789012:key/current"}',
                "POST_RELAY_HOSTED_META_ACTIVE_DEK_VERSION=1",
            ]
        )
    )
    settings = load_hosted_runtime_settings(env_file=env_file)
    app = create_hosted_api_app_from_settings(settings)
    client = TestClient(app)

    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    )
    signup_payload = signup.json()
    connect = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup_payload['api_token']}"},
        json={
            "access_token": "ig-secret-token-external-kms",
            "page_id": "page-a",
            "instagram_account_id": "ig-a",
            "status": "active",
        },
    )
    keys = client.get(
        "/api/security/meta-token-keys",
        headers={"Authorization": f"Bearer {signup_payload['api_token']}"},
    )

    assert connect.status_code == 200
    assert keys.status_code == 200
    assert keys.json()["provider_mode"] == "external_kms_envelope"
    assert keys.json()["provider_reference"] == "aws-kms://us-west-2/keyring/post-relay-meta"
    assert keys.json()["available_provider_versions"] == [1]
    assert fake_kms.generated


def test_build_hosted_service_health_from_settings_uses_runtime_bootstrap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_redis = FakeRedisClient()
    fake_s3 = FakeS3Client()
    monkeypatch.setattr(
        "post_relay.hosted_runtime.build_redis_publish_queue_client",
        lambda **_: HostedRedisPublishQueueClient(redis_client=fake_redis),
    )
    monkeypatch.setattr(
        "post_relay.hosted_runtime.build_s3_object_store_client",
        lambda **_: HostedS3ObjectStoreClient(bucket="post-relay-media", s3_client=fake_s3),
    )
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
                "POST_RELAY_HOSTED_MEDIA_STORAGE_MODE=managed_object_storage",
                "POST_RELAY_HOSTED_MEDIA_BUCKET=post-relay-media",
                "POST_RELAY_HOSTED_MEDIA_REGION=auto",
                "POST_RELAY_HOSTED_MEDIA_ENDPOINT_URL=https://r2.example.invalid",
                "POST_RELAY_HOSTED_MEDIA_ACCESS_KEY_ID=key",
                "POST_RELAY_HOSTED_MEDIA_SECRET_ACCESS_KEY=secret",
                "POST_RELAY_HOSTED_PUBLISH_QUEUE_MODE=redis_queue",
                "POST_RELAY_HOSTED_REDIS_URL=redis://localhost:6379/0",
            ]
        )
    )
    settings = load_hosted_runtime_settings(env_file=env_file)

    health = build_hosted_service_health_from_settings(settings)

    assert health["status"] == "ok"
    assert health["queue_ready"] is True
    assert health["storage_ready"] is True


def test_run_hosted_publish_worker_once_from_settings_processes_due_attempt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_redis = FakeRedisClient()
    fake_s3 = FakeS3Client()
    monkeypatch.setattr(
        "post_relay.hosted_runtime.build_redis_publish_queue_client",
        lambda **_: HostedRedisPublishQueueClient(redis_client=fake_redis),
    )
    monkeypatch.setattr(
        "post_relay.hosted_runtime.build_s3_object_store_client",
        lambda **_: HostedS3ObjectStoreClient(bucket="post-relay-media", s3_client=fake_s3),
    )
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
                "POST_RELAY_HOSTED_MEDIA_STORAGE_MODE=managed_object_storage",
                "POST_RELAY_HOSTED_MEDIA_BUCKET=post-relay-media",
                "POST_RELAY_HOSTED_MEDIA_REGION=auto",
                "POST_RELAY_HOSTED_MEDIA_ENDPOINT_URL=https://r2.example.invalid",
                "POST_RELAY_HOSTED_MEDIA_ACCESS_KEY_ID=key",
                "POST_RELAY_HOSTED_MEDIA_SECRET_ACCESS_KEY=secret",
                "POST_RELAY_HOSTED_PUBLISH_QUEUE_MODE=redis_queue",
                "POST_RELAY_HOSTED_REDIS_URL=redis://localhost:6379/0",
            ]
        )
    )
    settings = load_hosted_runtime_settings(env_file=env_file)
    app = create_hosted_api_app_from_settings(settings)
    client = TestClient(app)
    executed_attempts: list[str] = []

    def publish_executor(job: HostedPublishJob) -> HostedPublishExecutionResult:
        executed_attempts.append(job.attempt.id)
        return HostedPublishExecutionResult(
            published_media_id=f"media-{job.attempt.id}",
            published_url="https://instagram.example/p/runtime-worker",
            status_message="published by standalone runtime worker",
        )

    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    auth_header = {"Authorization": f"Bearer {signup['api_token']}"}
    client.post(
        "/api/connect/meta",
        headers=auth_header,
        json={
            "access_token": "ig-secret-token",
            "page_id": "page-a",
            "instagram_account_id": "ig-a",
            "status": "active",
        },
    )
    upload = client.post(
        "/api/media/uploads",
        headers=auth_header,
        json={"items": [{"filename": "runtime.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    )
    draft_id = client.post(
        "/api/drafts",
        headers=auth_header,
        json={"media_asset_ids": [upload.json()["items"][0]["asset_id"]], "post_type": "single_image"},
    ).json()["draft_id"]
    client.post(f"/api/drafts/{draft_id}/submit-review", headers=auth_header, json={"approved_by": "reviewer"})
    client.post(f"/api/drafts/{draft_id}/approve-content", headers=auth_header, json={"approved_by": "reviewer"})
    scheduled_for = datetime.now(timezone.utc) - timedelta(minutes=1)
    client.post(
        f"/api/drafts/{draft_id}/schedule",
        headers=auth_header,
        json={"scheduled_for": scheduled_for.isoformat(timespec="seconds")},
    )
    client.post(f"/api/drafts/{draft_id}/approve-publish", headers=auth_header, json={"approved_by": "reviewer"})
    queued = client.post(
        f"/api/drafts/{draft_id}/publish",
        headers=auth_header,
        json={"execute": True},
    )

    result = run_hosted_publish_worker_once_from_settings(settings, publish_executor=publish_executor)
    attempts = client.get("/api/publish-attempts", headers=auth_header)

    assert queued.status_code == 200
    assert result.processed_attempt_id == queued.json()["publish_attempt_id"]
    assert result.status == "published"
    assert executed_attempts == [queued.json()["publish_attempt_id"]]
    assert attempts.json()["items"][0]["status"] == "published"


def test_run_hosted_publish_worker_loop_processes_then_idles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_redis = FakeRedisClient()
    fake_s3 = FakeS3Client()
    monkeypatch.setattr(
        "post_relay.hosted_runtime.build_redis_publish_queue_client",
        lambda **_: HostedRedisPublishQueueClient(redis_client=fake_redis),
    )
    monkeypatch.setattr(
        "post_relay.hosted_runtime.build_s3_object_store_client",
        lambda **_: HostedS3ObjectStoreClient(bucket="post-relay-media", s3_client=fake_s3),
    )
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
                "POST_RELAY_HOSTED_MEDIA_STORAGE_MODE=managed_object_storage",
                "POST_RELAY_HOSTED_MEDIA_BUCKET=post-relay-media",
                "POST_RELAY_HOSTED_MEDIA_REGION=auto",
                "POST_RELAY_HOSTED_MEDIA_ENDPOINT_URL=https://r2.example.invalid",
                "POST_RELAY_HOSTED_MEDIA_ACCESS_KEY_ID=key",
                "POST_RELAY_HOSTED_MEDIA_SECRET_ACCESS_KEY=secret",
                "POST_RELAY_HOSTED_PUBLISH_QUEUE_MODE=redis_queue",
                "POST_RELAY_HOSTED_REDIS_URL=redis://localhost:6379/0",
            ]
        )
    )
    settings = load_hosted_runtime_settings(env_file=env_file)
    app = create_hosted_api_app_from_settings(settings)
    client = TestClient(app)
    executed_attempts: list[str] = []
    slept: list[float] = []

    def publish_executor(job: HostedPublishJob) -> HostedPublishExecutionResult:
        executed_attempts.append(job.attempt.id)
        return HostedPublishExecutionResult(
            published_media_id=f"media-{job.attempt.id}",
            published_url="https://instagram.example/p/runtime-loop",
            status_message="published by standalone runtime loop",
        )

    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    auth_header = {"Authorization": f"Bearer {signup['api_token']}"}
    client.post(
        "/api/connect/meta",
        headers=auth_header,
        json={
            "access_token": "ig-secret-token",
            "page_id": "page-a",
            "instagram_account_id": "ig-a",
            "status": "active",
        },
    )
    upload = client.post(
        "/api/media/uploads",
        headers=auth_header,
        json={"items": [{"filename": "runtime-loop.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    )
    draft_id = client.post(
        "/api/drafts",
        headers=auth_header,
        json={"media_asset_ids": [upload.json()["items"][0]["asset_id"]], "post_type": "single_image"},
    ).json()["draft_id"]
    client.post(f"/api/drafts/{draft_id}/submit-review", headers=auth_header, json={"approved_by": "reviewer"})
    client.post(f"/api/drafts/{draft_id}/approve-content", headers=auth_header, json={"approved_by": "reviewer"})
    scheduled_for = datetime.now(timezone.utc) - timedelta(minutes=1)
    client.post(
        f"/api/drafts/{draft_id}/schedule",
        headers=auth_header,
        json={"scheduled_for": scheduled_for.isoformat(timespec="seconds")},
    )
    client.post(f"/api/drafts/{draft_id}/approve-publish", headers=auth_header, json={"approved_by": "reviewer"})
    queued = client.post(
        f"/api/drafts/{draft_id}/publish",
        headers=auth_header,
        json={"execute": True},
    )

    summary = run_hosted_publish_worker_loop(
        settings,
        max_attempts=5,
        poll_interval_seconds=0.01,
        max_cycles=2,
        publish_executor=publish_executor,
        sleep_fn=lambda seconds: slept.append(seconds),
    )
    attempts = client.get("/api/publish-attempts", headers=auth_header)

    assert summary.total_cycles == 2
    assert summary.active_cycles == 1
    assert summary.idle_cycles == 1
    assert summary.total_processed_count == 1
    assert summary.last_result_status == "idle"
    assert executed_attempts == [queued.json()["publish_attempt_id"]]
    assert attempts.json()["items"][0]["status"] == "published"
    assert slept == [0.01]


def test_bootstrap_hosted_runtime_from_settings_initializes_db_and_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_redis = FakeRedisClient()
    fake_s3 = FakeS3Client()
    fake_s3.fail_head_until_created = True
    monkeypatch.setattr(
        "post_relay.hosted_runtime.build_redis_publish_queue_client",
        lambda **_: HostedRedisPublishQueueClient(redis_client=fake_redis),
    )
    monkeypatch.setattr(
        "post_relay.hosted_runtime.build_s3_object_store_client",
        lambda **_: HostedS3ObjectStoreClient(bucket="post-relay-media", s3_client=fake_s3),
    )
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
                "POST_RELAY_HOSTED_MEDIA_STORAGE_MODE=managed_object_storage",
                "POST_RELAY_HOSTED_MEDIA_BUCKET=post-relay-media",
                "POST_RELAY_HOSTED_MEDIA_REGION=auto",
                "POST_RELAY_HOSTED_MEDIA_ENDPOINT_URL=https://r2.example.invalid",
                "POST_RELAY_HOSTED_MEDIA_ACCESS_KEY_ID=key",
                "POST_RELAY_HOSTED_MEDIA_SECRET_ACCESS_KEY=secret",
                "POST_RELAY_HOSTED_PUBLISH_QUEUE_MODE=redis_queue",
                "POST_RELAY_HOSTED_REDIS_URL=redis://localhost:6379/0",
            ]
        )
    )
    settings = load_hosted_runtime_settings(env_file=env_file)

    report = bootstrap_hosted_runtime_from_settings(settings)

    assert report.ready is True
    assert report.db_initialized is True
    assert report.queue_ready is True
    assert report.storage_ready is True
    assert report.bucket_created is True
    assert fake_s3.create_bucket_calls == ["post-relay-media"]
    assert settings.db_path.exists()


def test_build_hosted_publish_executor_fake_success_mode_returns_local_safe_result(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
                "POST_RELAY_HOSTED_PUBLISH_EXECUTOR_MODE=fake_success",
            ]
        )
    )
    settings = load_hosted_runtime_settings(env_file=env_file)
    executor = build_hosted_publish_executor(settings)

    assert callable(executor)


def test_run_hosted_local_smoke_exercises_full_local_safe_path(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
                "POST_RELAY_HOSTED_PUBLISH_EXECUTOR_MODE=fake_success",
            ]
        )
    )
    settings = load_hosted_runtime_settings(env_file=env_file)

    report = run_hosted_local_smoke(settings)

    assert report.passed is True
    assert report.worker_status == "published"
    assert report.final_draft_status == "posted"
    assert report.publish_attempt_status == "published"
    assert report.account_email.startswith("smoke-")

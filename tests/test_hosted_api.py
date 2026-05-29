from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
from io import BytesIO
import json
from pathlib import Path
from time import sleep
from time import monotonic
import sys
import types
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from post_relay.db import connect_db, initialize_db
from post_relay.hosted_api import (
    HostedApiError,
    HostedPublishExecutionResult,
    HostedPublishJob,
    build_hosted_meta_key_provider,
    build_stripe_signature_header,
    create_account_with_session,
    create_hosted_api_app,
    decrypt_meta_access_token,
    list_meta_connections,
    process_stripe_webhook_event,
    purge_due_deleted_accounts,
    reconcile_account_billing_state,
    schedule_account_deletion,
    upsert_meta_connection,
)
from post_relay.meta_graph import MetaGraphRequestError


MASTER_KEY = "development-master-key-for-tests"
STRIPE_SECRET = "whsec_test_local_secret"


class FakeManagedObjectStore:
    def __init__(self):
        self.objects: dict[str, dict[str, Any]] = {}

    def put_object(self, key: str, content: bytes, *, content_type: str | None = None) -> dict[str, Any]:
        self.objects[key] = {
            "content": content,
            "content_type": content_type,
        }
        return {"key": key}

    def get_object(self, key: str) -> bytes:
        if key not in self.objects:
            raise FileNotFoundError(key)
        return self.objects[key]["content"]

    def delete_object(self, key: str) -> None:
        self.objects.pop(key, None)

    def healthcheck(self) -> None:
        return None


class FakeHostedKmsClient:
    def __init__(self):
        self.generated: list[dict[str, Any]] = []

    def generate_data_key(self, *, key_reference: str, context: dict[str, Any], length: int = 32) -> dict[str, bytes]:
        seed = hashlib.sha256(
            f"{key_reference}:{context['account_id']}:{context['dek_version']}:{len(self.generated)}".encode("utf-8")
        ).digest()
        plaintext = seed[:length]
        ciphertext = (
            b"wrapped::"
            + key_reference.encode("utf-8")
            + b"::"
            + context["account_id"].encode("utf-8")
            + b"::"
            + str(context["dek_version"]).encode("utf-8")
            + b"::"
            + plaintext.hex().encode("utf-8")
        )
        self.generated.append(
            {
                "key_reference": key_reference,
                "context": dict(context),
                "plaintext": plaintext,
                "ciphertext": ciphertext,
            }
        )
        return {"plaintext": plaintext, "ciphertext": ciphertext}

    def decrypt_data_key(self, *, key_reference: str, ciphertext: bytes, context: dict[str, Any]) -> bytes:
        expected_prefix = (
            b"wrapped::"
            + key_reference.encode("utf-8")
            + b"::"
            + context["account_id"].encode("utf-8")
            + b"::"
            + str(context["dek_version"]).encode("utf-8")
            + b"::"
        )
        if not ciphertext.startswith(expected_prefix):
            raise ValueError("ciphertext prefix mismatch")
        return bytes.fromhex(ciphertext[len(expected_prefix):].decode("utf-8"))


class FakeHostedPublishQueueClient:
    def __init__(self):
        self.messages: list[dict[str, Any]] = []

    def enqueue_publish_attempt(self, *, queue_name: str, attempt_id: str, available_at: str) -> None:
        self.messages.append(
            {
                "queue_name": queue_name,
                "attempt_id": attempt_id,
                "available_at": available_at,
            }
        )

    def dequeue_publish_attempt(self, *, queue_name: str, now: str) -> str | None:
        due_index = None
        for index, item in enumerate(self.messages):
            if item["queue_name"] != queue_name:
                continue
            if item["available_at"] <= now:
                due_index = index
                break
        if due_index is None:
            return None
        return str(self.messages.pop(due_index)["attempt_id"])

    def queue_depth(self, *, queue_name: str, now: str | None = None) -> int:
        if now is None:
            return sum(1 for item in self.messages if item["queue_name"] == queue_name)
        return sum(1 for item in self.messages if item["queue_name"] == queue_name and item["available_at"] <= now)

    def healthcheck(self) -> None:
        return None


def _client(
    tmp_path: Path,
    *,
    publish_executor=None,
    meta_keyring=None,
    active_meta_dek_version=None,
    meta_key_provider_reference=None,
    meta_key_references=None,
    meta_token_encryption_algorithm="pbkdf2_hmac_xor_v1",
    meta_oauth_app_id=None,
    meta_oauth_app_secret=None,
    meta_oauth_client_factory=None,
    worker_auth_token=None,
    background_worker_enabled=False,
    background_worker_poll_interval_seconds=30.0,
    background_worker_max_attempts=10,
    require_email_verification=False,
    email_delivery_mode="local_outbox",
    email_from_address=None,
    email_reply_to=None,
    email_api_key=None,
    email_sender=None,
    media_storage_mode="local_filesystem",
    media_object_store_client=None,
    media_storage_key_prefix=None,
    meta_kms_client=None,
    publish_queue_mode="db_only",
    publish_queue_client=None,
    publish_queue_name=None,
) -> TestClient:
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    connection.close()
    return TestClient(
        create_hosted_api_app(
            db_path=db_path,
            master_key=MASTER_KEY,
            meta_keyring=meta_keyring,
            active_meta_dek_version=active_meta_dek_version,
            meta_key_provider_reference=meta_key_provider_reference,
            meta_key_references=meta_key_references,
            meta_token_encryption_algorithm=meta_token_encryption_algorithm,
            meta_oauth_app_id=meta_oauth_app_id,
            meta_oauth_app_secret=meta_oauth_app_secret,
            meta_oauth_client_factory=meta_oauth_client_factory,
            stripe_webhook_secret=STRIPE_SECRET,
            worker_auth_token=worker_auth_token,
            publish_executor=publish_executor,
            background_worker_enabled=background_worker_enabled,
            background_worker_poll_interval_seconds=background_worker_poll_interval_seconds,
            background_worker_max_attempts=background_worker_max_attempts,
            require_email_verification=require_email_verification,
            email_delivery_mode=email_delivery_mode,
            email_from_address=email_from_address,
            email_reply_to=email_reply_to,
            email_api_key=email_api_key,
            email_sender=email_sender,
            media_storage_mode=media_storage_mode,
            media_object_store_client=media_object_store_client,
            media_storage_key_prefix=media_storage_key_prefix,
            meta_kms_client=meta_kms_client,
            publish_queue_mode=publish_queue_mode,
            publish_queue_client=publish_queue_client,
            publish_queue_name=publish_queue_name,
        )
    )


def _png_base64(size: tuple[int, int] = (32, 24), color: tuple[int, int, int] = (12, 34, 56)) -> str:
    image = Image.new("RGB", size, color=color)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("utf-8")


def test_hosted_api_signup_login_and_me_roundtrip(tmp_path: Path):
    client = _client(tmp_path)

    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    )
    login = client.post(
        "/api/accounts/login",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    )
    me = client.get(
        "/api/account/me",
        headers={"Authorization": f"Bearer {login.json()['api_token']}"},
    )

    assert signup.status_code == 200
    assert login.status_code == 200
    assert me.status_code == 200
    assert me.json()["email"] == "creator@example.com"
    assert me.json()["tier"] == "trial"
    assert me.json()["email_verified"] is False
    assert me.json()["meta_connection_count"] == 0


def test_hosted_api_email_verification_required_flow_blocks_hosted_work_until_confirmed(tmp_path: Path):
    client = _client(tmp_path, require_email_verification=True)

    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    )
    token = signup.json()["email_verification_token_preview"]
    auth_header = {"Authorization": f"Bearer {signup.json()['api_token']}"}

    blocked_upload = client.post(
        "/api/media/uploads",
        headers=auth_header,
        json={"items": [{"filename": "1.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    )
    confirm = client.post("/api/accounts/verify-email/confirm", json={"token": token})
    me = client.get("/api/account/me", headers=auth_header)
    allowed_upload = client.post(
        "/api/media/uploads",
        headers=auth_header,
        json={"items": [{"filename": "1.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    )

    assert signup.status_code == 200
    assert signup.json()["email_verification_required"] is True
    assert signup.json()["email_verified"] is False
    assert blocked_upload.status_code == 403
    assert "Email verification required" in blocked_upload.json()["detail"]
    assert confirm.status_code == 200
    assert confirm.json()["email_verified"] is True
    assert me.status_code == 200
    assert me.json()["email_verified"] is True
    assert allowed_upload.status_code == 200
    assert allowed_upload.json()["items"][0]["filename"] == "1.png"


def test_hosted_api_email_verification_request_supersedes_old_token(tmp_path: Path):
    client = _client(tmp_path, require_email_verification=True)

    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    )
    first_token = signup.json()["email_verification_token_preview"]
    auth_header = {"Authorization": f"Bearer {signup.json()['api_token']}"}

    resend = client.post("/api/accounts/verify-email/request", headers=auth_header)
    stale_confirm = client.post("/api/accounts/verify-email/confirm", json={"token": first_token})
    fresh_confirm = client.post(
        "/api/accounts/verify-email/confirm",
        json={"token": resend.json()["email_verification_token_preview"]},
    )

    assert resend.status_code == 200
    assert resend.json()["email_verification_token_preview"] != first_token
    assert stale_confirm.status_code == 409
    assert "replaced" in stale_confirm.json()["detail"]
    assert fresh_confirm.status_code == 200
    assert fresh_confirm.json()["email_verified"] is True


def test_hosted_api_signup_queues_verification_email_in_local_outbox(tmp_path: Path):
    client = _client(tmp_path, require_email_verification=True)

    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    )
    auth_header = {"Authorization": f"Bearer {signup.json()['api_token']}"}
    outbox = client.get("/api/account/email-outbox", headers=auth_header)

    assert signup.status_code == 200
    assert signup.json()["verification_email"]["delivery_mode"] == "local_outbox"
    assert signup.json()["verification_email"]["status"] == "queued"
    assert outbox.status_code == 200
    assert len(outbox.json()["items"]) == 1
    message = outbox.json()["items"][0]
    assert message["template_key"] == "verify_email"
    assert message["provider"] == "local_outbox"
    assert message["recipient_email"] == "creator@example.com"
    assert message["status"] == "queued"
    assert signup.json()["email_verification_token_preview"] in message["text_body"]
    assert "/api/accounts/verify-email/confirm" in message["text_body"]


def test_hosted_api_email_verification_request_queues_second_outbox_email(tmp_path: Path):
    client = _client(tmp_path, require_email_verification=True)

    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    )
    auth_header = {"Authorization": f"Bearer {signup.json()['api_token']}"}

    resend = client.post("/api/accounts/verify-email/request", headers=auth_header)
    outbox = client.get("/api/account/email-outbox", headers=auth_header)

    assert resend.status_code == 200
    assert resend.json()["verification_email"]["status"] == "queued"
    assert len(outbox.json()["items"]) == 2
    newest = outbox.json()["items"][0]
    older = outbox.json()["items"][1]
    assert newest["text_body"] != older["text_body"]
    assert resend.json()["email_verification_token_preview"] in newest["text_body"]


def test_hosted_api_verification_email_sender_marks_email_sent(tmp_path: Path):
    sent_messages: list[dict[str, object]] = []

    def fake_email_sender(message, provider):
        sent_messages.append(
            {
                "message_id": message.id,
                "provider": provider.provider,
                "recipient_email": message.recipient_email,
                "subject": message.subject,
            }
        )
        return {
            "provider_message_id": "email-provider-message-123",
            "status_detail": "Accepted by provider.",
        }

    client = _client(
        tmp_path,
        require_email_verification=True,
        email_delivery_mode="resend_api",
        email_from_address="Post Relay <noreply@example.com>",
        email_api_key="re_test_local",
        email_sender=fake_email_sender,
    )

    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    )
    auth_header = {"Authorization": f"Bearer {signup.json()['api_token']}"}
    outbox = client.get("/api/account/email-outbox", headers=auth_header)

    assert signup.status_code == 200
    assert signup.json()["verification_email"]["delivery_mode"] == "resend_api"
    assert signup.json()["verification_email"]["status"] == "sent"
    assert sent_messages == [
        {
            "message_id": outbox.json()["items"][0]["email_id"],
            "provider": "resend_api",
            "recipient_email": "creator@example.com",
            "subject": "Verify your Post Relay email",
        }
    ]
    assert outbox.status_code == 200
    assert outbox.json()["items"][0]["status"] == "sent"
    assert outbox.json()["items"][0]["provider_message_id"] == "email-provider-message-123"


def test_hosted_api_signup_sets_session_cookie_and_cookie_auth_works(tmp_path: Path):
    client = _client(tmp_path)

    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    )
    me = client.get("/api/account/me")

    assert signup.status_code == 200
    assert "post_relay_session=" in signup.headers["set-cookie"]
    assert me.status_code == 200
    assert me.json()["email"] == "creator@example.com"


def test_hosted_web_shell_redirects_when_logged_out_and_renders_dashboard_and_draft_page(tmp_path: Path):
    client = _client(tmp_path)

    logged_out = client.get("/app", follow_redirects=False)

    assert logged_out.status_code == 303
    assert logged_out.headers["location"] == "/app/login"

    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    )
    assert signup.status_code == 200

    upload = client.post(
        "/api/media/uploads",
        json={
            "items": [
                {
                    "filename": "kyoto.png",
                    "content_base64": _png_base64(),
                    "content_type": "image/png",
                }
            ]
        },
    )
    assert upload.status_code == 200
    asset_id = upload.json()["items"][0]["asset_id"]
    draft = client.post(
        "/api/drafts",
        json={"media_asset_ids": [asset_id], "post_type": "single_image", "caption": "Kyoto night"},
    )
    assert draft.status_code == 200
    draft_id = draft.json()["draft_id"]

    dashboard = client.get("/app")
    draft_page = client.get(f"/app/drafts/{draft_id}")

    assert dashboard.status_code == 200
    assert "Hosted Dashboard" in dashboard.text
    assert "create-draft-button" in dashboard.text
    assert "creator@example.com" in dashboard.text
    assert draft_page.status_code == 200
    assert f"Hosted Draft <span class=\"mono\">{draft_id}</span>" in draft_page.text
    assert "queue-publish-button" in draft_page.text


def test_hosted_api_logout_revokes_cookie_session_and_redirects_browser_shell(tmp_path: Path):
    client = _client(tmp_path)

    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    )
    assert signup.status_code == 200

    logout = client.post("/api/accounts/logout")
    me = client.get("/api/account/me")
    dashboard = client.get("/app", follow_redirects=False)

    assert logout.status_code == 200
    assert logout.json()["status"] == "ok"
    assert me.status_code == 401
    assert dashboard.status_code == 303
    assert dashboard.headers["location"] == "/app/login"


def test_hosted_api_health_live_and_ready(tmp_path: Path):
    client = _client(tmp_path)

    live = client.get("/api/health/live")
    ready = client.get("/api/health/ready")
    summary = client.get("/api/health/slo-summary")

    assert live.status_code == 200
    assert live.json()["status"] == "ok"
    assert live.json()["service"] == "hosted_api"
    assert ready.status_code == 200
    assert ready.json()["status"] == "ok"
    assert ready.json()["service"] == "hosted_api"
    assert ready.json()["db_ready"] is True
    assert ready.json()["storage_ready"] is True
    assert ready.json()["active_meta_dek_version"] == 1
    assert summary.status_code == 200
    assert summary.json()["window_days"] == 30
    assert summary.json()["target_availability"] == 0.995
    assert summary.json()["total_checks"] >= 1
    assert summary.json()["successful_checks"] >= 1
    assert summary.json()["failed_checks"] == 0
    assert summary.json()["observed_availability"] == 1.0
    assert summary.json()["latest_observation"]["status"] == "ok"


def test_hosted_api_health_ready_failure_is_recorded_in_slo_summary(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    connection.close()
    client = TestClient(
        create_hosted_api_app(
            db_path=db_path,
            master_key=MASTER_KEY,
            stripe_webhook_secret=STRIPE_SECRET,
            storage_root=tmp_path / "missing-parent" / "nested" / "uploads",
        )
    )

    ready = client.get("/api/health/ready")
    summary = client.get("/api/health/slo-summary")

    assert ready.status_code == 503
    assert "readiness failed" in ready.json()["detail"]
    assert summary.status_code == 200
    assert summary.json()["total_checks"] == 1
    assert summary.json()["successful_checks"] == 0
    assert summary.json()["failed_checks"] == 1
    assert summary.json()["observed_availability"] == 0.0
    assert summary.json()["latest_observation"]["status"] == "fail"


def test_hosted_api_slo_summary_excludes_observations_outside_window(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    now = datetime.now(timezone.utc)
    stale_checked_at = (now - timedelta(days=40)).isoformat(timespec="seconds")
    fresh_fail_checked_at = (now - timedelta(days=2)).isoformat(timespec="seconds")
    fresh_ok_checked_at = (now - timedelta(days=1)).isoformat(timespec="seconds")
    connection.execute(
        """
        insert into hosted_service_health_observations (status, detail, latency_ms, checked_at)
        values ('ok', 'stale ok', 10, ?)
        """,
        (stale_checked_at,),
    )
    connection.execute(
        """
        insert into hosted_service_health_observations (status, detail, latency_ms, checked_at)
        values ('fail', 'fresh fail', 20, ?)
        """,
        (fresh_fail_checked_at,),
    )
    connection.execute(
        """
        insert into hosted_service_health_observations (status, detail, latency_ms, checked_at)
        values ('ok', 'fresh ok', 30, ?)
        """,
        (fresh_ok_checked_at,),
    )
    connection.commit()
    client = TestClient(
        create_hosted_api_app(
            db_path=db_path,
            master_key=MASTER_KEY,
            stripe_webhook_secret=STRIPE_SECRET,
        )
    )

    summary = client.get("/api/health/slo-summary?window_days=30")

    assert summary.status_code == 200
    assert summary.json()["window_days"] == 30
    assert summary.json()["total_checks"] == 2
    assert summary.json()["successful_checks"] == 1
    assert summary.json()["failed_checks"] == 1
    assert summary.json()["observed_availability"] == 0.5
    assert summary.json()["latest_observation"]["detail"] == "fresh ok"


def test_hosted_api_duplicate_signup_and_invalid_login_are_rejected(tmp_path: Path):
    client = _client(tmp_path)
    first = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    )
    duplicate = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    )
    invalid_login = client.post(
        "/api/accounts/login",
        json={"email": "creator@example.com", "password": "wrong-password"},
    )

    assert first.status_code == 200
    assert duplicate.status_code == 409
    assert invalid_login.status_code == 401


def test_meta_connection_storage_is_encrypted_and_decryptable(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    account, _session = create_account_with_session(
        connection,
        email="creator@example.com",
        password="correct-horse-battery",
    )

    saved = upsert_meta_connection(
        connection,
        account_id=account.id,
        account_tier=account.tier,
        access_token="ig-secret-token",
        page_id="page-123",
        instagram_account_id="ig-123",
        status="active",
        master_key=MASTER_KEY,
    )

    assert b"ig-secret-token" not in saved.encrypted_token
    assert saved.encryption_algorithm == "pbkdf2_hmac_xor_v1"
    assert decrypt_meta_access_token(saved.encrypted_token, account_id=account.id, master_key=MASTER_KEY) == "ig-secret-token"


def test_meta_connection_tampering_fails_integrity_check(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    account, _session = create_account_with_session(
        connection,
        email="creator@example.com",
        password="correct-horse-battery",
    )
    saved = upsert_meta_connection(
        connection,
        account_id=account.id,
        account_tier=account.tier,
        access_token="ig-secret-token",
        page_id="page-123",
        instagram_account_id="ig-123",
        status="active",
        master_key=MASTER_KEY,
    )

    payload = json.loads(saved.encrypted_token.decode("utf-8"))
    tag = payload["tag"]
    payload["tag"] = tag[:-1] + ("0" if tag[-1] != "0" else "1")
    tampered = json.dumps(payload, sort_keys=True).encode("utf-8")

    try:
        decrypt_meta_access_token(tampered, account_id=account.id, master_key=MASTER_KEY)
    except HostedApiError as error:
        assert "integrity verification" in str(error)
    else:
        raise AssertionError("tampered token should fail integrity verification")


def test_meta_connection_storage_supports_libsodium_secretbox_algorithm(tmp_path: Path, monkeypatch):
    class FakeEncryptedMessage:
        def __init__(self, ciphertext: bytes):
            self.ciphertext = ciphertext

    class FakeSecretBox:
        NONCE_SIZE = 24

        def __init__(self, key: bytes):
            self._key = key

        def encrypt(self, plaintext: bytes, nonce: bytes):
            stream = bytes(
                self._key[index % len(self._key)] ^ nonce[index % len(nonce)]
                for index in range(len(plaintext))
            )
            ciphertext = bytes(plaintext[index] ^ stream[index] for index in range(len(plaintext)))
            return FakeEncryptedMessage(ciphertext)

        def decrypt(self, ciphertext: bytes, nonce: bytes):
            stream = bytes(
                self._key[index % len(self._key)] ^ nonce[index % len(nonce)]
                for index in range(len(ciphertext))
            )
            return bytes(ciphertext[index] ^ stream[index] for index in range(len(ciphertext)))

    monkeypatch.setitem(sys.modules, "nacl.secret", types.SimpleNamespace(SecretBox=FakeSecretBox))

    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    account, _session = create_account_with_session(
        connection,
        email="creator@example.com",
        password="correct-horse-battery",
    )

    saved = upsert_meta_connection(
        connection,
        account_id=account.id,
        account_tier=account.tier,
        access_token="ig-secret-token",
        page_id="page-123",
        instagram_account_id="ig-123",
        status="active",
        master_key=MASTER_KEY,
        encryption_algorithm="libsodium_secretbox_v1",
    )

    payload = json.loads(saved.encrypted_token.decode("utf-8"))

    assert saved.encryption_algorithm == "libsodium_secretbox_v1"
    assert payload["alg"] == "libsodium_secretbox_v1"
    assert "tag" not in payload
    assert decrypt_meta_access_token(saved.encrypted_token, account_id=account.id, master_key=MASTER_KEY) == "ig-secret-token"


def test_hosted_api_connect_meta_is_tenant_isolated(tmp_path: Path):
    client = _client(tmp_path)

    first = client.post(
        "/api/accounts/signup",
        json={"email": "creator-a@example.com", "password": "correct-horse-battery"},
    ).json()
    second = client.post(
        "/api/accounts/signup",
        json={"email": "creator-b@example.com", "password": "correct-horse-battery"},
    ).json()

    connect = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={
            "access_token": "ig-secret-token-a",
            "page_id": "page-a",
            "instagram_account_id": "ig-a",
            "status": "active",
        },
    )
    first_list = client.get(
        "/api/meta/connections",
        headers={"Authorization": f"Bearer {first['api_token']}"},
    )
    second_list = client.get(
        "/api/meta/connections",
        headers={"Authorization": f"Bearer {second['api_token']}"},
    )

    assert connect.status_code == 200
    assert len(first_list.json()["items"]) == 1
    assert first_list.json()["items"][0]["instagram_account_id"] == "ig-a"
    assert second_list.status_code == 200
    assert second_list.json()["items"] == []


def test_hosted_api_meta_oauth_start_and_callback_connects_account(tmp_path: Path):
    class FakeOAuthClient:
        def __init__(self, config):
            self.config = config

        def exchange_oauth_authorization_code(self, *, code, redirect_uri):
            assert code == "oauth-code-123"
            assert redirect_uri == "https://postrelay.example/callback"
            return types.SimpleNamespace(
                access_token="oauth-user-token",
                token_type="bearer",
                expires_in=3600,
                expires_at=datetime(2026, 5, 20, 13, 0, 0, tzinfo=timezone.utc),
            )

        def discover_accounts(self):
            assert self.config.access_token == "oauth-user-token"
            return types.SimpleNamespace(
                pages=[
                    types.SimpleNamespace(
                        page_id="page-1",
                        page_name="Travel Page",
                        instagram_account_id="ig-1",
                        instagram_username="travel_creator",
                    )
                ]
            )

    client = _client(
        tmp_path,
        meta_oauth_app_id="app-id-123",
        meta_oauth_app_secret="app-secret-456",
        meta_oauth_client_factory=FakeOAuthClient,
    )
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    auth_header = {"Authorization": f"Bearer {signup['api_token']}"}

    start = client.get(
        "/api/connect/meta/oauth-start",
        params={"redirect_uri": "https://postrelay.example/callback"},
        headers=auth_header,
    )
    callback = client.post(
        "/api/connect/meta",
        headers=auth_header,
        json={
            "oauth_code": "oauth-code-123",
            "oauth_state": start.json()["state"],
            "redirect_uri": "https://postrelay.example/callback",
            "status": "active",
        },
    )
    connections = client.get("/api/meta/connections", headers=auth_header)

    assert start.status_code == 200
    assert "https://www.facebook.com" in start.json()["authorization_url"]
    assert "app-id-123" in start.json()["authorization_url"]
    assert callback.status_code == 200
    assert callback.json()["oauth_connected"] is True
    assert callback.json()["page_id"] == "page-1"
    assert callback.json()["instagram_account_id"] == "ig-1"
    assert callback.json()["discovered_page_name"] == "Travel Page"
    assert callback.json()["discovered_instagram_username"] == "travel_creator"
    assert connections.status_code == 200
    assert connections.json()["items"][0]["instagram_account_id"] == "ig-1"


def test_hosted_api_meta_oauth_callback_requires_selection_when_multiple_accounts_discovered(tmp_path: Path):
    class FakeOAuthClient:
        def __init__(self, config):
            self.config = config

        def exchange_oauth_authorization_code(self, *, code, redirect_uri):
            return types.SimpleNamespace(
                access_token="oauth-user-token",
                token_type="bearer",
                expires_in=3600,
                expires_at=datetime(2026, 5, 20, 13, 0, 0, tzinfo=timezone.utc),
            )

        def discover_accounts(self):
            return types.SimpleNamespace(
                pages=[
                    types.SimpleNamespace(
                        page_id="page-1",
                        page_name="Travel Page",
                        instagram_account_id="ig-1",
                        instagram_username="travel_creator",
                    ),
                    types.SimpleNamespace(
                        page_id="page-2",
                        page_name="Food Page",
                        instagram_account_id="ig-2",
                        instagram_username="food_creator",
                    ),
                ]
            )

    client = _client(
        tmp_path,
        meta_oauth_app_id="app-id-123",
        meta_oauth_app_secret="app-secret-456",
        meta_oauth_client_factory=FakeOAuthClient,
    )
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    auth_header = {"Authorization": f"Bearer {signup['api_token']}"}
    start = client.get(
        "/api/connect/meta/oauth-start",
        params={"redirect_uri": "https://postrelay.example/callback"},
        headers=auth_header,
    )

    ambiguous = client.post(
        "/api/connect/meta",
        headers=auth_header,
        json={
            "oauth_code": "oauth-code-123",
            "oauth_state": start.json()["state"],
            "redirect_uri": "https://postrelay.example/callback",
            "status": "active",
        },
    )
    selected = client.post(
        "/api/connect/meta",
        headers=auth_header,
        json={
            "oauth_code": "oauth-code-123",
            "oauth_state": start.json()["state"],
            "redirect_uri": "https://postrelay.example/callback",
            "page_id": "page-2",
            "instagram_account_id": "ig-2",
            "status": "active",
        },
    )

    assert ambiguous.status_code == 409
    assert "Multiple Meta Pages were discovered" in ambiguous.json()["detail"]
    assert selected.status_code == 200
    assert selected.json()["page_id"] == "page-2"
    assert selected.json()["instagram_account_id"] == "ig-2"


def test_hosted_api_meta_oauth_callback_rejects_reused_state(tmp_path: Path):
    class FakeOAuthClient:
        def __init__(self, config):
            self.config = config

        def exchange_oauth_authorization_code(self, *, code, redirect_uri):
            return types.SimpleNamespace(
                access_token="oauth-user-token",
                token_type="bearer",
                expires_in=3600,
                expires_at=datetime(2026, 5, 20, 13, 0, 0, tzinfo=timezone.utc),
            )

        def discover_accounts(self):
            return types.SimpleNamespace(
                pages=[
                    types.SimpleNamespace(
                        page_id="page-1",
                        page_name="Travel Page",
                        instagram_account_id="ig-1",
                        instagram_username="travel_creator",
                    )
                ]
            )

    client = _client(
        tmp_path,
        meta_oauth_app_id="app-id-123",
        meta_oauth_app_secret="app-secret-456",
        meta_oauth_client_factory=FakeOAuthClient,
    )
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    auth_header = {"Authorization": f"Bearer {signup['api_token']}"}
    start = client.get(
        "/api/connect/meta/oauth-start",
        params={"redirect_uri": "https://postrelay.example/callback"},
        headers=auth_header,
    )

    first = client.post(
        "/api/connect/meta",
        headers=auth_header,
        json={
            "oauth_code": "oauth-code-123",
            "oauth_state": start.json()["state"],
            "redirect_uri": "https://postrelay.example/callback",
            "status": "active",
        },
    )
    second = client.post(
        "/api/connect/meta",
        headers=auth_header,
        json={
            "oauth_code": "oauth-code-123",
            "oauth_state": start.json()["state"],
            "redirect_uri": "https://postrelay.example/callback",
            "status": "active",
        },
    )

    assert first.status_code == 200
    assert second.status_code == 409
    assert "already been used" in second.json()["detail"]


def test_hosted_api_account_me_reports_meta_connection_limit(tmp_path: Path):
    client = _client(tmp_path)

    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    me = client.get(
        "/api/account/me",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert me.status_code == 200
    assert me.json()["meta_connection_count"] == 0
    assert me.json()["meta_connection_limit"] == 1


def test_hosted_api_connect_meta_enforces_trial_connection_cap(tmp_path: Path):
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()

    first = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token-a",
            "page_id": "page-a",
            "instagram_account_id": "ig-a",
            "status": "active",
        },
    )
    second = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token-b",
            "page_id": "page-b",
            "instagram_account_id": "ig-b",
            "status": "active",
        },
    )

    assert first.status_code == 200
    assert second.status_code == 409
    assert "Meta connection quota reached for tier trial" in second.json()["detail"]


def test_hosted_api_connect_meta_allows_updates_while_at_cap(tmp_path: Path):
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()

    first = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token-a",
            "page_id": "page-a",
            "instagram_account_id": "ig-a",
            "status": "active",
        },
    )
    updated = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token-a-rotated",
            "page_id": "page-a-2",
            "instagram_account_id": "ig-a",
            "status": "reauth_required",
        },
    )
    listing = client.get(
        "/api/meta/connections",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert first.status_code == 200
    assert updated.status_code == 200
    assert updated.json()["connection_id"] == first.json()["connection_id"]
    assert updated.json()["page_id"] == "page-a-2"
    assert updated.json()["status"] == "reauth_required"
    assert listing.status_code == 200
    assert len(listing.json()["items"]) == 1


def test_hosted_api_meta_token_key_status_and_rotation(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()

    connect = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token",
            "page_id": "page-a",
            "instagram_account_id": "ig-a",
            "status": "active",
        },
    )
    before = client.get(
        "/api/security/meta-token-keys",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    rotate = client.post(
        "/api/security/meta-token-rotate",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"target_dek_version": 2, "note": "quarterly rotation"},
    )
    after = client.get(
        "/api/security/meta-token-keys",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    connection = connect_db(db_path)
    initialize_db(connection)
    saved = list_meta_connections(connection, account_id=signup["account_id"])[0]

    assert connect.status_code == 200
    assert before.status_code == 200
    assert before.json()["active_dek_version"] == 1
    assert before.json()["rotations"] == []
    assert rotate.status_code == 200
    assert rotate.json()["previous_dek_version"] == 1
    assert rotate.json()["target_dek_version"] == 2
    assert rotate.json()["rotated_connection_count"] == 1
    assert rotate.json()["note"] == "quarterly rotation"
    assert after.status_code == 200
    assert after.json()["active_dek_version"] == 2
    assert after.json()["rotation_compliance"]["max_rotation_age_days"] == 90
    assert after.json()["rotation_compliance"]["rotation_due"] is False
    assert after.json()["rotation_compliance"]["compliant"] is True
    assert [item["dek_version"] for item in after.json()["versions"]] == [1, 2]
    assert after.json()["versions"][0]["status"] == "retired"
    assert after.json()["versions"][1]["status"] == "active"
    assert after.json()["rotations"][0]["target_dek_version"] == 2
    assert saved.encryption_dek_version == 2
    assert decrypt_meta_access_token(saved.encrypted_token, account_id=signup["account_id"], master_key=MASTER_KEY) == "ig-secret-token"


def test_hosted_api_explicit_meta_keyring_bootstraps_active_version(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    client = _client(
        tmp_path,
        meta_keyring={1: "legacy-secret", 2: "quarterly-secret"},
        active_meta_dek_version=2,
        meta_key_provider_reference="aws-kms://us-west-2/keyring/post-relay-meta",
        meta_key_references={
            1: "arn:aws:kms:us-west-2:123456789012:key/legacy",
            2: "arn:aws:kms:us-west-2:123456789012:key/current",
        },
    )
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()

    connect = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token-keyring",
            "page_id": "page-a",
            "instagram_account_id": "ig-a",
            "status": "active",
        },
    )
    keys = client.get(
        "/api/security/meta-token-keys",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    connection = connect_db(db_path)
    initialize_db(connection)
    saved = list_meta_connections(connection, account_id=signup["account_id"])[0]

    assert connect.status_code == 200
    assert keys.status_code == 200
    assert keys.json()["provider_mode"] == "kms_backed_keyring"
    assert keys.json()["kms_backed"] is True
    assert keys.json()["provider_reference"] == "aws-kms://us-west-2/keyring/post-relay-meta"
    assert keys.json()["active_dek_version"] == 2
    assert keys.json()["available_provider_versions"] == [1, 2]
    assert keys.json()["available_provider_references"] == {
        "1": "arn:aws:kms:us-west-2:123456789012:key/legacy",
        "2": "arn:aws:kms:us-west-2:123456789012:key/current",
    }
    assert saved.encryption_dek_version == 2
    assert saved.encryption_provider_mode == "kms_backed_keyring"
    assert saved.encryption_key_reference == "arn:aws:kms:us-west-2:123456789012:key/current"
    key_provider = build_hosted_meta_key_provider(
        master_key="unused-different-master-key",
        meta_keyring={1: "legacy-secret", 2: "quarterly-secret"},
        active_meta_dek_version=2,
        provider_reference="aws-kms://us-west-2/keyring/post-relay-meta",
        key_references={
            1: "arn:aws:kms:us-west-2:123456789012:key/legacy",
            2: "arn:aws:kms:us-west-2:123456789012:key/current",
        },
    )
    assert decrypt_meta_access_token(
        saved.encrypted_token,
        account_id=signup["account_id"],
        master_key="unused-different-master-key",
        meta_key_provider=key_provider,
    ) == "ig-secret-token-keyring"


def test_hosted_api_explicit_meta_keyring_rejects_unknown_rotation_target(tmp_path: Path):
    client = _client(
        tmp_path,
        meta_keyring={1: "legacy-secret"},
        active_meta_dek_version=1,
    )
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()

    rotate = client.post(
        "/api/security/meta-token-rotate",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"target_dek_version": 2, "note": "missing key material"},
    )

    assert rotate.status_code == 409
    assert "configured hosted Meta keyring" in rotate.json()["detail"]


def test_hosted_api_kms_backed_keyring_requires_references_for_all_versions(tmp_path: Path):
    with pytest.raises(HostedApiError, match="references are missing"):
        create_hosted_api_app(
            db_path=tmp_path / "post_relay.sqlite",
            master_key=MASTER_KEY,
            meta_keyring={1: "legacy-secret", 2: "quarterly-secret"},
            active_meta_dek_version=2,
            meta_key_provider_reference="aws-kms://us-west-2/keyring/post-relay-meta",
            meta_key_references={1: "arn:aws:kms:us-west-2:123456789012:key/legacy"},
            stripe_webhook_secret=STRIPE_SECRET,
        )


def test_hosted_api_external_kms_provider_encrypts_without_local_keyring(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    kms_client = FakeHostedKmsClient()
    client = _client(
        tmp_path,
        active_meta_dek_version=1,
        meta_key_provider_reference="aws-kms://us-west-2/keyring/post-relay-meta",
        meta_key_references={
            1: "arn:aws:kms:us-west-2:123456789012:key/current",
        },
        meta_kms_client=kms_client,
    )
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()

    connect = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token-external-kms",
            "page_id": "page-a",
            "instagram_account_id": "ig-a",
            "status": "active",
        },
    )
    keys = client.get(
        "/api/security/meta-token-keys",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    connection = connect_db(db_path)
    initialize_db(connection)
    saved = list_meta_connections(connection, account_id=signup["account_id"])[0]
    payload = json.loads(saved.encrypted_token.decode("utf-8"))

    assert connect.status_code == 200
    assert keys.status_code == 200
    assert keys.json()["provider_mode"] == "external_kms_envelope"
    assert keys.json()["kms_backed"] is True
    assert keys.json()["available_provider_versions"] == [1]
    assert saved.encryption_provider_mode == "external_kms_envelope"
    assert saved.encryption_key_reference == "arn:aws:kms:us-west-2:123456789012:key/current"
    assert payload["key_reference"] == "arn:aws:kms:us-west-2:123456789012:key/current"
    assert "wrapped_root_key" in payload
    key_provider = build_hosted_meta_key_provider(
        master_key="unused-different-master-key",
        active_meta_dek_version=1,
        provider_reference="aws-kms://us-west-2/keyring/post-relay-meta",
        key_references={1: "arn:aws:kms:us-west-2:123456789012:key/current"},
        kms_client=kms_client,
    )
    assert decrypt_meta_access_token(
        saved.encrypted_token,
        account_id=signup["account_id"],
        master_key="unused-different-master-key",
        meta_key_provider=key_provider,
    ) == "ig-secret-token-external-kms"


def test_hosted_api_external_kms_provider_rotation_rewraps_key_reference(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    kms_client = FakeHostedKmsClient()
    client = _client(
        tmp_path,
        active_meta_dek_version=1,
        meta_key_provider_reference="aws-kms://us-west-2/keyring/post-relay-meta",
        meta_key_references={
            1: "arn:aws:kms:us-west-2:123456789012:key/legacy",
            2: "arn:aws:kms:us-west-2:123456789012:key/current",
        },
        meta_kms_client=kms_client,
    )
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token-external-kms",
            "page_id": "page-a",
            "instagram_account_id": "ig-a",
            "status": "active",
        },
    )

    rotate = client.post(
        "/api/security/meta-token-rotate",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"target_dek_version": 2, "note": "quarterly external kms rotation"},
    )

    connection = connect_db(db_path)
    initialize_db(connection)
    saved = list_meta_connections(connection, account_id=signup["account_id"])[0]
    payload = json.loads(saved.encrypted_token.decode("utf-8"))
    key_provider = build_hosted_meta_key_provider(
        master_key="unused-different-master-key",
        active_meta_dek_version=2,
        provider_reference="aws-kms://us-west-2/keyring/post-relay-meta",
        key_references={
            1: "arn:aws:kms:us-west-2:123456789012:key/legacy",
            2: "arn:aws:kms:us-west-2:123456789012:key/current",
        },
        kms_client=kms_client,
    )

    assert rotate.status_code == 200
    assert saved.encryption_dek_version == 2
    assert saved.encryption_provider_mode == "external_kms_envelope"
    assert saved.encryption_key_reference == "arn:aws:kms:us-west-2:123456789012:key/current"
    assert payload["key_reference"] == "arn:aws:kms:us-west-2:123456789012:key/current"
    assert decrypt_meta_access_token(
        saved.encrypted_token,
        account_id=signup["account_id"],
        master_key="unused-different-master-key",
        meta_key_provider=key_provider,
    ) == "ig-secret-token-external-kms"


def test_hosted_api_external_kms_requires_key_references(tmp_path: Path):
    with pytest.raises(HostedApiError, match="requires versioned key references"):
        create_hosted_api_app(
            db_path=tmp_path / "post_relay.sqlite",
            master_key=MASTER_KEY,
            active_meta_dek_version=1,
            meta_key_provider_reference="aws-kms://us-west-2/keyring/post-relay-meta",
            meta_kms_client=FakeHostedKmsClient(),
            stripe_webhook_secret=STRIPE_SECRET,
        )


def test_hosted_api_libsodium_algorithm_requires_pynacl(tmp_path: Path, monkeypatch):
    monkeypatch.delitem(sys.modules, "nacl.secret", raising=False)

    client = _client(tmp_path, meta_token_encryption_algorithm="libsodium_secretbox_v1")
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()

    connect = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token",
            "page_id": "page-a",
            "instagram_account_id": "ig-a",
            "status": "active",
        },
    )

    assert connect.status_code == 409
    assert "PyNaCl is required" in connect.json()["detail"]


def test_hosted_api_new_meta_connections_use_latest_active_dek_version(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    client.post(
        "/api/security/meta-token-rotate",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"target_dek_version": 3, "note": "pre-rotate"},
    )

    connect = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token-new",
            "page_id": "page-b",
            "instagram_account_id": "ig-b",
            "status": "active",
        },
    )

    connection = connect_db(db_path)
    initialize_db(connection)
    saved = list_meta_connections(connection, account_id=signup["account_id"])[0]

    assert connect.status_code == 200
    assert saved.encryption_dek_version == 3
    assert decrypt_meta_access_token(saved.encrypted_token, account_id=signup["account_id"], master_key=MASTER_KEY) == "ig-secret-token-new"


def test_hosted_api_meta_token_key_status_reports_overdue_rotation(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()

    connection = connect_db(db_path)
    initialize_db(connection)
    stale_time = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat(timespec="seconds")
    connection.execute(
        "update hosted_meta_key_versions set activated_at = ? where dek_version = 1",
        (stale_time,),
    )
    connection.commit()

    keys = client.get(
        "/api/security/meta-token-keys",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert keys.status_code == 200
    assert keys.json()["active_dek_version"] == 1
    assert keys.json()["rotation_compliance"]["rotation_due"] is True
    assert keys.json()["rotation_compliance"]["compliant"] is False
    assert keys.json()["rotation_compliance"]["active_version_age_days"] >= 120


def test_hosted_api_connect_meta_enforces_pro_connection_cap(tmp_path: Path):
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    checkout_payload = {
        "id": "evt_checkout_pro",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "customer": "cus_pro_123",
                "subscription": "sub_pro_123",
                "metadata": {"account_id": signup["account_id"], "tier": "pro"},
            }
        },
    }
    checkout_bytes = json.dumps(checkout_payload, sort_keys=True).encode("utf-8")
    checkout_header = build_stripe_signature_header(
        checkout_bytes,
        webhook_secret=STRIPE_SECRET,
        timestamp=1_717_100_000,
    )
    checkout = client.post(
        "/api/billing/webhooks/stripe",
        content=checkout_bytes,
        headers={"Stripe-Signature": checkout_header, "Content-Type": "application/json"},
    )
    assert checkout.status_code == 200

    statuses: list[int] = []
    for suffix in ("a", "b", "c"):
        response = client.post(
            "/api/connect/meta",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
            json={
                "access_token": f"ig-secret-token-{suffix}",
                "page_id": f"page-{suffix}",
                "instagram_account_id": f"ig-{suffix}",
                "status": "active",
            },
        )
        statuses.append(response.status_code)
    overflow = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token-d",
            "page_id": "page-d",
            "instagram_account_id": "ig-d",
            "status": "active",
        },
    )
    me = client.get(
        "/api/account/me",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert statuses == [200, 200, 200]
    assert overflow.status_code == 409
    assert "Meta connection quota reached for tier pro" in overflow.json()["detail"]
    assert me.status_code == 200
    assert me.json()["tier"] == "pro"
    assert me.json()["meta_connection_count"] == 3
    assert me.json()["meta_connection_limit"] == 3


def test_hosted_api_rejects_missing_or_invalid_bearer_token(tmp_path: Path):
    client = _client(tmp_path)
    missing = client.get("/api/account/me")
    invalid = client.get("/api/account/me", headers={"Authorization": "Bearer not-a-real-token"})

    assert missing.status_code == 401
    assert invalid.status_code == 401


def test_list_meta_connections_reads_only_requested_account(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    account_a, _ = create_account_with_session(connection, email="a@example.com", password="correct-horse-battery")
    account_b, _ = create_account_with_session(connection, email="b@example.com", password="correct-horse-battery")
    upsert_meta_connection(
        connection,
        account_id=account_a.id,
        account_tier=account_a.tier,
        access_token="token-a",
        page_id="page-a",
        instagram_account_id="ig-a",
        status="active",
        master_key=MASTER_KEY,
    )
    upsert_meta_connection(
        connection,
        account_id=account_b.id,
        account_tier=account_b.tier,
        access_token="token-b",
        page_id="page-b",
        instagram_account_id="ig-b",
        status="active",
        master_key=MASTER_KEY,
    )

    only_a = list_meta_connections(connection, account_id=account_a.id)

    assert len(only_a) == 1
    assert only_a[0].instagram_account_id == "ig-a"


def test_hosted_api_upload_list_and_download_roundtrip(tmp_path: Path):
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()

    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "items": [
                {
                    "filename": "kyoto-night.png",
                    "content_base64": _png_base64(),
                    "content_type": "image/png",
                }
            ]
        },
    )
    listing = client.get(
        "/api/media/assets",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert upload.status_code == 200
    assert listing.status_code == 200
    assert len(listing.json()["items"]) == 1
    asset = listing.json()["items"][0]
    assert asset["filename"] == "kyoto-night.png"
    assert asset["media_type"] == "image"
    assert asset["width"] == 32
    assert asset["height"] == 24

    download = client.get(asset["download_url"])

    assert download.status_code == 200
    assert download.headers["content-type"] == "image/png"
    assert len(download.content) > 0


def test_hosted_api_upload_download_roundtrip_with_managed_object_storage(tmp_path: Path):
    object_store = FakeManagedObjectStore()
    client = _client(
        tmp_path,
        media_storage_mode="managed_object_storage",
        media_object_store_client=object_store,
        media_storage_key_prefix="tenant-media",
    )
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()

    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "items": [
                {
                    "filename": "kyoto-night.png",
                    "content_base64": _png_base64(),
                    "content_type": "image/png",
                }
            ]
        },
    )
    listing = client.get(
        "/api/media/assets",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert upload.status_code == 200
    assert listing.status_code == 200
    assert len(object_store.objects) == 1
    stored_key = next(iter(object_store.objects))
    assert stored_key.startswith(f"tenant-media/{signup['account_id']}/")

    asset = listing.json()["items"][0]
    download = client.get(asset["download_url"])

    assert download.status_code == 200
    assert download.headers["content-type"] == "image/png"
    assert len(download.content) > 0


def test_hosted_api_onboarding_goal_roundtrip(tmp_path: Path):
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()

    saved = client.put(
        "/api/onboarding/goal",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "title": "Travel creator north star",
            "goal_statement": "Grow with saveable city-guide carousel posts.",
            "target_audience": "Travelers planning their first trip.",
            "content_pillars": ["city guides", "night walks"],
            "desired_cadence": "2 posts per week",
            "success_metrics": ["saves", "shares"],
            "strategy_notes": "Lead with practical route structure.",
            "constraints": ["avoid unverified claims"],
            "reviewed_by": "davey",
            "change_note": "initial onboarding",
        },
    )
    fetched = client.get(
        "/api/onboarding/goal",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert saved.status_code == 200
    assert fetched.status_code == 200
    assert fetched.json()["title"] == "Travel creator north star"
    assert fetched.json()["content_pillars"] == ["city guides", "night walks"]
    assert fetched.json()["success_metrics"] == ["saves", "shares"]


def test_hosted_api_create_and_get_draft_are_tenant_isolated(tmp_path: Path):
    client = _client(tmp_path)
    first = client.post(
        "/api/accounts/signup",
        json={"email": "creator-a@example.com", "password": "correct-horse-battery"},
    ).json()
    second = client.post(
        "/api/accounts/signup",
        json={"email": "creator-b@example.com", "password": "correct-horse-battery"},
    ).json()

    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={
            "items": [
                {"filename": "1.png", "content_base64": _png_base64((20, 20)), "content_type": "image/png"},
                {"filename": "2.png", "content_base64": _png_base64((21, 21)), "content_type": "image/png"},
            ]
        },
    )
    asset_ids = [item["asset_id"] for item in upload.json()["items"]]

    create = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={
            "media_asset_ids": asset_ids,
            "post_type": "carousel",
            "caption": "Kyoto lanterns",
        },
    )
    draft_id = create.json()["draft_id"]
    get_first = client.get(
        f"/api/drafts/{draft_id}",
        headers={"Authorization": f"Bearer {first['api_token']}"},
    )
    get_second = client.get(
        f"/api/drafts/{draft_id}",
        headers={"Authorization": f"Bearer {second['api_token']}"},
    )

    assert create.status_code == 200
    assert get_first.status_code == 200
    assert get_first.json()["post_type"] == "carousel"
    assert get_first.json()["caption"] == "Kyoto lanterns"
    assert [item["filename"] for item in get_first.json()["media"]] == ["1.png", "2.png"]
    assert get_second.status_code == 404


def test_hosted_api_lists_drafts_with_filters_limits_and_tenant_isolation(tmp_path: Path):
    client = _client(tmp_path)
    first = client.post(
        "/api/accounts/signup",
        json={"email": "creator-a@example.com", "password": "correct-horse-battery"},
    ).json()
    second = client.post(
        "/api/accounts/signup",
        json={"email": "creator-b@example.com", "password": "correct-horse-battery"},
    ).json()
    first_upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={
            "items": [
                {"filename": "1.png", "content_base64": _png_base64((20, 20)), "content_type": "image/png"},
                {"filename": "2.png", "content_base64": _png_base64((21, 21)), "content_type": "image/png"},
                {"filename": "3.png", "content_base64": _png_base64((22, 22)), "content_type": "image/png"},
            ]
        },
    ).json()
    second_upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {second['api_token']}"},
        json={"items": [{"filename": "9.png", "content_base64": _png_base64((25, 25)), "content_type": "image/png"}]},
    ).json()

    first_single = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={"media_asset_ids": [first_upload["items"][0]["asset_id"]], "caption": "Single"},
    ).json()
    first_carousel = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={
            "media_asset_ids": [
                first_upload["items"][1]["asset_id"],
                first_upload["items"][2]["asset_id"],
            ],
            "caption": "Carousel",
        },
    ).json()
    client.post(
        f"/api/drafts/{first_carousel['draft_id']}/submit-review",
        headers={"Authorization": f"Bearer {first['api_token']}"},
    )
    second_draft = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {second['api_token']}"},
        json={"media_asset_ids": [second_upload["items"][0]["asset_id"]], "caption": "Other tenant"},
    ).json()

    first_list = client.get(
        "/api/drafts",
        headers={"Authorization": f"Bearer {first['api_token']}"},
    )
    filtered = client.get(
        "/api/drafts?status=awaiting_review&post_type=carousel&limit=1",
        headers={"Authorization": f"Bearer {first['api_token']}"},
    )
    second_list = client.get(
        "/api/drafts",
        headers={"Authorization": f"Bearer {second['api_token']}"},
    )

    assert first_list.status_code == 200
    assert first_list.json()["count"] == 2
    assert {item["draft_id"] for item in first_list.json()["items"]} == {
        first_single["draft_id"],
        first_carousel["draft_id"],
    }
    assert filtered.status_code == 200
    assert filtered.json()["count"] == 1
    assert filtered.json()["items"][0]["draft_id"] == first_carousel["draft_id"]
    assert filtered.json()["items"][0]["status"] == "awaiting_review"
    assert filtered.json()["items"][0]["post_type"] == "carousel"
    assert second_list.status_code == 200
    assert second_list.json()["count"] == 1
    assert second_list.json()["items"][0]["draft_id"] == second_draft["draft_id"]


def test_hosted_api_rejects_cross_tenant_draft_asset_references(tmp_path: Path):
    client = _client(tmp_path)
    first = client.post(
        "/api/accounts/signup",
        json={"email": "creator-a@example.com", "password": "correct-horse-battery"},
    ).json()
    second = client.post(
        "/api/accounts/signup",
        json={"email": "creator-b@example.com", "password": "correct-horse-battery"},
    ).json()

    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={
            "items": [
                {"filename": "1.png", "content_base64": _png_base64(), "content_type": "image/png"},
            ]
        },
    )
    asset_id = upload.json()["items"][0]["asset_id"]

    create = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {second['api_token']}"},
        json={"media_asset_ids": [asset_id], "post_type": "single_image"},
    )

    assert create.status_code == 409
    assert "cross-tenant" in create.json()["detail"]


def test_hosted_api_rejects_invalid_upload_payloads(tmp_path: Path):
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()

    invalid_base64 = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"items": [{"filename": "bad.png", "content_base64": "%%%%", "content_type": "image/png"}]},
    )
    invalid_extension = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "items": [
                {
                    "filename": "bad.txt",
                    "content_base64": base64.b64encode(b"plain text").decode("utf-8"),
                    "content_type": "text/plain",
                }
            ]
        },
    )

    assert invalid_base64.status_code == 409
    assert invalid_extension.status_code == 409


def test_hosted_api_publish_requires_active_meta_connection(tmp_path: Path):
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"items": [{"filename": "1.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    )
    draft = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"media_asset_ids": [upload.json()["items"][0]["asset_id"]]},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/submit-review",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/approve-content",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/schedule",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"scheduled_for": "2026-06-01T09:30:00-07:00"},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/approve-publish",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={},
    )

    publish = client.post(
        f"/api/drafts/{draft.json()['draft_id']}/publish",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"execute": True},
    )

    assert publish.status_code == 409
    assert "active Meta connection" in publish.json()["detail"]


def test_hosted_api_publish_validates_and_queues_with_meta_connection(tmp_path: Path):
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    connect = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token",
            "page_id": "page-1",
            "instagram_account_id": "ig-1",
            "status": "active",
        },
    )
    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"items": [{"filename": "1.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    )
    draft = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"media_asset_ids": [upload.json()["items"][0]["asset_id"]]},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/submit-review",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/approve-content",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"approved_by": "davey"},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/schedule",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"scheduled_for": "2026-06-01T09:30:00-07:00"},
    )

    validated = client.post(
        f"/api/drafts/{draft.json()['draft_id']}/publish",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"execute": False},
    )
    ready = client.post(
        f"/api/drafts/{draft.json()['draft_id']}/approve-publish",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"approved_by": "davey", "notes": "ready"},
    )
    queued = client.post(
        f"/api/drafts/{draft.json()['draft_id']}/publish",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"execute": True, "meta_connection_id": connect.json()["connection_id"]},
    )

    assert validated.status_code == 200
    assert validated.json()["status"] == "validated"
    assert "no live Meta publish" in validated.json()["status_message"]
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready_to_publish"
    assert queued.status_code == 200
    assert queued.json()["status"] == "queued"
    assert queued.json()["instagram_account_id"] == "ig-1"
    assert len(queued.json()["media_urls"]) == 1


def test_hosted_api_lists_publish_attempts_and_worker_publishes_due_attempt(tmp_path: Path):
    executed_attempts: list[str] = []

    def fake_publish_executor(job: HostedPublishJob) -> HostedPublishExecutionResult:
        executed_attempts.append(job.attempt.id)
        return HostedPublishExecutionResult(
            published_media_id="ig-media-123",
            published_url="https://instagram.example/p/ig-media-123",
            status_message="Hosted publish worker completed fake publish.",
        )

    client = _client(tmp_path, publish_executor=fake_publish_executor)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    connect = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token",
            "page_id": "page-1",
            "instagram_account_id": "ig-1",
            "status": "active",
        },
    ).json()
    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"items": [{"filename": "1.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    ).json()
    draft = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"media_asset_ids": [upload["items"][0]["asset_id"]]},
    ).json()
    client.post(
        f"/api/drafts/{draft['draft_id']}/submit-review",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    client.post(
        f"/api/drafts/{draft['draft_id']}/approve-content",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"approved_by": "davey"},
    )
    client.post(
        f"/api/drafts/{draft['draft_id']}/schedule",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"scheduled_for": "2026-05-01T09:30:00+00:00"},
    )
    client.post(
        f"/api/drafts/{draft['draft_id']}/approve-publish",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"approved_by": "davey"},
    )
    queued = client.post(
        f"/api/drafts/{draft['draft_id']}/publish",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"execute": True, "meta_connection_id": connect["connection_id"]},
    )
    before_attempts = client.get(
        f"/api/drafts/{draft['draft_id']}/publish-attempts",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    worker = client.post("/api/worker/publish/run-once")
    after_attempts = client.get(
        f"/api/drafts/{draft['draft_id']}/publish-attempts",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    worker_runs = client.get(
        "/api/worker/publish/runs",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    draft_after = client.get(
        f"/api/drafts/{draft['draft_id']}",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    assets_after = client.get(
        "/api/media/assets",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert queued.status_code == 200
    assert before_attempts.status_code == 200
    assert before_attempts.json()["items"][0]["status"] == "queued"
    assert worker.status_code == 200
    assert worker.json() == {
        "processed_attempt_id": queued.json()["publish_attempt_id"],
        "status": "published",
        "detail": "Hosted publish worker completed fake publish.",
    }
    assert executed_attempts == [queued.json()["publish_attempt_id"]]
    assert after_attempts.status_code == 200
    assert after_attempts.json()["items"][0]["status"] == "published"
    assert after_attempts.json()["items"][0]["published_media_id"] == "ig-media-123"
    assert after_attempts.json()["items"][0]["published_url"] == "https://instagram.example/p/ig-media-123"
    assert worker_runs.status_code == 200
    assert worker_runs.json()["count"] == 1
    assert worker_runs.json()["items"][0]["publish_attempt_id"] == queued.json()["publish_attempt_id"]


def test_hosted_api_external_publish_queue_enqueues_and_worker_consumes_due_attempt(tmp_path: Path):
    executed_attempts: list[str] = []
    queue_client = FakeHostedPublishQueueClient()

    def publish_executor(job: HostedPublishJob) -> HostedPublishExecutionResult:
        executed_attempts.append(job.attempt.id)
        return HostedPublishExecutionResult(
            published_media_id=f"media-{job.attempt.id}",
            published_url="https://instagram.example/p/queued",
            status_message="published via external queue",
        )

    client = _client(
        tmp_path,
        publish_executor=publish_executor,
        publish_queue_mode="external_queue",
        publish_queue_client=queue_client,
        publish_queue_name="post-relay-publish",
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
        json={"items": [{"filename": "queue.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    )
    draft_id = client.post(
        "/api/drafts",
        headers=auth_header,
        json={"media_asset_ids": [upload.json()["items"][0]["asset_id"]], "post_type": "single_image"},
    ).json()["draft_id"]
    client.post(f"/api/drafts/{draft_id}/submit-review", headers=auth_header, json={"approved_by": "reviewer"})
    client.post(f"/api/drafts/{draft_id}/approve-content", headers=auth_header, json={"approved_by": "reviewer"})
    now = datetime.now(timezone.utc) - timedelta(minutes=1)
    client.post(
        f"/api/drafts/{draft_id}/schedule",
        headers=auth_header,
        json={"scheduled_for": now.isoformat(timespec="seconds")},
    )
    client.post(f"/api/drafts/{draft_id}/approve-publish", headers=auth_header, json={"approved_by": "reviewer"})

    queued = client.post(
        f"/api/drafts/{draft_id}/publish",
        headers=auth_header,
        json={"execute": True},
    )
    worker = client.post("/api/worker/publish/run-once")

    assert queued.status_code == 200
    assert queue_client.messages == []
    assert worker.status_code == 200
    assert worker.json()["processed_attempt_id"] == queued.json()["publish_attempt_id"]
    assert executed_attempts == [queued.json()["publish_attempt_id"]]


def test_hosted_api_external_publish_queue_leaves_future_attempt_pending(tmp_path: Path):
    queue_client = FakeHostedPublishQueueClient()
    client = _client(
        tmp_path,
        publish_queue_mode="external_queue",
        publish_queue_client=queue_client,
        publish_queue_name="post-relay-publish",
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
        json={"items": [{"filename": "future.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    )
    draft_id = client.post(
        "/api/drafts",
        headers=auth_header,
        json={"media_asset_ids": [upload.json()["items"][0]["asset_id"]], "post_type": "single_image"},
    ).json()["draft_id"]
    client.post(f"/api/drafts/{draft_id}/submit-review", headers=auth_header, json={"approved_by": "reviewer"})
    client.post(f"/api/drafts/{draft_id}/approve-content", headers=auth_header, json={"approved_by": "reviewer"})
    future_time = datetime.now(timezone.utc) + timedelta(minutes=30)
    client.post(
        f"/api/drafts/{draft_id}/schedule",
        headers=auth_header,
        json={"scheduled_for": future_time.isoformat(timespec="seconds")},
    )
    client.post(f"/api/drafts/{draft_id}/approve-publish", headers=auth_header, json={"approved_by": "reviewer"})

    queued = client.post(
        f"/api/drafts/{draft_id}/publish",
        headers=auth_header,
        json={"execute": True},
    )
    worker = client.post("/api/worker/publish/run-once")
    attempts = client.get("/api/publish-attempts?status=queued", headers=auth_header)
    draft_after = client.get(f"/api/drafts/{draft_id}", headers=auth_header)

    assert queued.status_code == 200
    assert len(queue_client.messages) == 1
    assert queue_client.messages[0]["attempt_id"] == queued.json()["publish_attempt_id"]
    assert worker.status_code == 200
    assert worker.json()["status"] == "idle"
    assert attempts.status_code == 200
    assert attempts.json()["count"] == 1
    assert attempts.json()["items"][0]["publish_attempt_id"] == queued.json()["publish_attempt_id"]
    assert attempts.json()["items"][0]["status"] == "queued"
    assert draft_after.status_code == 200
    assert draft_after.json()["status"] == "ready_to_publish"


def test_hosted_api_lists_account_publish_attempts_with_due_filter(tmp_path: Path):
    client = _client(tmp_path)
    first = client.post(
        "/api/accounts/signup",
        json={"email": "creator-a@example.com", "password": "correct-horse-battery"},
    ).json()
    second = client.post(
        "/api/accounts/signup",
        json={"email": "creator-b@example.com", "password": "correct-horse-battery"},
    ).json()
    first_connection = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={
            "access_token": "ig-secret-token-a",
            "page_id": "page-a",
            "instagram_account_id": "ig-a",
            "status": "active",
        },
    ).json()
    second_connection = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {second['api_token']}"},
        json={
            "access_token": "ig-secret-token-b",
            "page_id": "page-b",
            "instagram_account_id": "ig-b",
            "status": "active",
        },
    ).json()

    def queue_attempt(api_token: str, connection_id: str, filename: str, scheduled_for: str) -> dict:
        upload = client.post(
            "/api/media/uploads",
            headers={"Authorization": f"Bearer {api_token}"},
            json={"items": [{"filename": filename, "content_base64": _png_base64(), "content_type": "image/png"}]},
        ).json()
        draft = client.post(
            "/api/drafts",
            headers={"Authorization": f"Bearer {api_token}"},
            json={"media_asset_ids": [upload["items"][0]["asset_id"]]},
        ).json()
        client.post(
            f"/api/drafts/{draft['draft_id']}/submit-review",
            headers={"Authorization": f"Bearer {api_token}"},
        )
        client.post(
            f"/api/drafts/{draft['draft_id']}/approve-content",
            headers={"Authorization": f"Bearer {api_token}"},
            json={},
        )
        client.post(
            f"/api/drafts/{draft['draft_id']}/schedule",
            headers={"Authorization": f"Bearer {api_token}"},
            json={"scheduled_for": scheduled_for},
        )
        client.post(
            f"/api/drafts/{draft['draft_id']}/approve-publish",
            headers={"Authorization": f"Bearer {api_token}"},
            json={},
        )
        return client.post(
            f"/api/drafts/{draft['draft_id']}/publish",
            headers={"Authorization": f"Bearer {api_token}"},
            json={"execute": True, "meta_connection_id": connection_id},
        ).json()

    now = datetime.now(timezone.utc)
    due = queue_attempt(
        first["api_token"],
        first_connection["connection_id"],
        "due.png",
        (now - timedelta(minutes=10)).isoformat(timespec="seconds"),
    )
    future = queue_attempt(
        first["api_token"],
        first_connection["connection_id"],
        "future.png",
        (now + timedelta(minutes=10)).isoformat(timespec="seconds"),
    )
    second_due = queue_attempt(
        second["api_token"],
        second_connection["connection_id"],
        "second-due.png",
        (now - timedelta(minutes=5)).isoformat(timespec="seconds"),
    )

    all_first = client.get(
        "/api/publish-attempts?status=queued",
        headers={"Authorization": f"Bearer {first['api_token']}"},
    )
    due_first = client.get(
        "/api/publish-attempts?due_only=true",
        headers={"Authorization": f"Bearer {first['api_token']}"},
    )
    due_second = client.get(
        "/api/publish-attempts?due_only=true",
        headers={"Authorization": f"Bearer {second['api_token']}"},
    )
    invalid = client.get(
        "/api/publish-attempts?due_only=true&status=published",
        headers={"Authorization": f"Bearer {first['api_token']}"},
    )

    assert all_first.status_code == 200
    assert all_first.json()["count"] == 2
    assert {item["publish_attempt_id"] for item in all_first.json()["items"]} == {
        due["publish_attempt_id"],
        future["publish_attempt_id"],
    }
    assert due_first.status_code == 200
    assert due_first.json()["count"] == 1
    assert due_first.json()["items"][0]["publish_attempt_id"] == due["publish_attempt_id"]
    assert due_second.status_code == 200
    assert due_second.json()["count"] == 1
    assert due_second.json()["items"][0]["publish_attempt_id"] == second_due["publish_attempt_id"]
    assert invalid.status_code == 409


def test_hosted_api_worker_status_and_batch_process_multiple_due_attempts(tmp_path: Path):
    executed_attempts: list[str] = []

    def fake_publish_executor(job: HostedPublishJob) -> HostedPublishExecutionResult:
        executed_attempts.append(job.attempt.id)
        return HostedPublishExecutionResult(
            published_media_id=f"published-{len(executed_attempts)}",
            published_url=f"https://instagram.example/p/{len(executed_attempts)}",
            status_message=f"Processed {job.attempt.id}",
        )

    client = _client(tmp_path, publish_executor=fake_publish_executor)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    connect = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token",
            "page_id": "page-1",
            "instagram_account_id": "ig-1",
            "status": "active",
        },
    ).json()

    def queue_attempt(filename: str, scheduled_for: str) -> dict:
        upload = client.post(
            "/api/media/uploads",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
            json={"items": [{"filename": filename, "content_base64": _png_base64(), "content_type": "image/png"}]},
        ).json()
        draft = client.post(
            "/api/drafts",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
            json={"media_asset_ids": [upload["items"][0]["asset_id"]]},
        ).json()
        client.post(
            f"/api/drafts/{draft['draft_id']}/submit-review",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
        )
        client.post(
            f"/api/drafts/{draft['draft_id']}/approve-content",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
            json={},
        )
        client.post(
            f"/api/drafts/{draft['draft_id']}/schedule",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
            json={"scheduled_for": scheduled_for},
        )
        client.post(
            f"/api/drafts/{draft['draft_id']}/approve-publish",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
            json={},
        )
        publish = client.post(
            f"/api/drafts/{draft['draft_id']}/publish",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
            json={"execute": True, "meta_connection_id": connect["connection_id"]},
        ).json()
        return {"draft": draft, "publish": publish}

    now = datetime.now(timezone.utc)
    first = queue_attempt("first.png", (now - timedelta(minutes=15)).isoformat(timespec="seconds"))
    second = queue_attempt("second.png", (now - timedelta(minutes=5)).isoformat(timespec="seconds"))
    future = queue_attempt("future.png", (now + timedelta(minutes=10)).isoformat(timespec="seconds"))

    before_status = client.get(
        "/api/worker/publish/status",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    batch = client.post("/api/worker/publish/run-batch?max_attempts=2")
    after_status = client.get(
        "/api/worker/publish/status",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    runs = client.get(
        "/api/worker/publish/runs",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    attempts = client.get(
        "/api/publish-attempts?status=queued",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert before_status.status_code == 200
    assert before_status.json()["queued_attempt_count"] == 3
    assert before_status.json()["due_attempt_count"] == 2
    assert before_status.json()["next_due_attempt"]["publish_attempt_id"] == first["publish"]["publish_attempt_id"]
    assert before_status.json()["latest_worker_run"] is None
    assert batch.status_code == 200
    assert batch.json()["requested_max_attempts"] == 2
    assert batch.json()["processed_count"] == 2
    assert [item["processed_attempt_id"] for item in batch.json()["results"]] == [
        first["publish"]["publish_attempt_id"],
        second["publish"]["publish_attempt_id"],
    ]
    assert executed_attempts == [
        first["publish"]["publish_attempt_id"],
        second["publish"]["publish_attempt_id"],
    ]
    assert after_status.status_code == 200
    assert after_status.json()["queued_attempt_count"] == 1
    assert after_status.json()["due_attempt_count"] == 0
    assert after_status.json()["next_due_attempt"] is None
    assert after_status.json()["latest_worker_run"]["publish_attempt_id"] == second["publish"]["publish_attempt_id"]
    assert runs.status_code == 200
    assert runs.json()["count"] == 2
    assert {item["publish_attempt_id"] for item in runs.json()["items"]} == {
        first["publish"]["publish_attempt_id"],
        second["publish"]["publish_attempt_id"],
    }
    assert attempts.status_code == 200
    assert attempts.json()["count"] == 1
    assert attempts.json()["items"][0]["publish_attempt_id"] == future["publish"]["publish_attempt_id"]


def test_hosted_api_worker_claim_lease_blocks_duplicate_processing_until_expiry(tmp_path: Path):
    executed_attempts: list[str] = []

    def fake_publish_executor(job: HostedPublishJob) -> HostedPublishExecutionResult:
        executed_attempts.append(job.attempt.id)
        return HostedPublishExecutionResult(
            published_media_id="published-after-lease",
            published_url="https://instagram.example/p/after-lease",
            status_message="Processed after expired lease.",
        )

    db_path = tmp_path / "post_relay.sqlite"
    client = _client(tmp_path, publish_executor=fake_publish_executor)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    connect = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token",
            "page_id": "page-1",
            "instagram_account_id": "ig-1",
            "status": "active",
        },
    ).json()
    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"items": [{"filename": "lease.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    ).json()
    draft = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"media_asset_ids": [upload["items"][0]["asset_id"]]},
    ).json()
    client.post(
        f"/api/drafts/{draft['draft_id']}/submit-review",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    client.post(
        f"/api/drafts/{draft['draft_id']}/approve-content",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={},
    )
    client.post(
        f"/api/drafts/{draft['draft_id']}/schedule",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"scheduled_for": "2026-05-01T09:30:00+00:00"},
    )
    client.post(
        f"/api/drafts/{draft['draft_id']}/approve-publish",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={},
    )
    queued = client.post(
        f"/api/drafts/{draft['draft_id']}/publish",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"execute": True, "meta_connection_id": connect["connection_id"]},
    ).json()

    connection = connect_db(db_path)
    initialize_db(connection)
    future_claim_expiry = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(timespec="seconds")
    stale_claim_expiry = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds")
    connection.execute(
        """
        update hosted_publish_attempts
        set claim_worker_id = ?, claimed_at = ?, claim_expires_at = ?
        where id = ?
        """,
        (
            "worker-already-running",
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            future_claim_expiry,
            queued["publish_attempt_id"],
        ),
    )
    connection.execute(
        "update hosted_drafts set status = ?, updated_at = ? where id = ?",
        (
            "posting",
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            draft["draft_id"],
        ),
    )
    connection.commit()

    status_claimed = client.get(
        "/api/worker/publish/status",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    idle = client.post("/api/worker/publish/run-once")

    connection.execute(
        "update hosted_publish_attempts set claim_expires_at = ? where id = ?",
        (stale_claim_expiry, queued["publish_attempt_id"]),
    )
    connection.commit()

    status_expired = client.get(
        "/api/worker/publish/status",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    draft_recovered = client.get(
        f"/api/drafts/{draft['draft_id']}",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert status_claimed.status_code == 200
    assert status_claimed.json()["queued_attempt_count"] == 1
    assert status_claimed.json()["claimed_attempt_count"] == 1
    assert status_claimed.json()["due_attempt_count"] == 0
    assert status_claimed.json()["next_due_attempt"] is None
    assert idle.status_code == 200
    assert idle.json()["status"] == "idle"
    assert executed_attempts == []
    assert status_expired.status_code == 200
    assert status_expired.json()["claimed_attempt_count"] == 0
    assert status_expired.json()["due_attempt_count"] == 1
    assert draft_recovered.status_code == 200
    assert draft_recovered.json()["status"] == "ready_to_publish"

    processed = client.post("/api/worker/publish/run-once")
    attempts_after = client.get(
        f"/api/drafts/{draft['draft_id']}/publish-attempts",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert processed.status_code == 200
    assert processed.json()["processed_attempt_id"] == queued["publish_attempt_id"]
    assert processed.json()["status"] == "published"
    assert executed_attempts == [queued["publish_attempt_id"]]
    assert attempts_after.status_code == 200
    assert attempts_after.json()["items"][0]["status"] == "published"
    assert attempts_after.json()["items"][0]["claim_worker_id"] is None
    assert attempts_after.json()["items"][0]["claimed_at"] is None
    assert attempts_after.json()["items"][0]["claim_expires_at"] is None


def test_hosted_api_smoke_new_user_can_upload_ten_photos_draft_carousel_and_publish(tmp_path: Path):
    def fake_publish_executor(_job: HostedPublishJob) -> HostedPublishExecutionResult:
        return HostedPublishExecutionResult(
            published_media_id="ig-carousel-published-1",
            published_url="https://instagram.example/p/carousel-1",
            status_message="Hosted carousel publish smoke succeeded.",
        )

    client = _client(tmp_path, publish_executor=fake_publish_executor)
    started = monotonic()

    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    )
    connect = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup.json()['api_token']}"},
        json={
            "access_token": "ig-secret-token",
            "page_id": "page-1",
            "instagram_account_id": "ig-1",
            "status": "active",
        },
    )
    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {signup.json()['api_token']}"},
        json={
            "items": [
                {
                    "filename": f"{index:02d}.png",
                    "content_base64": _png_base64((40 + index, 30 + index)),
                    "content_type": "image/png",
                }
                for index in range(10)
            ]
        },
    )
    draft = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {signup.json()['api_token']}"},
        json={
            "media_asset_ids": [item["asset_id"] for item in upload.json()["items"]],
            "post_type": "carousel",
            "caption": "Kyoto night walk carousel",
        },
    )
    submit = client.post(
        f"/api/drafts/{draft.json()['draft_id']}/submit-review",
        headers={"Authorization": f"Bearer {signup.json()['api_token']}"},
    )
    approve = client.post(
        f"/api/drafts/{draft.json()['draft_id']}/approve-content",
        headers={"Authorization": f"Bearer {signup.json()['api_token']}"},
        json={"approved_by": "davey"},
    )
    schedule = client.post(
        f"/api/drafts/{draft.json()['draft_id']}/schedule",
        headers={"Authorization": f"Bearer {signup.json()['api_token']}"},
        json={"scheduled_for": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")},
    )
    approve_publish = client.post(
        f"/api/drafts/{draft.json()['draft_id']}/approve-publish",
        headers={"Authorization": f"Bearer {signup.json()['api_token']}"},
        json={"approved_by": "davey"},
    )
    queue = client.post(
        f"/api/drafts/{draft.json()['draft_id']}/publish",
        headers={"Authorization": f"Bearer {signup.json()['api_token']}"},
        json={"execute": True, "meta_connection_id": connect.json()["connection_id"]},
    )
    worker = client.post("/api/worker/publish/run-batch?max_attempts=1")
    final_draft = client.get(
        f"/api/drafts/{draft.json()['draft_id']}",
        headers={"Authorization": f"Bearer {signup.json()['api_token']}"},
    )
    worker_status = client.get(
        "/api/worker/publish/status",
        headers={"Authorization": f"Bearer {signup.json()['api_token']}"},
    )
    elapsed_seconds = monotonic() - started

    assert signup.status_code == 200
    assert connect.status_code == 200
    assert upload.status_code == 200
    assert len(upload.json()["items"]) == 10
    assert draft.status_code == 200
    assert draft.json()["post_type"] == "carousel"
    assert len(draft.json()["media"]) == 10
    assert submit.status_code == 200
    assert approve.status_code == 200
    assert schedule.status_code == 200
    assert approve_publish.status_code == 200
    assert queue.status_code == 200
    assert queue.json()["status"] == "queued"
    assert len(queue.json()["media_urls"]) == 10
    assert worker.status_code == 200
    assert worker.json()["processed_count"] == 1
    assert worker.json()["results"][0]["processed_attempt_id"] == queue.json()["publish_attempt_id"]
    assert final_draft.status_code == 200
    assert final_draft.json()["status"] == "posted"
    assert worker_status.status_code == 200
    assert worker_status.json()["queued_attempt_count"] == 0
    assert worker_status.json()["due_attempt_count"] == 0
    assert elapsed_seconds < 600


def test_hosted_api_runtime_and_security_views_are_tenant_isolated(tmp_path: Path):
    def fake_publish_executor(_job: HostedPublishJob) -> HostedPublishExecutionResult:
        return HostedPublishExecutionResult(
            published_media_id="ig-tenant-isolation-published",
            published_url="https://instagram.example/p/tenant-isolation",
            status_message="Tenant isolation smoke publish succeeded.",
        )

    client = _client(tmp_path, publish_executor=fake_publish_executor)
    first = client.post(
        "/api/accounts/signup",
        json={"email": "creator-a@example.com", "password": "correct-horse-battery"},
    ).json()
    second = client.post(
        "/api/accounts/signup",
        json={"email": "creator-b@example.com", "password": "correct-horse-battery"},
    ).json()
    first_connect = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={
            "access_token": "ig-secret-token-a",
            "page_id": "page-a",
            "instagram_account_id": "ig-a",
            "status": "active",
        },
    )
    rotate = client.post(
        "/api/security/meta-token-rotate",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={"target_dek_version": 2, "note": "first tenant only"},
    )
    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={
            "items": [
                {"filename": "a1.png", "content_base64": _png_base64(), "content_type": "image/png"},
                {"filename": "a2.png", "content_base64": _png_base64((33, 25)), "content_type": "image/png"},
            ]
        },
    )
    draft = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={"media_asset_ids": [item["asset_id"] for item in upload.json()["items"]], "post_type": "carousel"},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/submit-review",
        headers={"Authorization": f"Bearer {first['api_token']}"},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/approve-content",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/schedule",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={"scheduled_for": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(timespec="seconds")},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/approve-publish",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={},
    )
    queued = client.post(
        f"/api/drafts/{draft.json()['draft_id']}/publish",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={"execute": True, "meta_connection_id": first_connect.json()["connection_id"]},
    )
    worker = client.post("/api/worker/publish/run-once")

    first_runs = client.get(
        "/api/worker/publish/runs",
        headers={"Authorization": f"Bearer {first['api_token']}"},
    )
    second_runs = client.get(
        "/api/worker/publish/runs",
        headers={"Authorization": f"Bearer {second['api_token']}"},
    )
    first_status = client.get(
        "/api/worker/publish/status",
        headers={"Authorization": f"Bearer {first['api_token']}"},
    )
    second_status = client.get(
        "/api/worker/publish/status",
        headers={"Authorization": f"Bearer {second['api_token']}"},
    )
    first_keys = client.get(
        "/api/security/meta-token-keys",
        headers={"Authorization": f"Bearer {first['api_token']}"},
    )
    second_keys = client.get(
        "/api/security/meta-token-keys",
        headers={"Authorization": f"Bearer {second['api_token']}"},
    )

    assert first_connect.status_code == 200
    assert rotate.status_code == 200
    assert queued.status_code == 200
    assert worker.status_code == 200
    assert first_runs.status_code == 200
    assert first_runs.json()["count"] == 1
    assert first_runs.json()["items"][0]["publish_attempt_id"] == queued.json()["publish_attempt_id"]
    assert second_runs.status_code == 200
    assert second_runs.json()["items"] == []
    assert first_status.status_code == 200
    assert first_status.json()["latest_worker_run"]["publish_attempt_id"] == queued.json()["publish_attempt_id"]
    assert second_status.status_code == 200
    assert second_status.json()["queued_attempt_count"] == 0
    assert second_status.json()["due_attempt_count"] == 0
    assert second_status.json()["latest_worker_run"] is None
    assert first_keys.status_code == 200
    assert first_keys.json()["active_dek_version"] == 2
    assert len(first_keys.json()["rotations"]) == 1
    assert second_keys.status_code == 200
    assert second_keys.json()["active_dek_version"] == 2
    assert second_keys.json()["rotations"] == []


def test_hosted_api_cross_tenant_draft_mutation_endpoints_return_not_found(tmp_path: Path):
    client = _client(tmp_path)
    first = client.post(
        "/api/accounts/signup",
        json={"email": "creator-a@example.com", "password": "correct-horse-battery"},
    ).json()
    second = client.post(
        "/api/accounts/signup",
        json={"email": "creator-b@example.com", "password": "correct-horse-battery"},
    ).json()
    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={"items": [{"filename": "1.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    ).json()
    draft = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={"media_asset_ids": [upload["items"][0]["asset_id"]], "caption": "First tenant draft"},
    ).json()

    get_attempts = client.get(
        f"/api/drafts/{draft['draft_id']}/publish-attempts",
        headers={"Authorization": f"Bearer {second['api_token']}"},
    )
    patch = client.patch(
        f"/api/drafts/{draft['draft_id']}",
        headers={"Authorization": f"Bearer {second['api_token']}"},
        json={"caption": "Should not work"},
    )
    submit = client.post(
        f"/api/drafts/{draft['draft_id']}/submit-review",
        headers={"Authorization": f"Bearer {second['api_token']}"},
    )
    approve_content = client.post(
        f"/api/drafts/{draft['draft_id']}/approve-content",
        headers={"Authorization": f"Bearer {second['api_token']}"},
        json={},
    )
    schedule = client.post(
        f"/api/drafts/{draft['draft_id']}/schedule",
        headers={"Authorization": f"Bearer {second['api_token']}"},
        json={"scheduled_for": "2026-06-03T09:30:00-07:00"},
    )
    approve_publish = client.post(
        f"/api/drafts/{draft['draft_id']}/approve-publish",
        headers={"Authorization": f"Bearer {second['api_token']}"},
        json={},
    )
    first_get = client.get(
        f"/api/drafts/{draft['draft_id']}",
        headers={"Authorization": f"Bearer {first['api_token']}"},
    )

    assert get_attempts.status_code == 404
    assert patch.status_code == 404
    assert submit.status_code == 404
    assert approve_content.status_code == 404
    assert schedule.status_code == 404
    assert approve_publish.status_code == 404
    assert first_get.status_code == 200
    assert first_get.json()["caption"] == "First tenant draft"
    assert first_get.json()["status"] == "drafting"


def test_hosted_api_worker_marks_reauth_required_on_meta_token_failure(tmp_path: Path):
    def failing_publish_executor(_job: HostedPublishJob) -> HostedPublishExecutionResult:
        raise MetaGraphRequestError("Invalid OAuth access token: ig-secret-token")

    client = _client(tmp_path, publish_executor=failing_publish_executor)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    connect = client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token",
            "page_id": "page-1",
            "instagram_account_id": "ig-1",
            "status": "active",
        },
    ).json()
    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"items": [{"filename": "1.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    ).json()
    draft = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"media_asset_ids": [upload["items"][0]["asset_id"]]},
    ).json()
    client.post(
        f"/api/drafts/{draft['draft_id']}/submit-review",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    client.post(
        f"/api/drafts/{draft['draft_id']}/approve-content",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={},
    )
    client.post(
        f"/api/drafts/{draft['draft_id']}/schedule",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"scheduled_for": "2026-05-01T09:30:00+00:00"},
    )
    client.post(
        f"/api/drafts/{draft['draft_id']}/approve-publish",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={},
    )
    queued = client.post(
        f"/api/drafts/{draft['draft_id']}/publish",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"execute": True, "meta_connection_id": connect["connection_id"]},
    )

    worker = client.post("/api/worker/publish/run-once")
    attempts = client.get(
        f"/api/drafts/{draft['draft_id']}/publish-attempts",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    worker_runs = client.get(
        "/api/worker/publish/runs?status=failed",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    draft_after = client.get(
        f"/api/drafts/{draft['draft_id']}",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    connections = client.get(
        "/api/meta/connections",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert queued.status_code == 200
    assert worker.status_code == 200
    assert worker.json()["processed_attempt_id"] == queued.json()["publish_attempt_id"]
    assert worker.json()["status"] == "failed"
    assert worker.json()["detail"] == "Invalid OAuth access token: <redacted>"
    assert attempts.status_code == 200
    assert attempts.json()["items"][0]["status"] == "failed"
    assert attempts.json()["items"][0]["status_message"] == "Invalid OAuth access token: <redacted>"
    assert worker_runs.status_code == 200
    assert worker_runs.json()["count"] == 1
    assert worker_runs.json()["items"][0]["publish_attempt_id"] == queued.json()["publish_attempt_id"]
    assert worker_runs.json()["items"][0]["status"] == "failed"
    assert draft_after.status_code == 200
    assert draft_after.json()["status"] == "failed"
    assert connections.status_code == 200
    assert connections.json()["items"][0]["connection_id"] == connect["connection_id"]
    assert connections.json()["items"][0]["status"] == "reauth_required"


def test_hosted_api_worker_returns_idle_when_no_due_attempts(tmp_path: Path):
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()

    worker = client.post("/api/worker/publish/run-once")
    worker_runs = client.get(
        "/api/worker/publish/runs",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert worker.status_code == 200
    assert worker.json() == {
        "processed_attempt_id": None,
        "status": "idle",
        "detail": "No due queued hosted publish attempts were found.",
    }
    assert worker_runs.status_code == 200
    assert worker_runs.json()["items"] == []


def test_hosted_api_worker_endpoints_require_operator_token_when_configured(tmp_path: Path):
    client = _client(tmp_path, worker_auth_token="worker-secret")
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()

    missing_once = client.post("/api/worker/publish/run-once")
    wrong_once = client.post("/api/worker/publish/run-once", headers={"X-Worker-Token": "wrong"})
    allowed_once = client.post("/api/worker/publish/run-once", headers={"X-Worker-Token": "worker-secret"})
    missing_batch = client.post("/api/worker/publish/run-batch?max_attempts=1")
    allowed_batch = client.post("/api/worker/publish/run-batch?max_attempts=1", headers={"X-Worker-Token": "worker-secret"})
    missing_runtime = client.get("/api/worker/publish/runtime")
    allowed_runtime = client.get("/api/worker/publish/runtime", headers={"X-Worker-Token": "worker-secret"})
    status = client.get(
        "/api/worker/publish/status",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert missing_once.status_code == 401
    assert wrong_once.status_code == 401
    assert missing_once.json()["detail"] == "Invalid or missing worker token"
    assert allowed_once.status_code == 200
    assert allowed_once.json()["status"] == "idle"
    assert missing_batch.status_code == 401
    assert allowed_batch.status_code == 200
    assert allowed_batch.json()["processed_count"] == 0
    assert missing_runtime.status_code == 401
    assert allowed_runtime.status_code == 200
    assert allowed_runtime.json()["enabled"] is False
    assert status.status_code == 200
    assert status.json()["queued_attempt_count"] == 0


def test_hosted_api_background_worker_processes_due_attempts_and_reports_runtime(tmp_path: Path):
    executed_attempts: list[str] = []

    def fake_publish_executor(job: HostedPublishJob) -> HostedPublishExecutionResult:
        executed_attempts.append(job.attempt.id)
        return HostedPublishExecutionResult(
            published_media_id="published-from-background-worker",
            published_url="https://instagram.example/p/background",
            status_message="Hosted publish worker completed fake background publish.",
        )

    with _client(
        tmp_path,
        publish_executor=fake_publish_executor,
        worker_auth_token="worker-secret",
        background_worker_enabled=True,
        background_worker_poll_interval_seconds=0.01,
        background_worker_max_attempts=2,
    ) as client:
        signup = client.post(
            "/api/accounts/signup",
            json={"email": "creator@example.com", "password": "correct-horse-battery"},
        ).json()
        auth_header = {"Authorization": f"Bearer {signup['api_token']}"}
        connect = client.post(
            "/api/connect/meta",
            headers=auth_header,
            json={
                "access_token": "ig-secret-token",
                "page_id": "page-1",
                "instagram_account_id": "ig-1",
                "status": "active",
            },
        ).json()
        upload = client.post(
            "/api/media/uploads",
            headers=auth_header,
            json={
                "items": [
                    {"filename": "1.png", "content_base64": _png_base64(), "content_type": "image/png"},
                    {"filename": "2.png", "content_base64": _png_base64((24, 24)), "content_type": "image/png"},
                ]
            },
        ).json()
        draft = client.post(
            "/api/drafts",
            headers=auth_header,
            json={
                "media_asset_ids": [item["asset_id"] for item in upload["items"]],
                "post_type": "carousel",
                "caption": "Background worker test",
            },
        ).json()
        client.post(f"/api/drafts/{draft['draft_id']}/submit-review", headers=auth_header)
        client.post(f"/api/drafts/{draft['draft_id']}/approve-content", headers=auth_header, json={})
        client.post(
            f"/api/drafts/{draft['draft_id']}/schedule",
            headers=auth_header,
            json={"scheduled_for": "2026-05-01T09:30:00+00:00"},
        )
        client.post(f"/api/drafts/{draft['draft_id']}/approve-publish", headers=auth_header, json={})
        queued = client.post(
            f"/api/drafts/{draft['draft_id']}/publish",
            headers=auth_header,
            json={"execute": True, "meta_connection_id": connect["connection_id"]},
        ).json()

        attempt = None
        for _ in range(100):
            attempts = client.get(
                f"/api/drafts/{draft['draft_id']}/publish-attempts",
                headers=auth_header,
            )
            attempt = attempts.json()["items"][0]
            if attempt["status"] == "published":
                break
            sleep(0.01)

        runtime = client.get("/api/worker/publish/runtime", headers={"X-Worker-Token": "worker-secret"})
        status = client.get("/api/worker/publish/status", headers=auth_header)
        worker_runs = client.get("/api/worker/publish/runs", headers=auth_header)

        assert attempt is not None
        assert attempt["status"] == "published"
        assert attempt["publish_attempt_id"] == queued["publish_attempt_id"]
        assert executed_attempts == [queued["publish_attempt_id"]]
        assert runtime.status_code == 200
        assert runtime.json()["enabled"] is True
        assert runtime.json()["thread_alive"] is True
        assert runtime.json()["total_processed_count"] >= 1
        assert runtime.json()["last_active_result_status"] == "published"
        assert runtime.json()["last_active_result_detail"] == "Processed 1 hosted publish attempt(s)."
        assert status.status_code == 200
        assert status.json()["worker_execution_mode"] == "background"
        assert status.json()["background_worker_enabled"] is True
        assert worker_runs.status_code == 200
        assert worker_runs.json()["count"] == 1
        assert worker_runs.json()["items"][0]["publish_attempt_id"] == queued["publish_attempt_id"]


def test_hosted_api_publish_enforces_trial_cap(tmp_path: Path):
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={
            "access_token": "ig-secret-token",
            "page_id": "page-1",
            "instagram_account_id": "ig-1",
            "status": "active",
        },
    )
    queued_statuses: list[int] = []
    for index in range(5):
        upload = client.post(
            "/api/media/uploads",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
            json={
                "items": [
                    {
                        "filename": f"{index}.png",
                        "content_base64": _png_base64(),
                        "content_type": "image/png",
                    }
                ]
            },
        )
        draft = client.post(
            "/api/drafts",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
            json={"media_asset_ids": [upload.json()["items"][0]["asset_id"]]},
        )
        client.post(
            f"/api/drafts/{draft.json()['draft_id']}/submit-review",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
        )
        client.post(
            f"/api/drafts/{draft.json()['draft_id']}/approve-content",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
            json={},
        )
        client.post(
            f"/api/drafts/{draft.json()['draft_id']}/schedule",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
            json={"scheduled_for": f"2026-06-{index + 1:02d}T09:30:00-07:00"},
        )
        client.post(
            f"/api/drafts/{draft.json()['draft_id']}/approve-publish",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
            json={},
        )
        publish = client.post(
            f"/api/drafts/{draft.json()['draft_id']}/publish",
            headers={"Authorization": f"Bearer {signup['api_token']}"},
            json={"execute": True},
        )
        queued_statuses.append(publish.status_code)

    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"items": [{"filename": "overflow.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    )
    draft = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"media_asset_ids": [upload.json()["items"][0]["asset_id"]]},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/submit-review",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/approve-content",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/schedule",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"scheduled_for": "2026-06-20T09:30:00-07:00"},
    )
    client.post(
        f"/api/drafts/{draft.json()['draft_id']}/approve-publish",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={},
    )
    overflow = client.post(
        f"/api/drafts/{draft.json()['draft_id']}/publish",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"execute": True},
    )

    assert queued_statuses == [200, 200, 200, 200, 200]
    assert overflow.status_code == 409
    assert "Upgrade required" in overflow.json()["detail"]


def test_hosted_api_review_schedule_and_edit_invalidation_flow(tmp_path: Path):
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"items": [{"filename": "1.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    )
    draft = client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"media_asset_ids": [upload.json()["items"][0]["asset_id"]], "caption": "Before review"},
    ).json()

    awaiting = client.post(
        f"/api/drafts/{draft['draft_id']}/submit-review",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )
    approved = client.post(
        f"/api/drafts/{draft['draft_id']}/approve-content",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"approved_by": "davey"},
    )
    scheduled = client.post(
        f"/api/drafts/{draft['draft_id']}/schedule",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"scheduled_for": "2026-06-03T09:30:00-07:00"},
    )
    ready = client.post(
        f"/api/drafts/{draft['draft_id']}/approve-publish",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"approved_by": "davey"},
    )
    edited = client.patch(
        f"/api/drafts/{draft['draft_id']}",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"caption": "After edit"},
    )

    assert awaiting.status_code == 200
    assert awaiting.json()["status"] == "awaiting_review"
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved_for_queue"
    assert approved.json()["active_approvals"][0]["approval_type"] == "draft"
    assert scheduled.status_code == 200
    assert scheduled.json()["status"] == "scheduled"
    assert scheduled.json()["scheduled_for"] == "2026-06-03T09:30:00-07:00"
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready_to_publish"
    assert len(ready.json()["active_approvals"]) == 2
    assert edited.status_code == 200
    assert edited.json()["status"] == "needs_edits"
    assert edited.json()["caption"] == "After edit"
    assert edited.json()["active_approvals"] == []


def test_hosted_api_stripe_checkout_and_cancel_update_account_tier(tmp_path: Path):
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    checkout_payload = {
        "id": "evt_checkout",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "customer": "cus_123",
                "subscription": "sub_123",
                "metadata": {"account_id": signup["account_id"], "tier": "pro"},
            }
        },
    }
    checkout_bytes = json.dumps(checkout_payload, sort_keys=True).encode("utf-8")
    checkout_header = build_stripe_signature_header(
        checkout_bytes,
        webhook_secret=STRIPE_SECRET,
        timestamp=1_717_000_000,
    )

    checkout = client.post(
        "/api/billing/webhooks/stripe",
        content=checkout_bytes,
        headers={"Stripe-Signature": checkout_header, "Content-Type": "application/json"},
    )
    me_after_checkout = client.get(
        "/api/account/me",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    cancel_payload = {
        "id": "evt_cancel",
        "type": "customer.subscription.deleted",
        "data": {
            "object": {
                "id": "sub_123",
                "customer": "cus_123",
                "cancel_at_period_end": False,
            }
        },
    }
    cancel_bytes = json.dumps(cancel_payload, sort_keys=True).encode("utf-8")
    cancel_header = build_stripe_signature_header(
        cancel_bytes,
        webhook_secret=STRIPE_SECRET,
        timestamp=1_717_000_001,
    )
    cancel = client.post(
        "/api/billing/webhooks/stripe",
        content=cancel_bytes,
        headers={"Stripe-Signature": cancel_header, "Content-Type": "application/json"},
    )
    me_after_cancel = client.get(
        "/api/account/me",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert checkout.status_code == 200
    assert me_after_checkout.status_code == 200
    assert me_after_checkout.json()["tier"] == "pro"
    assert me_after_checkout.json()["billing_status"] == "active"
    assert cancel.status_code == 200
    assert me_after_cancel.status_code == 200
    assert me_after_cancel.json()["tier"] == "churned"
    assert me_after_cancel.json()["billing_status"] == "canceled"


def test_hosted_api_payment_failure_grace_expires_to_trial(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    account, _ = create_account_with_session(connection, email="creator@example.com", password="correct-horse-battery")

    process_stripe_webhook_event(
        connection,
        {
            "id": "evt_checkout",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "customer": "cus_123",
                    "subscription": "sub_123",
                    "metadata": {"account_id": account.id, "tier": "hobby"},
                }
            },
        },
        received_at=datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc),
    )
    process_stripe_webhook_event(
        connection,
        {
            "id": "evt_failed",
            "type": "invoice.payment_failed",
            "data": {
                "object": {
                    "customer": "cus_123",
                    "subscription": "sub_123",
                }
            },
        },
        received_at=datetime(2026, 5, 2, 12, 0, tzinfo=timezone.utc),
    )

    reconcile_account_billing_state(
        connection,
        account_id=account.id,
        now=datetime(2026, 5, 6, 12, 0, tzinfo=timezone.utc),
    )
    downgraded = connection.execute(
        "select tier from accounts where id = ?",
        (account.id,),
    ).fetchone()

    assert downgraded is not None
    assert downgraded[0] == "trial"


def test_hosted_api_account_export_is_tenant_scoped(tmp_path: Path):
    client = _client(tmp_path)
    first = client.post(
        "/api/accounts/signup",
        json={"email": "creator-a@example.com", "password": "correct-horse-battery"},
    ).json()
    second = client.post(
        "/api/accounts/signup",
        json={"email": "creator-b@example.com", "password": "correct-horse-battery"},
    ).json()

    client.post(
        "/api/connect/meta",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={
            "access_token": "ig-secret-token",
            "page_id": "page-a",
            "instagram_account_id": "ig-a",
            "status": "active",
        },
    )
    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={"items": [{"filename": "1.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    )
    client.post(
        "/api/drafts",
        headers={"Authorization": f"Bearer {first['api_token']}"},
        json={"media_asset_ids": [upload.json()["items"][0]["asset_id"]]},
    )
    export = client.get(
        "/api/account/export",
        headers={"Authorization": f"Bearer {first['api_token']}"},
    )

    assert export.status_code == 200
    assert export.json()["account"]["account_id"] == first["account_id"]
    assert export.json()["account"]["account_id"] != second["account_id"]
    assert len(export.json()["meta_connections"]) == 1
    assert export.json()["meta_connections"][0]["instagram_account_id"] == "ig-a"
    assert export.json()["meta_connections"][0]["encryption_dek_version"] == 1
    assert export.json()["meta_connections"][0]["encryption_provider_mode"] == "legacy_master_key"
    assert export.json()["meta_connections"][0]["encryption_key_reference"] == "legacy-master-key:v1"
    assert export.json()["meta_token_security"]["provider_mode"] == "legacy_master_key"
    assert export.json()["meta_token_security"]["provider_reference"] is None
    assert export.json()["meta_token_security"]["active_dek_version"] == 1
    assert export.json()["meta_token_security"]["rotation_compliance"]["compliant"] is True
    assert export.json()["meta_token_security"]["rotations"] == []
    assert export.json()["email_verification_tokens"] != []
    assert len(export.json()["outbound_emails"]) == 1
    assert export.json()["outbound_emails"][0]["template_key"] == "verify_email"
    assert len(export.json()["hosted_media_assets"]) == 1
    assert export.json()["hosted_media_assets"][0]["storage_provider"] == "local_filesystem"
    assert len(export.json()["hosted_drafts"]) == 1
    assert export.json()["hosted_publish_worker_runs"] == []


def test_hosted_api_account_deletion_schedules_and_purges_data(tmp_path: Path):
    client = _client(tmp_path)
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"items": [{"filename": "1.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    )
    assert upload.status_code == 200

    scheduled = client.delete(
        "/api/account",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    deletion_row = connection.execute(
        "select scheduled_purge_at from account_deletions where account_id = ?",
        (signup["account_id"],),
    ).fetchone()
    purged = purge_due_deleted_accounts(
        connection,
        storage_root=tmp_path / "hosted_uploads",
        now=datetime.fromisoformat(str(deletion_row[0])) + timedelta(seconds=1),
    )
    outbound_email_rows = connection.execute(
        "select count(*) from hosted_outbound_emails where account_id = ?",
        (signup["account_id"],),
    ).fetchone()
    post_purge_me = client.get(
        "/api/account/me",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    assert scheduled.status_code == 200
    assert signup["account_id"] in purged
    assert outbound_email_rows is not None
    assert outbound_email_rows[0] == 0
    assert post_purge_me.status_code == 401


def test_hosted_api_account_deletion_purges_managed_object_storage(tmp_path: Path):
    object_store = FakeManagedObjectStore()
    client = _client(
        tmp_path,
        media_storage_mode="managed_object_storage",
        media_object_store_client=object_store,
        media_storage_key_prefix="tenant-media",
    )
    signup = client.post(
        "/api/accounts/signup",
        json={"email": "creator@example.com", "password": "correct-horse-battery"},
    ).json()
    upload = client.post(
        "/api/media/uploads",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
        json={"items": [{"filename": "1.png", "content_base64": _png_base64(), "content_type": "image/png"}]},
    )
    assert upload.status_code == 200
    assert len(object_store.objects) == 1

    scheduled = client.delete(
        "/api/account",
        headers={"Authorization": f"Bearer {signup['api_token']}"},
    )

    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    deletion_row = connection.execute(
        "select scheduled_purge_at from account_deletions where account_id = ?",
        (signup["account_id"],),
    ).fetchone()
    purged = purge_due_deleted_accounts(
        connection,
        storage_root=tmp_path / "hosted_uploads",
        media_object_store_client=object_store,
        now=datetime.fromisoformat(str(deletion_row[0])) + timedelta(seconds=1),
    )

    assert scheduled.status_code == 200
    assert signup["account_id"] in purged
    assert object_store.objects == {}

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import json

from fastapi.testclient import TestClient
import pytest
from typer.testing import CliRunner

from post_relay.approvals import approve_draft_content, submit_draft_for_review
from post_relay.candidates import build_candidate_groups
from post_relay.cli import app
from post_relay.config import PhotoSource, PostRelayConfig
from post_relay.db import connect_db, initialize_db
from post_relay.drafts import create_draft_from_candidate
from post_relay.indexer import index_photo_sources
from post_relay.meta_graph import MetaGraphClient, MetaGraphConfig
from post_relay.repository import get_draft, list_candidate_groups
from post_relay.scheduling import approve_draft_for_publishing, request_publish_approval, schedule_draft
from post_relay.state import DraftState
from post_relay.tunnel_staging import (
    TunnelStartError,
    TunnelSmokeReport,
    create_tunnel_media_app,
    execute_due_scheduled_publish_from_tunnel,
    launch_cloudflared_tunnel,
    launch_ngrok_tunnel,
    run_tunnel_smoke_for_draft,
    tunnel_lock_path_for_db,
    write_tunnel_session,
)


runner = CliRunner()


def test_tunnel_media_app_serves_signed_media_and_expires(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    image_path = tmp_path / "media" / "01-kyoto.jpg"
    image_path.parent.mkdir(parents=True)
    image_path.write_bytes(b"image-bytes")
    signature = sha256("topsecret12000000000".encode("utf-8")).hexdigest()
    session = {
        "port": 8765,
        "server_pid": 111,
        "tunnel_pid": 222,
        "provider": "cloudflared",
        "public_url_prefix": "https://abc.trycloudflare.com",
        "secret": "topsecret",
        "ttl_seconds": 600,
        "idle_shutdown_seconds": 30,
        "draft_id": 1,
        "started_at": "2026-05-28T00:00:00+00:00",
        "media_items": [
            {
                "photo_id": 1,
                "source_path": image_path.as_posix(),
                "expiry_timestamp": 2000000000,
                "signature": signature,
                "suffix": ".jpg",
            }
        ],
    }
    lock_path = tunnel_lock_path_for_db(db_path)
    write_tunnel_session(lock_path, session)
    client = TestClient(create_tunnel_media_app(lock_path=lock_path))

    ok = client.get(f"/media/1/2000000000/{signature}.jpg")
    assert ok.status_code == 200
    assert ok.content == b"image-bytes"

    session["media_items"][0]["expiry_timestamp"] = 1
    write_tunnel_session(lock_path, session)
    expired_signature = sha256("topsecret11".encode("utf-8")).hexdigest()
    expired = client.get(f"/media/1/1/{expired_signature}.jpg")
    assert expired.status_code == 410


def test_tunnel_media_app_serves_video_with_video_content_type(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    video_path = tmp_path / "media" / "clip.mp4"
    video_path.parent.mkdir(parents=True)
    video_path.write_bytes(b"video-bytes")
    signature = sha256("topsecret22000000000".encode("utf-8")).hexdigest()
    write_tunnel_session(
        tunnel_lock_path_for_db(db_path),
        {
            "port": 8765,
            "server_pid": 111,
            "tunnel_pid": 222,
            "provider": "cloudflared",
            "public_url_prefix": "https://abc.trycloudflare.com",
            "secret": "topsecret",
            "ttl_seconds": 600,
            "idle_shutdown_seconds": 30,
            "draft_id": 2,
            "started_at": "2026-05-28T00:00:00+00:00",
            "media_items": [
                {
                    "photo_id": 2,
                    "source_path": video_path.as_posix(),
                    "expiry_timestamp": 2000000000,
                    "signature": signature,
                    "suffix": ".mp4",
                }
            ],
        },
    )
    client = TestClient(create_tunnel_media_app(lock_path=tunnel_lock_path_for_db(db_path)))

    response = client.get(f"/media/2/2000000000/{signature}.mp4")

    assert response.status_code == 200
    assert response.headers["content-type"] == "video/mp4"
    assert response.content == b"video-bytes"


def test_launch_cloudflared_tunnel_parses_public_url(monkeypatch: pytest.MonkeyPatch):
    class FakeStdout:
        def readline(self):
            lines = [
                "2026-05-28T00:00:00Z INF Starting tunnel\n",
                "Your quick Tunnel has been created! Visit it at (it may take some time to be reachable): https://abc.trycloudflare.com\n",
                "",
            ]
            if not hasattr(self, "_index"):
                self._index = 0
            line = lines[self._index]
            self._index += 1
            return line

    class FakeProcess:
        pid = 1234
        stdout = FakeStdout()

        def poll(self):
            return None

        def terminate(self):
            return None

        def kill(self):
            return None

    monkeypatch.setattr("post_relay.tunnel_staging.shutil.which", lambda _name: "/opt/homebrew/bin/cloudflared")
    monkeypatch.setattr("post_relay.tunnel_staging.subprocess.Popen", lambda *args, **kwargs: FakeProcess())

    process, public_url = launch_cloudflared_tunnel(local_url="http://127.0.0.1:8765", timeout_seconds=1)

    assert process.pid == 1234
    assert public_url == "https://abc.trycloudflare.com"


def test_launch_ngrok_tunnel_reads_public_url_from_agent_api(monkeypatch: pytest.MonkeyPatch):
    class FakeProcess:
        pid = 4321

        def poll(self):
            return None

        def terminate(self):
            return None

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self):
            return b'{"endpoints":[{"url":"https://abc.ngrok.app"}]}'

    monkeypatch.setattr("post_relay.tunnel_staging.shutil.which", lambda _name: "/opt/homebrew/bin/ngrok")
    monkeypatch.setattr("post_relay.tunnel_staging.subprocess.Popen", lambda *args, **kwargs: FakeProcess())
    monkeypatch.setenv("POST_RELAY_NGROK_AUTHTOKEN", "secret-token")
    monkeypatch.setattr("post_relay.tunnel_staging.urlopen", lambda *args, **kwargs: FakeResponse())

    process, public_url = launch_ngrok_tunnel(local_url="http://127.0.0.1:8765", timeout_seconds=1)

    assert process.pid == 4321
    assert public_url == "https://abc.ngrok.app"


def test_cli_tunnel_start_reports_missing_cloudflared_with_exit_code_4(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("post_relay.tunnel_staging.shutil.which", lambda _name: None)

    result = runner.invoke(app, ["tunnel", "start", "--db", str(tmp_path / "post_relay.sqlite")])

    assert result.exit_code == 4
    assert "brew install cloudflared" in result.output


def test_cli_publish_scheduled_rejects_from_tunnel_and_from_staged_r2_together(tmp_path: Path):
    result = runner.invoke(
        app,
        [
            "meta",
            "publish-scheduled",
            "--post-id",
            "1",
            "--from-tunnel",
            "--from-staged-r2",
            "--db",
            str(tmp_path / "post_relay.sqlite"),
        ],
    )

    assert result.exit_code != 0
    assert "Use either --from-tunnel or --from-staged-r2" in result.output


def test_cli_r2_stage_plan_from_tunnel_prints_signed_urls(tmp_path: Path):
    connection, draft = _build_ready_draft(tmp_path)
    lock_path = tunnel_lock_path_for_db(tmp_path / "post_relay.sqlite")
    write_tunnel_session(
        lock_path,
        {
            "port": 8765,
            "server_pid": 111,
            "tunnel_pid": 222,
            "provider": "cloudflared",
            "public_url_prefix": "https://abc.trycloudflare.com",
            "secret": "topsecret",
            "ttl_seconds": 600,
            "idle_shutdown_seconds": 30,
            "draft_id": None,
            "started_at": "2026-05-28T00:00:00+00:00",
            "media_items": [],
        },
    )

    result = runner.invoke(
        app,
        [
            "drafts",
            "r2-stage-plan",
            "--post-id",
            str(draft.id),
            "--from-tunnel",
            "--db",
            str(tmp_path / "post_relay.sqlite"),
        ],
    )

    assert result.exit_code == 0
    assert "Tunnel staging plan (dry run)" in result.output
    assert "https://abc.trycloudflare.com/media/" in result.output


def test_execute_due_scheduled_publish_from_tunnel_publishes_and_stops_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    connection, draft = _build_ready_draft(tmp_path)
    stopped: list[str] = []

    class FakeSession:
        public_url_prefix = "https://abc.trycloudflare.com"
        secret = "topsecret"
        ttl_seconds = 600
        state_path = tmp_path / "tunnel_session.json"

    monkeypatch.setattr("post_relay.tunnel_staging.start_tunnel_session", lambda **kwargs: FakeSession())
    monkeypatch.setattr("post_relay.tunnel_staging.stop_tunnel_session", lambda **kwargs: stopped.append("stopped"))

    requested = []

    def fake_transport(method, url, params):
        requested.append((method, url, dict(params)))
        media_url = "https://graph.facebook.com/v19.0/17841400498120050/media"
        if url == media_url and params.get("image_url", "").startswith("https://abc.trycloudflare.com/media/"):
            return {"id": f"child-{len([r for r in requested if r[1] == media_url])}"}
        if url == media_url and params.get("media_type") == "CAROUSEL":
            return {"id": "carousel-123"}
        if url.endswith("/carousel-123"):
            return {"id": "carousel-123", "status_code": "FINISHED"}
        if url.endswith("/17841400498120050/media_publish"):
            return {"id": "media-789"}
        raise AssertionError(f"unexpected request: {method} {url} {params}")

    client = MetaGraphClient(
        MetaGraphConfig(access_token="secret-token", instagram_account_id="17841400498120050"),
        transport=fake_transport,
    )

    result = execute_due_scheduled_publish_from_tunnel(
        connection,
        draft.id,
        db_path=tmp_path / "post_relay.sqlite",
        client=client,
        now="2026-05-05T09:31:00-07:00",
    )

    assert result.status == "published"
    assert get_draft(connection, draft.id).status == DraftState.POSTED.value
    assert stopped == ["stopped"]
    assert any(params.get("image_url", "").startswith("https://abc.trycloudflare.com/media/") for _method, _url, params in requested)


def test_run_tunnel_smoke_for_draft_starts_fetches_and_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    connection, draft = _build_ready_draft(tmp_path)
    stopped: list[str] = []

    class FakeSession:
        provider = "cloudflared"
        public_url_prefix = "https://abc.trycloudflare.com"
        secret = "topsecret"
        ttl_seconds = 600

    class FakeResponse:
        status = 200

        def __init__(self):
            self.headers = {"Content-Type": "image/jpeg"}

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self):
            return b"image-bytes"

    monkeypatch.setattr("post_relay.tunnel_staging.start_tunnel_session", lambda **kwargs: FakeSession())
    monkeypatch.setattr("post_relay.tunnel_staging.stop_tunnel_session", lambda **kwargs: stopped.append("stopped"))
    monkeypatch.setattr(
        "post_relay.tunnel_staging.plan_tunnel_staging_for_draft",
        lambda connection, draft_id, *, db_path: type(
            "Plan",
            (),
            {
                "media_items": [
                    type("Item", (), {"public_url": "https://abc.trycloudflare.com/media/1/200/token.jpg"})()
                ]
            },
        )(),
    )
    timestamps = iter([10.0, 11.2, 20.0, 20.4])

    report = run_tunnel_smoke_for_draft(
        connection,
        draft.id,
        db_path=tmp_path / "post_relay.sqlite",
        time_func=lambda: next(timestamps),
        fetcher=lambda url, timeout=30: FakeResponse(),
    )

    assert report.smoke_run_id.startswith(f"tunnel-smoke-{draft.id}-")
    assert report.requested_provider == "cloudflared"
    assert report.provider == "cloudflared"
    assert report.http_status == 200
    assert report.content_type == "image/jpeg"
    assert report.content_length == len(b"image-bytes")
    assert report.launch_seconds == pytest.approx(1.2)
    assert report.fetch_seconds == pytest.approx(0.4)
    assert report.launch_within_target is True
    assert f"Smoke run: {report.smoke_run_id}" in report.to_text()
    assert stopped == ["stopped"]


def test_cli_tunnel_smoke_writes_json_artifact(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    connection, draft = _build_ready_draft(tmp_path)
    json_path = tmp_path / "artifacts" / "tunnel-smoke.json"

    monkeypatch.setattr(
        "post_relay.cli.run_tunnel_smoke_for_draft",
        lambda connection, draft_id, db_path, provider=None, requested_port=None: TunnelSmokeReport(
            smoke_run_id=f"tunnel-smoke-{draft_id}-abc12345",
            draft_id=draft_id,
            requested_provider=provider or "cloudflared",
            provider=provider or "cloudflared",
            public_url_prefix="https://abc.trycloudflare.com",
            media_url="https://abc.trycloudflare.com/media/1/200/token.jpg",
            launch_seconds=1.5,
            fetch_seconds=0.3,
            http_status=200,
            content_type="image/jpeg",
            content_length=11,
            launch_within_target=True,
            mutation_statement="Smoke run starts and stops a local tunnel session.",
        ),
    )

    result = runner.invoke(
        app,
        [
            "tunnel",
            "smoke",
            "--post-id",
            str(draft.id),
            "--db",
            str(tmp_path / "post_relay.sqlite"),
            "--json-out",
            str(json_path),
        ],
    )

    assert result.exit_code == 0
    assert "Tunnel smoke evidence" in result.output
    assert "Smoke JSON written to" in result.output
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["smoke_run_id"] == f"tunnel-smoke-{draft.id}-abc12345"
    assert payload["requested_provider"] == "cloudflared"
    assert payload["http_status"] == 200
    assert payload["provider"] == "cloudflared"
    assert payload["ac6_1_status"] == "PASS"


def _build_ready_draft(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    (folder / "garden.jpg").write_bytes(b"fake image")
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    config = PostRelayConfig(
        photo_sources=[PhotoSource(name="processed", root=root, source_type="processed_folder")]
    )
    index_photo_sources(connection, config)
    build_candidate_groups(connection)
    candidate = list_candidate_groups(connection)[0]
    draft = create_draft_from_candidate(connection, candidate.id)
    connection.execute(
        "update drafts set caption = ?, status = ? where id = ?",
        ("A tunnel post.", DraftState.DRAFTING.value, draft.id),
    )
    submit_draft_for_review(connection, draft.id)
    approve_draft_content(connection, draft.id, approved_by="andrew")
    schedule_draft(connection, draft.id, scheduled_for="2026-05-05T09:30:00-07:00")
    request_publish_approval(connection, draft.id)
    approve_draft_for_publishing(connection, draft.id, approved_by="andrew")
    return connection, get_draft(connection, draft.id)

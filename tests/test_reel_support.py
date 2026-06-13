from pathlib import Path
import json
import subprocess

import pytest
from typer.testing import CliRunner

from post_relay.approvals import approve_draft_content, submit_draft_for_review
from post_relay.candidates import build_candidate_groups
from post_relay.cli import app
from post_relay.config import PhotoSource, PostRelayConfig, ReviewArtifactsConfig
from post_relay.db import connect_db, initialize_db
from post_relay.drafts import create_draft_from_candidate
from post_relay.indexer import index_photo_sources
from post_relay.meta_graph import MetaGraphClient, MetaGraphConfig
from post_relay.publishing import (
    execute_reel_publish_validation,
    prepare_reel_publish_validation,
    ReelPublishValidationAuditReport,
    ReelPublishValidationResult,
    write_reel_publish_validation_audit_report,
)
from post_relay.repository import (
    get_draft,
    list_candidate_groups,
    list_publish_attempts,
)
from post_relay.scheduling import approve_draft_for_publishing, request_publish_approval, schedule_draft
from post_relay.state import DraftState
from post_relay.tunnel_staging import TunnelStartError
from post_relay.video_validation import (
    ReelValidationError,
    extract_reel_thumbnail,
    validate_reel_metadata,
)


runner = CliRunner()


def test_indexing_mixed_photos_and_videos_creates_correct_candidate_types(tmp_path: Path):
    root = tmp_path / "processed"
    photo_folder = root / "2026" / "kyoto-photos"
    reel_folder = root / "2026" / "kyoto-reel"
    photo_folder.mkdir(parents=True)
    reel_folder.mkdir(parents=True)
    (photo_folder / "one.jpg").write_bytes(b"fake image")
    (photo_folder / "two.jpg").write_bytes(b"fake image")
    video_path = reel_folder / "clip.mp4"
    _make_test_video(video_path, duration_seconds=2, size="720x1280")

    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    config = PostRelayConfig(
        photo_sources=[PhotoSource(name="processed", root=root, source_type="processed_folder")]
    )

    result = index_photo_sources(connection, config)
    build_candidate_groups(connection)
    candidates = list_candidate_groups(connection)

    assert result.scanned_count == 3
    assert len(candidates) == 2
    by_folder = {candidate.source_folder: candidate for candidate in candidates}
    assert by_folder["2026/kyoto-photos"].post_type_recommendation == "carousel"
    assert by_folder["2026/kyoto-reel"].post_type_recommendation == "reel"


def test_validate_reel_metadata_rejects_non_compliant_cases():
    with pytest.raises(ReelValidationError):
        validate_reel_metadata(
            {
                "duration_ms": 120000,
                "codec": "h264",
                "audio_codec": "aac",
                "width": 720,
                "height": 1280,
                "bitrate": 1_000_000,
                "frame_rate": 30.0,
                "has_audio": True,
                "container": "mp4",
                "path": "/tmp/too-long.mp4",
                "size_bytes": 1024,
            }
        )
    with pytest.raises(ReelValidationError):
        validate_reel_metadata(
            {
                "duration_ms": 30000,
                "codec": "hevc",
                "audio_codec": "aac",
                "width": 720,
                "height": 1280,
                "bitrate": 1_000_000,
                "frame_rate": 30.0,
                "has_audio": True,
                "container": "mp4",
                "path": "/tmp/bad-codec.mp4",
                "size_bytes": 1024,
            }
        )
    with pytest.raises(ReelValidationError):
        validate_reel_metadata(
            {
                "duration_ms": 30000,
                "codec": "h264",
                "audio_codec": "aac",
                "width": 1280,
                "height": 720,
                "bitrate": 1_000_000,
                "frame_rate": 30.0,
                "has_audio": True,
                "container": "mp4",
                "path": "/tmp/landscape.mp4",
                "size_bytes": 1024,
            }
        )
    with pytest.raises(ReelValidationError):
        validate_reel_metadata(
            {
                "duration_ms": 30000,
                "codec": "h264",
                "audio_codec": "aac",
                "width": 720,
                "height": 1280,
                "bitrate": 30_000_000,
                "frame_rate": 30.0,
                "has_audio": True,
                "container": "mp4",
                "path": "/tmp/bitrate.mp4",
                "size_bytes": 1024,
            }
        )


def test_cli_validate_reel_publish_dry_run_rejects_120_second_clip(tmp_path: Path):
    connection, draft = _build_reel_ready_draft(tmp_path)
    connection.execute(
        """
        update photos
        set duration_ms = 120000,
            codec = 'h264',
            bitrate = 1000000,
            frame_rate = 30.0,
            has_audio = 1,
            media_type = 'video',
            aspect_ratio = '9:16'
        where id = (
            select photo_id from candidate_group_items where group_id = ? limit 1
        )
        """,
        (draft.candidate_group_id,),
    )
    connection.commit()

    result = runner.invoke(
        app,
        [
            "meta",
            "validate-reel-publish",
            "--post-id",
            str(draft.id),
            "--video-url",
            "https://example.com/clip.mp4",
            "--dry-run",
            "--db",
            str(tmp_path / "post_relay.sqlite"),
        ],
    )

    assert result.exit_code != 0
    assert "must be between 3 and 90 seconds" in result.output


def test_extract_reel_thumbnail_creates_expected_output(tmp_path: Path):
    video_path = tmp_path / "clip.mp4"
    thumb_path = tmp_path / "thumb.jpg"
    _make_test_video(video_path, duration_seconds=2, size="720x1280")

    result = extract_reel_thumbnail(video_path, thumb_path, offset_seconds=1.0)

    assert thumb_path.exists()
    assert result.thumbnail_path == thumb_path
    assert result.width > 0
    assert result.height > 0


def test_execute_reel_publish_validation_publishes_with_mocked_meta_graph(tmp_path: Path):
    connection, draft = _build_reel_ready_draft(tmp_path)
    requested = []

    def fake_transport(method, url, params):
        requested.append((method, url, dict(params)))
        if url.endswith("/17841400498120050/media") and params.get("media_type") == "REELS":
            return {"id": "reel-container-123"}
        if url.endswith("/reel-container-123"):
            return {"id": "reel-container-123", "status_code": "FINISHED"}
        if url.endswith("/17841400498120050/media_publish"):
            return {"id": "reel-media-456"}
        raise AssertionError(f"unexpected request: {method} {url} {params}")

    client = MetaGraphClient(
        MetaGraphConfig(access_token="secret-token", instagram_account_id="17841400498120050"),
        transport=fake_transport,
    )

    result = execute_reel_publish_validation(
        connection,
        draft.id,
        video_url="https://example.com/clip.mp4",
        client=client,
        publish_now=True,
        polling_interval_seconds=0,
        polling_max_seconds=1,
    )

    assert result.status == "published"
    assert get_draft(connection, draft.id).status == DraftState.POSTED.value
    attempts = list_publish_attempts(connection, draft.id)
    assert attempts[-1].status == "published"
    assert [method for method, _url, _params in requested] == ["POST", "GET", "POST"]


def test_execute_reel_publish_validation_tolerates_five_minute_processing_window(tmp_path: Path, monkeypatch):
    connection, draft = _build_reel_ready_draft(tmp_path)
    statuses = iter(["IN_PROGRESS", "IN_PROGRESS", "IN_PROGRESS", "IN_PROGRESS", "IN_PROGRESS", "FINISHED"])

    def fake_transport(method, url, params):
        if url.endswith("/17841400498120050/media") and params.get("media_type") == "REELS":
            return {"id": "reel-container-123"}
        if url.endswith("/reel-container-123"):
            return {"id": "reel-container-123", "status_code": next(statuses)}
        if url.endswith("/17841400498120050/media_publish"):
            return {"id": "reel-media-456"}
        raise AssertionError(f"unexpected request: {method} {url} {params}")

    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    client = MetaGraphClient(
        MetaGraphConfig(access_token="secret-token", instagram_account_id="17841400498120050"),
        transport=fake_transport,
    )

    result = execute_reel_publish_validation(
        connection,
        draft.id,
        video_url="https://example.com/clip.mp4",
        client=client,
        publish_now=True,
        polling_interval_seconds=60,
        polling_max_seconds=300,
    )

    assert result.status == "published"
    assert result.poll_attempts == 6
    assert result.elapsed_seconds == 300


def test_cli_validate_reel_publish_supports_tunnel_urls_in_dry_run(tmp_path: Path, monkeypatch):
    connection, draft = _build_reel_ready_draft(tmp_path)

    monkeypatch.setattr("post_relay.cli.start_tunnel_session", lambda **kwargs: None)
    monkeypatch.setattr("post_relay.cli.stop_tunnel_session", lambda **kwargs: None)
    monkeypatch.setattr(
        "post_relay.cli.resolve_tunnel_publish_image_urls",
        lambda connection, draft_id, *, db_path: ["https://tunnel.example/clip.mp4"],
    )

    result = runner.invoke(
        app,
        [
            "meta",
            "validate-reel-publish",
            "--post-id",
            str(draft.id),
            "--from-tunnel",
            "--dry-run",
            "--db",
            str(tmp_path / "post_relay.sqlite"),
        ],
    )

    assert result.exit_code == 0
    assert "Reel publish validation" in result.output
    assert "https://tunnel.example/clip.mp4" in result.output
    assert "No Meta publishing endpoints were called." in result.output


def test_cli_validate_reel_publish_writes_json_artifact_for_dry_run(tmp_path: Path, monkeypatch):
    connection, draft = _build_reel_ready_draft(tmp_path)
    json_path = tmp_path / "artifacts" / "reel-validation.json"

    monkeypatch.setattr("post_relay.cli.start_tunnel_session", lambda **kwargs: None)
    monkeypatch.setattr("post_relay.cli.stop_tunnel_session", lambda **kwargs: None)
    monkeypatch.setattr(
        "post_relay.cli.resolve_tunnel_publish_image_urls",
        lambda connection, draft_id, *, db_path: ["https://tunnel.example/clip.mp4"],
    )

    result = runner.invoke(
        app,
        [
            "meta",
            "validate-reel-publish",
            "--post-id",
            str(draft.id),
            "--from-tunnel",
            "--dry-run",
            "--json-out",
            str(json_path),
            "--db",
            str(tmp_path / "post_relay.sqlite"),
        ],
    )

    payload = json.loads(json_path.read_text(encoding="utf-8"))

    assert result.exit_code == 0
    assert "Reel validation JSON written to" in result.output
    assert payload["draft_id"] == draft.id
    assert payload["status"] == "planned"
    assert payload["source_mode"] == "tunnel"
    assert payload["meta_called"] is False
    assert payload["validation_run_id"].startswith(f"reel-validate-{draft.id}-")
    assert payload["video_url"] == "https://tunnel.example/clip.mp4"


def test_cli_validate_reel_publish_autostarts_and_stops_tunnel_for_dry_run(tmp_path: Path, monkeypatch):
    connection, draft = _build_reel_ready_draft(tmp_path)
    lifecycle: list[str] = []

    monkeypatch.setattr(
        "post_relay.cli.start_tunnel_session",
        lambda **kwargs: lifecycle.append("start"),
    )
    monkeypatch.setattr(
        "post_relay.cli.stop_tunnel_session",
        lambda **kwargs: lifecycle.append("stop"),
    )
    monkeypatch.setattr(
        "post_relay.cli.resolve_tunnel_publish_image_urls",
        lambda connection, draft_id, *, db_path: ["https://tunnel.example/clip.mp4"],
    )

    result = runner.invoke(
        app,
        [
            "meta",
            "validate-reel-publish",
            "--post-id",
            str(draft.id),
            "--from-tunnel",
            "--dry-run",
            "--db",
            str(tmp_path / "post_relay.sqlite"),
        ],
    )

    assert result.exit_code == 0
    assert lifecycle == ["start", "stop"]


def test_cli_reel_publish_audit_writes_fail_json_artifact(tmp_path: Path):
    json_path = tmp_path / "artifacts" / "reel-validation.json"
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(
        "post_relay.cli.start_tunnel_session",
        lambda **kwargs: (_ for _ in ()).throw(TunnelStartError("cloudflared unavailable")),
    )

    try:
        result = runner.invoke(
            app,
            [
                "meta",
                "reel-publish-audit",
                "--post-id",
                "1",
                "--from-tunnel",
                "--json-out",
                str(json_path),
                "--db",
                str(tmp_path / "post_relay.sqlite"),
                "--env-file",
                str(tmp_path / ".env"),
            ],
        )
    finally:
        monkeypatch.undo()

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert result.exit_code == 2
    assert "Reel publish audit" in result.output
    assert "Reel audit JSON written to" in result.output
    assert payload["ac8_3_status"] == "FAIL"
    assert payload["meta_called"] is False
    assert "missing_meta_credentials" in payload["failure_kinds"]
    assert payload["missing_meta_credentials"] is True
    assert len(payload["failures"]) >= 1


def test_cli_reel_publish_audit_autostarts_and_stops_tunnel(tmp_path: Path, monkeypatch):
    connection, draft = _build_reel_ready_draft(tmp_path)
    json_path = tmp_path / "artifacts" / "reel-validation.json"
    lifecycle: list[str] = []

    monkeypatch.setattr(
        "post_relay.cli.start_tunnel_session",
        lambda **kwargs: lifecycle.append("start"),
    )
    monkeypatch.setattr(
        "post_relay.cli.stop_tunnel_session",
        lambda **kwargs: lifecycle.append("stop"),
    )
    monkeypatch.setattr(
        "post_relay.cli.resolve_tunnel_publish_image_urls",
        lambda connection, draft_id, *, db_path: ["https://tunnel.example/clip.mp4"],
    )
    monkeypatch.setattr(
        "post_relay.cli.load_meta_graph_config",
        lambda env_file=None: MetaGraphConfig(access_token="token", instagram_account_id="ig-account"),
    )
    monkeypatch.setattr(
        "post_relay.cli.execute_reel_publish_validation",
        lambda *args, **kwargs: prepare_reel_publish_validation(connection, draft.id, video_url="https://tunnel.example/clip.mp4").__class__(
            draft_id=draft.id,
            status="published",
            video_url="https://tunnel.example/clip.mp4",
            video_url_sha256="abc123",
            caption=prepare_reel_publish_validation(connection, draft.id, video_url="https://tunnel.example/clip.mp4").caption,
            caption_sha256="def456",
            container_id="container-1",
            status_code="FINISHED",
            published_media_id="media-1",
            status_message="ok",
            poll_attempts=2,
            elapsed_seconds=10,
        ),
    )

    result = runner.invoke(
        app,
        [
            "meta",
            "reel-publish-audit",
            "--post-id",
            str(draft.id),
            "--from-tunnel",
            "--json-out",
            str(json_path),
            "--db",
            str(tmp_path / "post_relay.sqlite"),
            "--env-file",
            str(tmp_path / ".env"),
        ],
    )

    assert result.exit_code == 0
    assert lifecycle == ["start", "stop"]


def test_write_reel_publish_audit_report_marks_missing_meta_credentials_structurally(tmp_path: Path):
    draft_id = 2
    json_path = tmp_path / "artifacts" / "reel-validation.json"
    report = ReelPublishValidationAuditReport(
        draft_id=draft_id,
        validation_result=ReelPublishValidationResult(
            draft_id=draft_id,
            status="planned",
            video_url="https://tunnel.example/clip.mp4",
            caption="caption",
            validation_run_id="reel-validate-2-abc123",
            source_mode="tunnel",
            meta_called=False,
            video_url_sha256="abc123",
            caption_sha256="def456",
        ),
        failures=("POST_RELAY_USER_ACCESS_TOKEN is required in the environment or private .env file",),
    )
    write_reel_publish_validation_audit_report(report, json_path)

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["failure_kinds"] == ["missing_access_token", "missing_meta_credentials"]
    assert payload["missing_access_token"] is True
    assert payload["missing_instagram_account_id"] is False
    assert payload["missing_meta_credentials"] is True


def test_cli_reel_publish_audit_writes_pass_json_artifact(tmp_path: Path, monkeypatch):
    connection, draft = _build_reel_ready_draft(tmp_path)
    json_path = tmp_path / "artifacts" / "reel-validation.json"

    monkeypatch.setattr("post_relay.cli.start_tunnel_session", lambda **kwargs: None)
    monkeypatch.setattr("post_relay.cli.stop_tunnel_session", lambda **kwargs: None)
    monkeypatch.setattr(
        "post_relay.cli.resolve_tunnel_publish_image_urls",
        lambda connection, draft_id, *, db_path: ["https://tunnel.example/clip.mp4"],
    )
    monkeypatch.setattr(
        "post_relay.cli.load_meta_graph_config",
        lambda env_file=None: MetaGraphConfig(access_token="token", instagram_account_id="ig-account"),
    )
    monkeypatch.setattr(
        "post_relay.cli.execute_reel_publish_validation",
        lambda *args, **kwargs: prepare_reel_publish_validation(connection, draft.id, video_url="https://tunnel.example/clip.mp4").__class__(
            draft_id=draft.id,
            status="published",
            video_url="https://tunnel.example/clip.mp4",
            video_url_sha256="abc123",
            caption=prepare_reel_publish_validation(connection, draft.id, video_url="https://tunnel.example/clip.mp4").caption,
            caption_sha256="def456",
            container_id="container-1",
            status_code="FINISHED",
            published_media_id="media-1",
            status_message="ok",
            poll_attempts=2,
            elapsed_seconds=10,
        ),
    )

    result = runner.invoke(
        app,
        [
            "meta",
            "reel-publish-audit",
            "--post-id",
            str(draft.id),
            "--from-tunnel",
            "--json-out",
            str(json_path),
            "--db",
            str(tmp_path / "post_relay.sqlite"),
            "--env-file",
            str(tmp_path / ".env"),
        ],
    )

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert result.exit_code == 0
    assert payload["ac8_3_status"] == "PASS"
    assert payload["status"] == "published"
    assert payload["meta_called"] is True
    assert payload["video_url_sha256"] == "abc123"
    assert payload["caption_sha256"] == "def456"


def _build_reel_ready_draft(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2026" / "kyoto-reel"
    folder.mkdir(parents=True)
    video_path = folder / "clip.mp4"
    _make_test_video(video_path, duration_seconds=4, size="720x1280")
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    config = PostRelayConfig(
        photo_sources=[PhotoSource(name="processed", root=root, source_type="processed_folder")],
        review_artifacts=ReviewArtifactsConfig(root=tmp_path / "artifacts"),
    )
    index_photo_sources(connection, config)
    build_candidate_groups(connection)
    candidate = list_candidate_groups(connection)[0]
    draft = create_draft_from_candidate(connection, candidate.id)
    connection.execute(
        "update drafts set caption = ?, status = ? where id = ?",
        ("Kyoto reel test.", DraftState.DRAFTING.value, draft.id),
    )
    submit_draft_for_review(connection, draft.id)
    approve_draft_content(connection, draft.id, approved_by="andrew")
    schedule_draft(connection, draft.id, scheduled_for="2026-05-05T09:30:00-07:00")
    request_publish_approval(connection, draft.id)
    approve_draft_for_publishing(connection, draft.id, approved_by="andrew")
    return connection, get_draft(connection, draft.id)


def _make_test_video(path: Path, *, duration_seconds: int, size: str):
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=black:s={size}:d={duration_seconds}",
            "-f",
            "lavfi",
            "-i",
            f"anullsrc=channel_layout=stereo:sample_rate=44100",
            "-shortest",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            path.as_posix(),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

from __future__ import annotations

import json
from pathlib import Path
import socket

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from post_relay.cli import app
from post_relay.daemon import create_daemon_app
from post_relay.db import connect_db, initialize_db
from post_relay.drafts import create_draft_from_candidate
from post_relay.repository import list_candidate_group_photo_paths, list_candidate_groups


runner = CliRunner()


def test_daemon_handshake_requires_api_key(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    client = TestClient(create_daemon_app(db_path=db_path, api_key="secret-key"))

    unauthorized = client.post("/lightroom/handshake")
    authorized = client.post(
        "/lightroom/handshake",
        headers={"X-Post-Relay-Api-Key": "secret-key"},
    )

    assert unauthorized.status_code == 401
    assert authorized.status_code == 200
    assert authorized.json()["capabilities"]["lightroom_ingest"] is True
    assert authorized.json()["protocol_version"] == 1


def test_daemon_handshake_rejects_protocol_mismatch(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    client = TestClient(create_daemon_app(db_path=db_path, api_key="secret-key"))

    response = client.post(
        "/lightroom/handshake",
        json={"plugin_version": "0.1.0", "protocol_version": 999},
        headers={"X-Post-Relay-Api-Key": "secret-key"},
    )

    assert response.status_code == 409
    assert "protocol mismatch" in response.json()["detail"].lower()


def test_daemon_ingest_creates_candidate_group_from_five_photos(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    client = TestClient(create_daemon_app(db_path=db_path, api_key="secret-key"))
    photo_dir = tmp_path / "exports" / "2026" / "osaka"
    photo_dir.mkdir(parents=True)
    payload = {
        "session_id": "session-1",
        "catalog_path": "/Users/test/Pictures/Lightroom/Main.lrcat",
        "collection_name": "Post Relay",
        "photos": [],
    }
    for index in range(1, 6):
        photo_path = photo_dir / f"{index:02d}-osaka.jpg"
        photo_path.write_bytes(b"fake image")
        payload["photos"].append(
            {"path": photo_path.as_posix(), "lr_image_id": index}
        )

    response = client.post(
        "/lightroom/ingest",
        json=payload,
        headers={"X-Post-Relay-Api-Key": "secret-key"},
    )

    assert response.status_code == 200
    connection = connect_db(db_path)
    initialize_db(connection)
    candidates = list_candidate_groups(connection)
    assert len(candidates) == 1
    assert candidates[0].photo_count == 5
    session_row = connection.execute(
        "select photo_count, status from lightroom_ingest_sessions where session_id = ?",
        ("session-1",),
    ).fetchone()
    assert session_row == (5, "completed")


def test_daemon_ingest_republish_updates_existing_draft_media_without_duplicate(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    client = TestClient(create_daemon_app(db_path=db_path, api_key="secret-key"))
    first_export = tmp_path / "exports" / "2026" / "kyoto" / "01-kyoto.jpg"
    first_export.parent.mkdir(parents=True)
    first_export.write_bytes(b"first export")
    second_export = tmp_path / "exports" / "2026" / "kyoto" / "01-kyoto-v2.jpg"
    second_export.write_bytes(b"second export")

    first_payload = {
        "session_id": "session-first",
        "catalog_path": "/Users/test/Pictures/Lightroom/Main.lrcat",
        "collection_name": "Post Relay",
        "photos": [{"path": first_export.as_posix(), "lr_image_id": 42}],
    }
    second_payload = {
        "session_id": "session-second",
        "catalog_path": "/Users/test/Pictures/Lightroom/Main.lrcat",
        "collection_name": "Post Relay",
        "photos": [{"path": second_export.as_posix(), "lr_image_id": 42}],
    }

    first_response = client.post(
        "/lightroom/ingest",
        json=first_payload,
        headers={"X-Post-Relay-Api-Key": "secret-key"},
    )
    assert first_response.status_code == 200
    candidate_id = list_candidate_groups(connection)[0].id
    draft = create_draft_from_candidate(connection, candidate_id)

    second_response = client.post(
        "/lightroom/ingest",
        json=second_payload,
        headers={"X-Post-Relay-Api-Key": "secret-key"},
    )

    assert second_response.status_code == 200
    refreshed = connect_db(db_path)
    initialize_db(refreshed)
    assert refreshed.execute("select count(*) from photos").fetchone()[0] == 1
    assert list_candidate_group_photo_paths(refreshed, draft.candidate_group_id) == [second_export.as_posix()]


def test_cli_lightroom_install_plugin_is_idempotent(tmp_path: Path):
    modules_dir = tmp_path / "Lightroom" / "Modules"

    first = runner.invoke(
        app,
        ["lightroom", "install-plugin", "--modules-dir", str(modules_dir)],
    )
    second = runner.invoke(
        app,
        ["lightroom", "install-plugin", "--modules-dir", str(modules_dir)],
    )

    plugin_root = modules_dir / "post-relay.lrdevplugin"
    assert first.exit_code == 0
    assert second.exit_code == 0
    assert plugin_root.is_dir()
    assert (plugin_root / "Info.lua").is_file()
    assert "Restart Lightroom" in first.output


def test_cli_lightroom_validate_plugin_reports_success():
    result = runner.invoke(app, ["lightroom", "validate-plugin"])

    assert result.exit_code == 0
    assert "bundle valid" in result.output.lower()
    assert "install-plugin" in result.output


def test_cli_lightroom_validate_plugin_writes_json_artifact(tmp_path: Path):
    artifact_path = tmp_path / "adobe-plugin-validation.json"

    result = runner.invoke(
        app,
        ["lightroom", "validate-plugin", "--json-out", str(artifact_path)],
    )

    payload = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert result.exit_code == 0
    assert "Plugin validation JSON written to" in result.output
    assert payload["basic_validation_passed"] is True
    assert payload["errors"] == []


def test_daemon_api_key_cli_is_stable(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"

    first = runner.invoke(app, ["daemon", "api-key", "--db", str(db_path)])
    second = runner.invoke(app, ["daemon", "api-key", "--db", str(db_path)])

    assert first.exit_code == 0
    assert second.exit_code == 0
    assert first.output.strip() == second.output.strip()


def test_daemon_start_status_stop(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    port = _free_port()

    start = runner.invoke(app, ["daemon", "start", "--port", str(port), "--db", str(db_path)])
    try:
        status = runner.invoke(app, ["daemon", "status", "--db", str(db_path)])
        assert start.exit_code == 0
        assert status.exit_code == 0
        assert f"http://127.0.0.1:{port}" in status.output
    finally:
        stop = runner.invoke(app, ["daemon", "stop", "--db", str(db_path)])
        assert stop.exit_code == 0
    stopped = runner.invoke(app, ["daemon", "status", "--db", str(db_path)])
    assert "offline" in stopped.output.lower()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])

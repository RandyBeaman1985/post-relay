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


def test_cli_lightroom_runtime_audit_writes_fail_json_without_install_or_attestation(tmp_path: Path):
    artifact_path = tmp_path / "lightroom-validation-macos.json"
    modules_dir = tmp_path / "Lightroom" / "Modules"

    from unittest.mock import patch

    with patch("post_relay.lightroom_plugin.detect_lightroom_application", return_value=(None, None)):
        result = runner.invoke(
            app,
            [
                "lightroom",
                "runtime-audit",
                "--platform",
                "macos",
                "--modules-dir",
                str(modules_dir),
                "--json-out",
                str(artifact_path),
            ],
        )

    payload = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert result.exit_code == 2
    assert "Lightroom runtime audit (macos)" in result.output
    assert payload["detected_runtime_host_platform"] == "macos"
    assert payload["detected_runtime_host_matches_requested_platform"] is True
    assert payload["detected_lightroom_app_path"] is None
    assert payload["detected_lightroom_version"] is None
    assert payload["publish_service_visible"] is False
    assert payload["publish_five_photos_ok"] is False
    assert payload["installed_bundle_present"] is False


def test_cli_lightroom_runtime_audit_passes_with_installed_bundle_and_attestation(tmp_path: Path):
    modules_dir = tmp_path / "Lightroom" / "Modules"
    runner.invoke(app, ["lightroom", "install-plugin", "--modules-dir", str(modules_dir)])
    attestation_path = tmp_path / "runtime-attestation.json"
    evidence_path = tmp_path / "lightroom-runtime-proof.txt"
    evidence_path.write_text("lightroom runtime verification proof", encoding="utf-8")
    installed_root = modules_dir / "post-relay.lrdevplugin"
    attestation_path.write_text(
        json.dumps(
            {
                "platform": "macos",
                "modules_dir": modules_dir.as_posix(),
                "installed_plugin_root": installed_root.as_posix(),
                "checked_at": "2026-05-29T06:15:00Z",
                "attested_by": "davey",
                "publish_service_visible": True,
                "publish_five_photos_ok": True,
                "tested_photo_count": 5,
                "evidence_reference": evidence_path.as_posix(),
                "lightroom_version": "14.3",
                "notes": "Manual runtime validation passed.",
            }
        ),
        encoding="utf-8",
    )
    artifact_path = tmp_path / "lightroom-validation-macos.json"

    from unittest.mock import patch

    with patch("post_relay.lightroom_plugin.detect_lightroom_application", return_value=(None, None)):
        result = runner.invoke(
            app,
            [
                "lightroom",
                "runtime-audit",
                "--platform",
                "macos",
                "--modules-dir",
                str(modules_dir),
                "--attestation-file",
                str(attestation_path),
                "--json-out",
                str(artifact_path),
            ],
        )

    payload = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert result.exit_code == 0
    assert payload["detected_lightroom_app_path"] is None
    assert payload["detected_lightroom_version"] is None
    assert payload["installed_bundle_present"] is True
    assert payload["plugin_bundle_valid"] is True
    assert payload["publish_service_visible"] is True
    assert payload["publish_five_photos_ok"] is True
    assert payload["attestation_attested_by"] == "davey"
    assert payload["attestation_tested_photo_count"] == 5
    assert payload["attestation_evidence_sha256"] is not None
    assert payload["attestation_failures"] == []


def test_cli_lightroom_runtime_audit_rejects_placeholder_like_attestation(tmp_path: Path):
    modules_dir = tmp_path / "Lightroom" / "Modules"
    runner.invoke(app, ["lightroom", "install-plugin", "--modules-dir", str(modules_dir)])
    attestation_path = tmp_path / "runtime-attestation.json"
    attestation_path.write_text(
        json.dumps(
            {
                "platform": "macos",
                "modules_dir": modules_dir.as_posix(),
                "installed_plugin_root": (modules_dir / "post-relay.lrdevplugin").as_posix(),
                "checked_at": "",
                "attested_by": "",
                "publish_service_visible": True,
                "publish_five_photos_ok": True,
                "tested_photo_count": 0,
                "evidence_reference": "",
                "lightroom_version": "",
                "notes": "Set publish_service_visible/publish_five_photos_ok to true only after manual Lightroom runtime verification with the installed Post Relay Publish Service.",
            }
        ),
        encoding="utf-8",
    )
    artifact_path = tmp_path / "lightroom-validation-macos.json"

    from unittest.mock import patch

    with patch(
        "post_relay.lightroom_plugin.detect_lightroom_application",
        return_value=("/Applications/Adobe Lightroom.app", "9.1"),
    ):
        result = runner.invoke(
            app,
            [
                "lightroom",
                "runtime-audit",
                "--platform",
                "macos",
                "--modules-dir",
                str(modules_dir),
                "--attestation-file",
                str(attestation_path),
                "--json-out",
                str(artifact_path),
            ],
        )

    payload = json.loads(artifact_path.read_text(encoding="utf-8"))

    assert result.exit_code == 2
    assert "Runtime attestation is incomplete." in payload["errors"]
    assert "Runtime attestation field 'lightroom_app_path' is missing." in payload["errors"]
    assert "Runtime attestation field 'checked_at' is missing." in payload["errors"]
    assert "Runtime attestation field 'attested_by' is missing." in payload["errors"]
    assert "Runtime attestation field 'lightroom_version' is missing." in payload["errors"]
    assert "Runtime attestation field 'tested_photo_count' must be at least 5." in payload["errors"]
    assert "Runtime attestation notes still contain the generated placeholder text." in payload["errors"]
    assert "Runtime attestation field 'checked_at' is missing." in payload["attestation_failures"]
    assert payload["attestation_attested_by"] is None
    assert payload["attestation_tested_photo_count"] == 0

    payload = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert result.exit_code == 2
    assert payload["attestation_present"] is False
    assert "incomplete" in "\n".join(payload["errors"]).lower()


def test_build_lightroom_runtime_report_detects_installed_app_version(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from post_relay.lightroom_plugin import build_lightroom_runtime_validation_report

    modules_dir = tmp_path / "Lightroom" / "Modules"
    monkeypatch.setattr(
        "post_relay.lightroom_plugin.detect_lightroom_application",
        lambda platform: ("/Applications/Adobe Lightroom.app", "9.1"),
    )
    monkeypatch.setattr(
        "post_relay.lightroom_plugin.detect_lightroom_plugin_runtime_load",
        lambda **kwargs: (True, True, ("/Users/daveyranda/Library/Application Support/Adobe/Lightroom/Modules/post-relay.lrdevplugin/Info.lua",)),
    )

    report = build_lightroom_runtime_validation_report(platform="macos", modules_dir=modules_dir)

    assert report.detected_lightroom_app_path == "/Applications/Adobe Lightroom.app"
    assert report.detected_runtime_host_platform == "macos"
    assert report.detected_runtime_host_matches_requested_platform is True
    assert report.detected_lightroom_version == "9.1"
    assert report.detected_lightroom_product_variant == "lightroom_cloud"
    assert report.detected_lightroom_supported_for_plugin_sdk is False
    assert report.detected_lightroom_process_running is True
    assert report.detected_plugin_bundle_loaded is True
    assert (
        "Detected installed Adobe Lightroom app is not Lightroom Classic; the Lua Lightroom plugin SDK targets Lightroom Classic."
        in report.errors
    )


def test_build_lightroom_runtime_report_flags_running_process_without_loaded_plugin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from post_relay.lightroom_plugin import build_lightroom_runtime_validation_report

    modules_dir = tmp_path / "Lightroom" / "Modules"
    installed_root = modules_dir / "post-relay.lrdevplugin"
    installed_root.mkdir(parents=True)
    for name in ("Info.lua", "PostRelayPublishServiceProvider.lua", "PostRelayPublishSettings.lua", "PostRelayHttp.lua"):
        (installed_root / name).write_text("", encoding="utf-8")
    monkeypatch.setattr(
        "post_relay.lightroom_plugin.detect_lightroom_application",
        lambda platform: ("/Applications/Adobe Lightroom.app", "9.1"),
    )
    monkeypatch.setattr(
        "post_relay.lightroom_plugin.detect_lightroom_plugin_runtime_load",
        lambda **kwargs: (True, False, ()),
    )
    monkeypatch.setattr(
        "post_relay.lightroom_plugin._collect_plugin_bundle_errors",
        lambda path: [],
    )

    report = build_lightroom_runtime_validation_report(platform="macos", modules_dir=modules_dir)

    assert report.detected_lightroom_process_running is True
    assert report.detected_plugin_bundle_loaded is False
    assert "Running Lightroom process does not appear to have the installed Post Relay plugin bundle loaded." in report.errors


def test_infer_lightroom_product_variant_distinguishes_classic_from_cloud():
    from post_relay.lightroom_plugin import infer_lightroom_product_variant

    assert infer_lightroom_product_variant("/Applications/Adobe Lightroom Classic.app") == "lightroom_classic"
    assert (
        infer_lightroom_product_variant("/Applications/Adobe Lightroom Classic/Adobe Lightroom Classic.app")
        == "lightroom_classic"
    )
    assert infer_lightroom_product_variant(r"C:\\Program Files\\Adobe\\Adobe Lightroom Classic\\LightroomClassic.exe") == (
        "lightroom_classic"
    )
    assert infer_lightroom_product_variant("/Applications/Adobe Lightroom.app") == "lightroom_cloud"
    assert infer_lightroom_product_variant(r"C:\\Program Files\\Adobe\\Adobe Lightroom\\Lightroom.exe") == (
        "lightroom_cloud"
    )


def test_detect_lightroom_application_finds_nested_macos_classic_bundle(monkeypatch: pytest.MonkeyPatch):
    from pathlib import Path

    from post_relay.lightroom_plugin import detect_lightroom_application

    nested = "/Applications/Adobe Lightroom Classic/Adobe Lightroom Classic.app"

    def fake_exists(self: Path) -> bool:
        if self.as_posix() == nested:
            return True
        return False

    monkeypatch.setattr(Path, "exists", fake_exists)
    monkeypatch.setattr(
        "post_relay.lightroom_plugin._read_lightroom_application_version",
        lambda path, platform: "15.3.1",
    )

    detected_path, detected_version = detect_lightroom_application("macos")

    assert detected_path == nested
    assert detected_version == "15.3.1"


def test_detect_lightroom_classic_entitlement_reads_creative_cloud_logs(monkeypatch, tmp_path: Path):
    from post_relay.lightroom_plugin import detect_lightroom_classic_entitlement

    logs_dir = tmp_path / "Library" / "Logs" / "CreativeCloud" / "ACC"
    logs_dir.mkdir(parents=True)
    (logs_dir / "ACC.log").write_text(
        '05/28/26 02:44:36:377 | [INFO] | CCAppsUI: AppsStoreProvider: getAppsWithActiveLicense: [{"sapcode":"LTRM","codexVersion":"15.3"}]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("post_relay.lightroom_plugin.sys.platform", "darwin")
    monkeypatch.setattr("post_relay.lightroom_plugin.Path.home", lambda: tmp_path)

    signal = detect_lightroom_classic_entitlement()

    assert signal is not None
    assert signal.detected_version == "15.3"
    assert signal.source_path.endswith("/Library/Logs/CreativeCloud/ACC/ACC.log")


def test_build_lightroom_runtime_report_flags_requested_platform_mismatch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from post_relay.lightroom_plugin import build_lightroom_runtime_validation_report

    modules_dir = tmp_path / "Lightroom" / "Modules"
    monkeypatch.setattr(
        "post_relay.lightroom_plugin.current_lightroom_runtime_host_platform",
        lambda: "macos",
    )
    monkeypatch.setattr(
        "post_relay.lightroom_plugin.detect_lightroom_application",
        lambda platform: (None, None),
    )

    report = build_lightroom_runtime_validation_report(platform="windows", modules_dir=modules_dir)

    assert report.detected_runtime_host_platform == "macos"
    assert report.detected_runtime_host_matches_requested_platform is False
    assert (
        "Requested Lightroom runtime validation platform 'windows' does not match the current host platform 'macos'. Capture this artifact on a matching host."
        in report.errors
    )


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

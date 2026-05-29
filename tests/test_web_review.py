from pathlib import Path
import time

from fastapi.testclient import TestClient
from typer.testing import CliRunner
from websockets.sync.client import connect as websocket_connect

from post_relay.approvals import approve_draft_content, submit_draft_for_review
from post_relay.candidates import build_candidate_groups
from post_relay.cli import app
from post_relay.config import PhotoSource, PostRelayConfig
from post_relay.contact_sheet_design import ContactSheetPhoto, crop_box
from post_relay.db import connect_db, initialize_db
from post_relay.drafts import create_draft_from_candidate
from post_relay.indexer import index_photo_sources
from post_relay.media_selection import apply_draft_media_selection, build_draft_media_plan
from post_relay.repository import get_draft, list_active_approvals, list_candidate_groups, list_media_crops
from post_relay.state import DraftState
from post_relay.web_review import (
    WebReviewController,
    create_web_review_app,
    read_web_review_session,
    start_web_review_server,
    stop_web_review_server,
    web_review_status,
)


runner = CliRunner()


def test_web_review_api_requires_valid_session_token(tmp_path: Path):
    connection, draft, _folder = _build_fixture_draft(tmp_path)
    client = TestClient(
        create_web_review_app(
            WebReviewController(
                db_path=tmp_path / "post_relay.sqlite",
                draft_id=draft.id,
                session_token="secret-token",
                shutdown_grace_seconds=5,
            )
        )
    )

    unauthorized = client.get(f"/api/drafts/{draft.id}")
    authorized = client.get(f"/api/drafts/{draft.id}?token=secret-token")

    assert unauthorized.status_code == 401
    assert authorized.status_code == 200
    assert authorized.json()["draft_id"] == draft.id


def test_web_review_reorder_updates_media_plan_order(tmp_path: Path):
    connection, draft, folder = _build_fixture_draft(tmp_path)
    client = _client_for(tmp_path, draft.id)
    state = client.get(f"/api/drafts/{draft.id}?token=secret-token").json()
    included_ids = [item["photo_id"] for item in state["items"] if item["include_status"] == "included"]
    reordered = [included_ids[2], included_ids[0], included_ids[1], included_ids[3]]

    response = client.post(
        f"/api/drafts/{draft.id}/reorder?token=secret-token",
        json={"photo_ids": reordered},
    )

    assert response.status_code == 200
    plan = build_draft_media_plan(connection, draft.id)
    assert [Path(item.local_file_path).name for item in plan.items[:4]] == [
        "03-hero.jpg",
        "01-wide.jpg",
        "02-detail.jpg",
        "04-duplicate.jpg",
    ]


def test_web_review_lead_change_invalidates_active_approval(tmp_path: Path):
    connection, draft, _folder = _build_fixture_draft(tmp_path)
    submit_draft_for_review(connection, draft.id)
    approve_draft_content(connection, draft.id, approved_by="andrew")
    assert list_active_approvals(connection, draft.id)
    client = _client_for(tmp_path, draft.id)
    state = client.get(f"/api/drafts/{draft.id}?token=secret-token").json()
    target_photo_id = state["items"][2]["photo_id"]

    response = client.post(
        f"/api/drafts/{draft.id}/lead?token=secret-token",
        json={"photo_id": target_photo_id},
    )

    assert response.status_code == 200
    assert list_active_approvals(connection, draft.id) == []
    assert get_draft(connection, draft.id).status == DraftState.NEEDS_EDITS.value


def test_web_review_crop_saves_media_crop_and_plan_uses_override(tmp_path: Path):
    connection, draft, _folder = _build_fixture_draft(tmp_path)
    client = _client_for(tmp_path, draft.id)
    state = client.get(f"/api/drafts/{draft.id}?token=secret-token").json()
    photo_id = state["items"][0]["photo_id"]

    response = client.post(
        f"/api/drafts/{draft.id}/crop?token=secret-token",
        json={"photo_id": photo_id, "aspect": "4:5", "x": 0.1, "y": 0.2, "w": 0.6, "h": 0.7},
    )

    assert response.status_code == 200
    crops = list_media_crops(connection, draft.id)
    assert len(crops) == 1
    assert crops[0].photo_id == photo_id
    plan = build_draft_media_plan(connection, draft.id)
    item = next(item for item in plan.items if item.photo_id == photo_id)
    photo = ContactSheetPhoto(
        n=item.review_number,
        file=Path(item.local_file_path).name,
        src=item.local_file_path,
        w=160,
        h=160,
        ratio=item.crop_ratio,
        ax=item.crop_anchor_x,
        ay=item.crop_anchor_y,
        tight=item.crop_tightness,
        crop_x=item.crop_box_x,
        crop_y=item.crop_box_y,
        crop_w=item.crop_box_width,
        crop_h=item.crop_box_height,
    )
    box = crop_box(photo)
    assert (box.x, box.y, box.w, box.h) == (0.1, 0.2, 0.6, 0.7)


def test_web_review_websocket_pushes_refresh_after_external_cli_edit(tmp_path: Path):
    connection, draft, _folder = _build_fixture_draft(tmp_path)
    client = _client_for(tmp_path, draft.id)

    with client.websocket_connect(f"/ws/drafts/{draft.id}?token=secret-token") as websocket:
        initial = websocket.receive_json()
        assert initial["type"] == "state"
        apply_draft_media_selection(connection, draft.id, lead=2, remove=[4])
        refreshed = websocket.receive_json()
        assert refreshed["type"] == "refresh"
        assert refreshed["draft"]["items"][0]["role"] == "primary"


def test_cli_drafts_review_web_and_web_stop_manage_local_session(tmp_path: Path):
    connection, draft, _folder = _build_fixture_draft(tmp_path)

    start = runner.invoke(
        app,
        [
            "drafts",
            "review",
            "--post-id",
            str(draft.id),
            "--web",
            "--no-open-browser",
            "--db",
            str(tmp_path / "post_relay.sqlite"),
        ],
    )
    status = runner.invoke(app, ["web", "status", "--db", str(tmp_path / "post_relay.sqlite")])
    stop = runner.invoke(app, ["web", "stop", "--db", str(tmp_path / "post_relay.sqlite")])

    assert start.exit_code == 0
    assert "Web review launched for post" in start.output
    assert status.exit_code == 0
    assert "Web review active for post" in status.output
    assert stop.exit_code == 0
    assert "Stopped the active local web review session." in stop.output


def test_spawned_web_review_server_auto_shuts_down_after_websocket_disconnect(tmp_path: Path):
    connection, draft, _folder = _build_fixture_draft(tmp_path)
    db_path = tmp_path / "post_relay.sqlite"
    session = start_web_review_server(db_path=db_path, draft_id=draft.id, open_browser=False, shutdown_grace_seconds=2)
    try:
        for _ in range(30):
            if "Web review active for post" in web_review_status(db_path=db_path):
                break
            time.sleep(0.1)
        with websocket_connect(f"ws://127.0.0.1:{session.port}/ws/drafts/{draft.id}?token={session.token}") as websocket:
            initial = websocket.recv()
            assert "state" in initial
        for _ in range(50):
            if "No local web review session is active." in web_review_status(db_path=db_path):
                break
            time.sleep(0.1)
        assert "No local web review session is active." in web_review_status(db_path=db_path)
    finally:
        stop_web_review_server(db_path=db_path)


def _client_for(tmp_path: Path, draft_id: int) -> TestClient:
    return TestClient(
        create_web_review_app(
            WebReviewController(
                db_path=tmp_path / "post_relay.sqlite",
                draft_id=draft_id,
                session_token="secret-token",
                shutdown_grace_seconds=5,
            )
        )
    )


def _build_fixture_draft(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2025" / "tokyo"
    folder.mkdir(parents=True)
    for filename in ["01-wide.jpg", "02-detail.jpg", "03-hero.jpg", "04-duplicate.jpg"]:
        (folder / filename).write_bytes(b"fake image")
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    config = PostRelayConfig(
        photo_sources=[PhotoSource(name="processed", root=root, source_type="processed_folder")]
    )
    index_photo_sources(connection, config)
    build_candidate_groups(connection)
    candidate = list_candidate_groups(connection)[0]
    draft = create_draft_from_candidate(connection, candidate.id)
    return connection, draft, folder

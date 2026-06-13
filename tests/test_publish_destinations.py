from pathlib import Path
import threading
import time

from PIL import Image
from typer.testing import CliRunner

from post_relay.approvals import approve_draft_content, submit_draft_for_review
from post_relay.candidates import build_candidate_groups
from post_relay.cli import app
from post_relay.config import PhotoSource, PostRelayConfig
from post_relay.db import connect_db, initialize_db
from post_relay.drafts import create_draft_from_candidate
from post_relay.indexer import index_photo_sources
from post_relay.publish_destinations import (
    DESTINATION_BLUESKY,
    DESTINATION_MASTODON,
    DESTINATION_META,
    BlueskyConfig,
    BlueskyClient,
    DestinationPublishResult,
    MastodonClient,
    MastodonConfig,
    ThreadsConfig,
    ThreadsClient,
    _publish_meta_destination,
    adapt_caption_for_destination,
    build_multi_destination_plan,
    execute_multi_destination_publish,
    prepare_bluesky_image_bytes,
    render_publish_attempt_status,
    resolve_enabled_destinations,
    set_enabled_destinations,
    load_threads_config,
)
from post_relay.repository import get_draft, list_candidate_groups, list_publish_attempts
from post_relay.scheduling import (
    approve_draft_for_publishing,
    request_publish_approval,
    schedule_draft,
)
from post_relay.state import DraftState


runner = CliRunner()


def _build_ready_draft(tmp_path: Path, *, post_type: str = "single_image"):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    if post_type == "carousel":
        (folder / "garden.jpg").write_bytes(b"fake image")
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    config = PostRelayConfig(
        photo_sources=[PhotoSource(name="processed", root=root, source_type="processed_folder")]
    )
    index_photo_sources(connection, config)
    build_candidate_groups(connection)
    candidate = list_candidate_groups(connection)[0]
    draft = create_draft_from_candidate(connection, candidate.id)
    connection.execute(
        "update drafts set caption = ?, status = ?, post_type = ? where id = ?",
        ("A publishable caption for other destinations.", DraftState.DRAFTING.value, post_type, draft.id),
    )
    submit_draft_for_review(connection, draft.id)
    approve_draft_content(connection, draft.id, approved_by="andrew")
    schedule_draft(connection, draft.id, scheduled_for="2026-05-05T09:30:00-07:00")
    request_publish_approval(connection, draft.id)
    approve_draft_for_publishing(connection, draft.id, approved_by="andrew")
    return connection, get_draft(connection, draft.id), db_path


def _write_destination_env(path: Path) -> Path:
    path.write_text(
        "\n".join(
            [
                "POST_RELAY_USER_ACCESS_TOKEN=test-user-token",
                "POST_RELAY_BLUESKY_HANDLE=travel.test",
                "POST_RELAY_BLUESKY_APP_PASSWORD=test-app-password",
                "POST_RELAY_MASTODON_INSTANCE=https://mastodon.example",
                "POST_RELAY_MASTODON_ACCESS_TOKEN=test-mastodon-token",
            ]
        ),
        encoding="utf-8",
    )
    return path


def test_load_threads_config_accepts_meta_access_token_alias(tmp_path: Path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("META_ACCESS_TOKEN=alias-meta-token\n", encoding="utf-8")
    monkeypatch.delenv("POST_RELAY_USER_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("META_ACCESS_TOKEN", raising=False)

    config = load_threads_config(env_file=env_file)

    assert config.access_token == "alias-meta-token"


def test_draft_destinations_default_and_cli_set_show(tmp_path: Path):
    connection, draft, db_path = _build_ready_draft(tmp_path)

    assert resolve_enabled_destinations(connection, draft.id) == [DESTINATION_META]

    set_result = runner.invoke(
        app,
        [
            "drafts",
            "destinations",
            "set",
            "--post-id",
            str(draft.id),
            "--destinations",
            "bluesky,mastodon",
            "--db",
            str(db_path),
        ],
    )
    show_result = runner.invoke(
        app,
        ["drafts", "destinations", "show", "--post-id", str(draft.id), "--db", str(db_path)],
    )

    assert set_result.exit_code == 0
    assert "Saved destinations for post" in set_result.output
    assert show_result.exit_code == 0
    assert "bluesky, mastodon" in show_result.output


def test_build_multi_destination_plan_blocks_meta_without_public_urls(tmp_path: Path):
    connection, draft, db_path = _build_ready_draft(tmp_path)
    env_file = _write_destination_env(tmp_path / ".env")
    set_enabled_destinations(connection, draft.id, destinations=[DESTINATION_META, DESTINATION_BLUESKY])

    plan = build_multi_destination_plan(
        connection,
        draft.id,
        db_path=db_path,
        config_path=tmp_path / "missing-photo-sources.yaml",
        env_file=env_file,
    )

    assert plan.public_url_source == "none"
    by_destination = {item.destination: item for item in plan.destinations}
    assert by_destination[DESTINATION_META].ready is False
    assert "requires one public URL" in by_destination[DESTINATION_META].validation_message
    assert by_destination[DESTINATION_BLUESKY].ready is True


def test_adapt_caption_for_bluesky_truncates_to_limit():
    sentence = "Kyoto alleys glow after rain and the lanterns keep pulling me forward. "
    caption = sentence * 8

    adapted = adapt_caption_for_destination(caption, destination=DESTINATION_BLUESKY)

    assert len(adapted) <= 300
    assert adapted.endswith("…")


def test_execute_multi_destination_publish_records_partial_success(tmp_path: Path):
    connection, draft, db_path = _build_ready_draft(tmp_path)
    env_file = _write_destination_env(tmp_path / ".env")
    set_enabled_destinations(connection, draft.id, destinations=[DESTINATION_BLUESKY, DESTINATION_MASTODON])

    result = execute_multi_destination_publish(
        connection,
        draft.id,
        db_path=db_path,
        config_path=tmp_path / "missing-photo-sources.yaml",
        env_file=env_file,
        now="2026-05-05T09:30:00-07:00",
        publisher_overrides={
            DESTINATION_BLUESKY: lambda **_kwargs: DestinationPublishResult(
                destination=DESTINATION_BLUESKY,
                status="published",
                caption="A publishable caption for other destinations.",
                published_media_id="at://did:plc:test/app.bsky.feed.post/abc123",
                published_url="https://bsky.app/profile/travel.test/post/abc123",
            ),
            DESTINATION_MASTODON: lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("mastodon exploded")),
        },
    )

    attempts = list_publish_attempts(connection, draft.id)

    assert result.final_status == DraftState.POSTED.value
    assert [item.destination for item in result.results] == [DESTINATION_BLUESKY, DESTINATION_MASTODON]
    assert [item.status for item in result.results] == ["published", "failed"]
    assert len(attempts) == 2
    assert attempts[0].destination == DESTINATION_BLUESKY
    assert attempts[0].published_url == "https://bsky.app/profile/travel.test/post/abc123"
    assert attempts[1].destination == DESTINATION_MASTODON
    assert attempts[1].status == "failed"
    assert attempts[1].status_message == "mastodon exploded"
    assert get_draft(connection, draft.id).status == DraftState.POSTED.value
    status_text = render_publish_attempt_status(connection, draft.id)
    assert "bluesky: published" in status_text
    assert "Published URL: https://bsky.app/profile/travel.test/post/abc123" in status_text
    assert "mastodon: failed" in status_text


def test_execute_multi_destination_publish_runs_ready_destinations_in_parallel(tmp_path: Path):
    connection, draft, db_path = _build_ready_draft(tmp_path)
    env_file = _write_destination_env(tmp_path / ".env")
    set_enabled_destinations(connection, draft.id, destinations=[DESTINATION_BLUESKY, DESTINATION_MASTODON])
    started = {
        DESTINATION_BLUESKY: threading.Event(),
        DESTINATION_MASTODON: threading.Event(),
    }
    observed_parallel: list[str] = []

    def _parallel_override(destination: str, other: str):
        def _publish(**_kwargs):
            started[destination].set()
            if not started[other].wait(timeout=0.25):
                raise RuntimeError(f"{destination} did not observe {other} starting")
            observed_parallel.append(destination)
            time.sleep(0.05)
            return DestinationPublishResult(
                destination=destination,
                status="published",
                caption="A publishable caption for other destinations.",
                published_media_id=f"{destination}-123",
                published_url=f"https://example.com/{destination}/123",
            )

        return _publish

    result = execute_multi_destination_publish(
        connection,
        draft.id,
        db_path=db_path,
        config_path=tmp_path / "missing-photo-sources.yaml",
        env_file=env_file,
        now="2026-05-05T09:30:00-07:00",
        publisher_overrides={
            DESTINATION_BLUESKY: _parallel_override(DESTINATION_BLUESKY, DESTINATION_MASTODON),
            DESTINATION_MASTODON: _parallel_override(DESTINATION_MASTODON, DESTINATION_BLUESKY),
        },
    )

    assert result.final_status == DraftState.POSTED.value
    assert sorted(observed_parallel) == [DESTINATION_BLUESKY, DESTINATION_MASTODON]


def test_prepare_bluesky_image_bytes_auto_resizes_under_limit(tmp_path: Path):
    source = tmp_path / "oversized.png"
    image = Image.effect_noise((2800, 2800), 100).convert("RGB")
    image.save(source, format="PNG")
    assert source.stat().st_size > 1_000_000

    content, mime_type = prepare_bluesky_image_bytes(source)

    assert mime_type == "image/jpeg"
    assert len(content) <= 1_000_000
    assert content[:2] == b"\xff\xd8"


def test_threads_client_uses_expected_transport_contract():
    calls: list[tuple[str, str, object, dict[str, str] | None]] = []

    def fake_transport(method, url, params, *, headers=None, json_body=None, body=None):
        assert json_body is None
        assert body is None
        calls.append((method, url, params, headers))
        if url.endswith("/me"):
            return {"id": "me", "username": "travel.test"}
        if url.endswith("/me/threads"):
            return {"id": "container-1"}
        if url.endswith("/container-1/"):
            return {"status": "FINISHED"}
        if url.endswith("/me/threads_publish"):
            return {"id": "post-1"}
        if url.endswith("/post-1"):
            return {"id": "post-1", "permalink": "https://threads.net/post-1"}
        raise AssertionError(f"Unexpected Threads call: {method} {url}")

    client = ThreadsClient(
        config=ThreadsConfig(access_token="thread-token", user_id="me"),
        transport=fake_transport,
    )

    profile = client.get_profile()
    container_id = client.create_image_container("https://example.com/pic.jpg", text="Caption", alt_text="Alt text")
    status = client.get_container_status(container_id)
    published_id = client.publish_container(container_id)
    details = client.get_post_details(published_id)

    assert profile["username"] == "travel.test"
    assert container_id == "container-1"
    assert status["status"] == "FINISHED"
    assert published_id == "post-1"
    assert details["permalink"] == "https://threads.net/post-1"
    assert calls[0][3] == {"Authorization": "Bearer thread-token"}
    assert calls[1][2] == {
        "media_type": "IMAGE",
        "image_url": "https://example.com/pic.jpg",
        "text": "Caption",
        "alt_text": "Alt text",
    }


def test_bluesky_client_uses_expected_transport_contract():
    calls: list[tuple[str, str, dict[str, str] | None, object, bytes | None]] = []

    def fake_transport(method, url, params, *, headers=None, json_body=None, body=None):
        calls.append((method, url, headers, json_body, body))
        if url.endswith("createSession"):
            return {"accessJwt": "jwt-123", "did": "did:plc:test", "handle": "travel.test"}
        if url.endswith("getSession"):
            return {"handle": "travel.test"}
        if url.endswith("uploadBlob"):
            assert body == b"image-bytes"
            return {"blob": {"$type": "blob", "ref": {"$link": "bafkrei"}}}
        if url.endswith("createRecord"):
            return {"uri": "at://did:plc:test/app.bsky.feed.post/abc123"}
        raise AssertionError(f"Unexpected Bluesky call: {method} {url}")

    client = BlueskyClient(
        config=BlueskyConfig(handle="travel.test", app_password="app-password"),
        transport=fake_transport,
    )

    session = client.create_session()
    profile = client.get_session(access_jwt=session["accessJwt"])
    blob = client.upload_blob(access_jwt=session["accessJwt"], content=b"image-bytes", mime_type="image/jpeg")
    record = client.create_record(
        access_jwt=session["accessJwt"],
        did=session["did"],
        record={"$type": "app.bsky.feed.post", "text": "Caption"},
    )

    assert profile["handle"] == "travel.test"
    assert blob["$type"] == "blob"
    assert record["uri"].endswith("/abc123")
    assert calls[0][3] == {"identifier": "travel.test", "password": "app-password"}
    assert calls[2][2] == {"Authorization": "Bearer jwt-123", "Content-Type": "image/jpeg"}


def test_mastodon_client_uses_expected_transport_contract():
    json_calls: list[tuple[str, str, object, dict[str, str] | None]] = []
    multipart_calls: list[tuple[str, str, dict[str, str], dict[str, tuple[str, bytes, str]], dict[str, str] | None]] = []

    def fake_transport(method, url, params, *, headers=None, json_body=None, body=None):
        assert json_body is None
        assert body is None
        json_calls.append((method, url, params, headers))
        if url.endswith("/api/v2/instance"):
            return {"configuration": {"statuses": {"max_characters": 500}}}
        if url.endswith("/api/v1/accounts/verify_credentials"):
            return {"acct": "travel.test"}
        if url.endswith("/api/v1/media/media-1"):
            return {"id": "media-1", "url": "https://mastodon.example/media-1.jpg"}
        if url.endswith("/api/v1/statuses"):
            return {"id": "status-1", "url": "https://mastodon.example/@travel.test/statuses/1"}
        raise AssertionError(f"Unexpected Mastodon JSON call: {method} {url}")

    def fake_multipart_transport(method, url, *, fields, files, headers=None):
        multipart_calls.append((method, url, fields, files, headers))
        return {"id": "media-1", "url": None}

    client = MastodonClient(
        config=MastodonConfig(instance_url="https://mastodon.example", access_token="mastodon-token"),
        transport=fake_transport,
        multipart_transport=fake_multipart_transport,
    )

    instance = client.get_instance()
    account = client.verify_credentials()
    upload = client.upload_media(
        filename="pic.jpg",
        content=b"image-bytes",
        mime_type="image/jpeg",
        description="Alt text",
    )
    media = client.get_media("media-1")
    status = client.post_status("Caption", media_ids=["media-1"])

    assert instance["configuration"]["statuses"]["max_characters"] == 500
    assert account["acct"] == "travel.test"
    assert upload["id"] == "media-1"
    assert media["url"].endswith("media-1.jpg")
    assert status["url"].endswith("/statuses/1")
    assert multipart_calls[0][2] == {"description": "Alt text"}
    assert multipart_calls[0][3]["file"] == ("pic.jpg", b"image-bytes", "image/jpeg")
    assert json_calls[-1][2] == [("status", "Caption"), ("media_ids[]", "media-1")]


def test_publish_meta_destination_uses_meta_graph_client_contract(monkeypatch):
    calls: list[tuple[str, object]] = []

    class FakeClient:
        def __init__(self, config):
            calls.append(("init", config.instagram_account_id))

        def create_image_container(self, account_id, *, image_url, caption, location_id):
            calls.append(("create_image_container", (account_id, image_url, caption, location_id)))
            return {"id": "container-1"}

        def get_media_container_status(self, container_id):
            calls.append(("get_media_container_status", container_id))
            return {"status_code": "FINISHED"}

        def publish_media(self, account_id, *, creation_id):
            calls.append(("publish_media", (account_id, creation_id)))
            return {"id": "published-1"}

    class FakeDraft:
        post_type = "single_image"

    class FakeConfig:
        instagram_account_id = "ig-123"

    monkeypatch.setattr("post_relay.publish_destinations.load_meta_graph_config", lambda env_file=None: FakeConfig())
    monkeypatch.setattr("post_relay.publish_destinations.MetaGraphClient", FakeClient)

    result = _publish_meta_destination(
        draft=FakeDraft(),
        caption="Caption",
        public_urls=["https://example.com/pic.jpg"],
        location_id="location-1",
        env_file=None,
    )

    assert result.destination == DESTINATION_META
    assert result.status == "published"
    assert result.published_media_id == "published-1"
    assert calls == [
        ("init", "ig-123"),
        ("create_image_container", ("ig-123", "https://example.com/pic.jpg", "Caption", "location-1")),
        ("get_media_container_status", "container-1"),
        ("publish_media", ("ig-123", "container-1")),
    ]


def test_cli_publish_status_shows_destination_attempts(tmp_path: Path):
    connection, draft, db_path = _build_ready_draft(tmp_path)
    env_file = _write_destination_env(tmp_path / ".env")
    set_enabled_destinations(connection, draft.id, destinations=[DESTINATION_BLUESKY])
    execute_multi_destination_publish(
        connection,
        draft.id,
        db_path=db_path,
        config_path=tmp_path / "missing-photo-sources.yaml",
        env_file=env_file,
        now="2026-05-05T09:30:00-07:00",
        publisher_overrides={
            DESTINATION_BLUESKY: lambda **_kwargs: DestinationPublishResult(
                destination=DESTINATION_BLUESKY,
                status="published",
                caption="A publishable caption for other destinations.",
                published_media_id="at://did:plc:test/app.bsky.feed.post/def456",
                published_url="https://bsky.app/profile/travel.test/post/def456",
            )
        },
    )

    result = runner.invoke(
        app,
        ["publish", "status", "--post-id", str(draft.id), "--db", str(db_path)],
    )

    assert result.exit_code == 0
    assert f"Publish status for post #{draft.id}" in result.output
    assert "bluesky: published" in result.output
    assert "Published URL: https://bsky.app/profile/travel.test/post/def456" in result.output

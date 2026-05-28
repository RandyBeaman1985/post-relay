import json
from pathlib import Path
from typing import Optional

from typer.testing import CliRunner

from post_relay.candidates import build_candidate_groups
from post_relay.cli import app
from post_relay.config import PhotoSource, PostRelayConfig
from post_relay.db import connect_db, initialize_db
from post_relay.drafts import create_draft_from_candidate
from post_relay.guided_draft import accept_guided_draft_package, build_guided_draft_package
from post_relay.indexer import index_photo_sources
from post_relay.repository import (
    create_publish_attempt,
    get_draft,
    get_guided_draft_package,
    list_caption_generations,
    list_candidate_groups,
    update_draft_content,
    upsert_published_post_snapshot,
    upsert_guided_draft_package,
)
from post_relay.user_goals import upsert_active_user_goal

runner = CliRunner()


def _build_fixture_draft(tmp_path: Path, filenames: Optional[list[str]] = None):
    root = tmp_path / "processed"
    folder = root / "2025" / "seoul"
    folder.mkdir(parents=True)
    for filename in filenames or ["01-hero.jpg", "02-detail.jpg", "03-night.jpg"]:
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
    return connection, draft


def test_build_guided_draft_package_recommends_post_type_and_questions_without_fabricating_location(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)

    package = build_guided_draft_package(
        connection,
        draft.id,
        story_angle="neon side streets after a long food walk",
        mood="cinematic and personal",
        audience_hook="hidden city texture",
        include="mention the warm noodle shop glow",
        avoid="do not say Tokyo",
    )

    assert package.draft_id == draft.id
    assert package.post_type_recommendation == "carousel"
    assert "3 selected photos" in package.post_type_rationale
    assert package.location_text is None
    assert any("Confirm the exact location/place" in question for question in package.context_questions)
    assert len(package.caption_options) == 3
    assert all(option.startswith(("Hidden", "A ", "What")) for option in package.caption_options)
    assert "#travelphotography" in package.hashtag_suggestions
    assert package.alt_text.startswith("Travel photo set")
    assert "followers" in package.growth_rationale
    assert any("warm noodle shop glow" in option for option in package.caption_options)
    assert "Tokyo" not in package.to_text()
    assert any("Confirm the trip name" in question for question in package.context_questions)
    assert any("Confirm the date" in question for question in package.context_questions)
    rendered = package.to_text()
    assert "Guided Post Package" in rendered
    assert "Do not fabricate" in rendered
    assert "Needs Andrew confirmation" in rendered


def test_accept_guided_draft_package_persists_fields_and_audited_rationale(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    package = build_guided_draft_package(
        connection,
        draft.id,
        location_text="Seoul, South Korea",
        story_angle="blue-hour food alleys",
        mood="cinematic",
        audience_hook="where the city starts glowing",
    )

    accepted = accept_guided_draft_package(connection, package, caption_index=2)

    updated = get_draft(connection, draft.id)
    stored = get_guided_draft_package(connection, draft.id)
    assert accepted.caption == package.caption_options[1]
    assert updated.caption == package.caption_options[1]
    assert updated.location_text == "Seoul, South Korea"
    assert json.loads(updated.hashtags_json) == package.hashtag_suggestions
    assert updated.alt_text == package.alt_text
    assert stored is not None
    assert stored.growth_rationale == package.growth_rationale
    assert stored.caption_options == package.caption_options


def test_accept_guided_draft_package_clears_stale_location_when_unconfirmed(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    update_draft_content(connection, draft.id, location_text="Old inferred place")
    package = build_guided_draft_package(
        connection,
        draft.id,
        story_angle="blue-hour food alleys",
        mood="cinematic",
        audience_hook="where the city starts glowing",
    )

    accept_guided_draft_package(connection, package, caption_index=1)

    updated = get_draft(connection, draft.id)
    assert updated.location_text is None


def test_upsert_guided_draft_package_can_store_unaccepted_package(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)

    record = upsert_guided_draft_package(
        connection,
        draft_id=draft.id,
        post_type_recommendation="carousel",
        post_type_rationale="Needs review",
        caption_options=["Option one"],
        hashtag_suggestions=["#travelphotography"],
        location_text=None,
        alt_text="Alt text",
        growth_rationale="Growth rationale",
        context_questions=["Confirm the date"],
    )

    assert record.accepted_at is None
    assert record.caption_options == ["Option one"]


def test_cli_guided_draft_package_plan_and_accept(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2025" / "seoul"
    folder.mkdir(parents=True)
    for filename in ["01-hero.jpg", "02-detail.jpg"]:
        (folder / filename).write_bytes(b"fake image")
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        f"""
photo_sources:
  - name: processed
    root: {root.as_posix()}
    source_type: processed_folder
""".strip()
    )
    db_path = tmp_path / "post_relay.sqlite"
    runner.invoke(app, ["index", "scan", "--config", str(config_path), "--db", str(db_path)])
    runner.invoke(app, ["candidates", "build", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "create", "--candidate-id", "1", "--db", str(db_path)])

    plan_result = runner.invoke(
        app,
        [
            "drafts",
            "guided-package-plan",
            "--post-id",
            "1",
            "--location",
            "Seoul, South Korea",
            "--story-angle",
            "night market alleys",
            "--mood",
            "cinematic",
            "--audience-hook",
            "food and light",
            "--db",
            str(db_path),
        ],
    )
    accept_result = runner.invoke(
        app,
        [
            "drafts",
            "guided-package-accept",
            "--post-id",
            "1",
            "--location",
            "Seoul, South Korea",
            "--story-angle",
            "night market alleys",
            "--mood",
            "cinematic",
            "--audience-hook",
            "food and light",
            "--caption-index",
            "1",
            "--db",
            str(db_path),
        ],
    )

    assert plan_result.exit_code == 0
    assert "Guided Post Package" in plan_result.output
    assert "Post type recommendation: carousel" in plan_result.output
    assert accept_result.exit_code == 0
    assert "Accepted guided post package for post #1" in accept_result.output
    assert "Caption:" in accept_result.output


class FakeCaptionClient:
    def __init__(self):
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        return {
            "options": [
                "First light over the alley, saved for the walk back.",
                "A quiet corner of Seoul that earns a second look.",
                "Night market details worth slowing down for.",
            ],
            "rationale": "Uses prior captions and the active goal to keep the hook specific.",
            "input_tokens": 120,
            "output_tokens": 80,
            "cached_input_tokens": 90,
            "model": request.model,
        }


def test_llm_guided_draft_uses_voice_history_goal_and_audits_generation(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    attempt = create_publish_attempt(
        connection,
        draft_id=draft.id,
        post_type="carousel",
        image_url=None,
        caption="Save this walk for the hour when Seoul starts glowing.",
        status="published",
        published_media_id="media-1",
        image_urls=["https://example.test/1.jpg"],
    )
    upsert_published_post_snapshot(
        connection,
        draft_id=draft.id,
        publish_attempt_id=attempt.id,
        published_media_id="media-1",
        post_type="carousel",
        final_caption="Save this walk for the hour when Seoul starts glowing.",
        media_urls=["https://example.test/1.jpg"],
        media_dimensions=[{"width": 1080, "height": 1350}],
        scheduled_for=None,
        actual_published_at="2026-05-01T09:00:00Z",
    )
    upsert_active_user_goal(
        connection,
        title="Travel north star",
        goal_statement="Grow with saveable city-guide carousels.",
        target_audience="Travelers planning city walks.",
        content_pillars=["city guides"],
        success_metrics=["saves"],
    )
    client = FakeCaptionClient()

    package = build_guided_draft_package(
        connection,
        draft.id,
        location_text="Seoul, South Korea",
        story_angle="night market alleys",
        engine="llm",
        model="sonnet",
        max_chars=120,
        llm_client=client,
    )

    generations = list_caption_generations(connection, post_id=draft.id)
    assert package.caption_options == [
        "First light over the alley, saved for the walk back.",
        "A quiet corner of Seoul that earns a second look.",
        "Night market details worth slowing down for.",
    ]
    assert package.growth_rationale == "Uses prior captions and the active goal to keep the hook specific."
    assert "Save this walk" in client.requests[0].voice_examples[0]
    assert "Grow with saveable" in client.requests[0].goal_brief
    assert len(generations) == 1
    assert generations[0].status == "success"
    assert generations[0].cached_input_tokens == 90
    assert generations[0].prompt_hash


def test_llm_caption_validation_filters_url_mentions_and_hashtags(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)

    class InvalidThenValidClient:
        def generate(self, request):
            return {
                "options": [
                    "Read more at https://example.test",
                    "Meet me with @unknown in Seoul",
                    "A clean caption without risky metadata.",
                ],
                "rationale": "Filtered unsafe caption bodies.",
                "input_tokens": 30,
                "output_tokens": 20,
                "cached_input_tokens": 0,
                "model": request.model,
            }

    package = build_guided_draft_package(
        connection,
        draft.id,
        story_angle="market details",
        engine="llm",
        llm_client=InvalidThenValidClient(),
    )

    generations = list_caption_generations(connection, post_id=draft.id)
    assert package.caption_options == ["A clean caption without risky metadata."]
    assert generations[0].status == "success"
    assert generations[0].option_1 == "A clean caption without risky metadata."


def test_llm_missing_api_key_falls_back_and_records_api_error(tmp_path: Path, monkeypatch):
    connection, draft = _build_fixture_draft(tmp_path)
    monkeypatch.delenv("POST_RELAY_ANTHROPIC_API_KEY", raising=False)

    package = build_guided_draft_package(
        connection,
        draft.id,
        story_angle="food walk",
        engine="llm",
    )

    generations = list_caption_generations(connection, post_id=draft.id)
    assert package.caption_options[0].startswith("Hidden in plain sight")
    assert generations[0].status == "api_error"
    assert "API key missing" in generations[0].error_message


def test_llm_daily_cost_cap_refuses_generation_with_exit_code_three(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "post_relay.sqlite"
    connection, draft = _build_fixture_draft(tmp_path)
    connection.close()
    monkeypatch.setenv("POST_RELAY_ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("POST_RELAY_LLM_DAILY_USD_CAP", "0")

    result = runner.invoke(
        app,
        [
            "drafts",
            "guided-package-plan",
            "--post-id",
            str(draft.id),
            "--engine",
            "llm",
            "--db",
            str(db_path),
        ],
    )

    assert result.exit_code == 3
    assert "Daily LLM cost cap reached" in result.output


def test_cli_caption_history_and_llm_cost_summary(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    from post_relay.caption_generation import record_caption_generation

    record_caption_generation(
        connection,
        post_id=draft.id,
        model="claude-sonnet-4-6",
        prompt_hash="abc123",
        input_tokens=10,
        output_tokens=5,
        cached_input_tokens=2,
        latency_ms=15,
        cost_usd=0.001,
        status="success",
        error_message=None,
        rationale="Good fit.",
        options=["One", "Two", "Three"],
    )
    connection.commit()

    db_path = tmp_path / "post_relay.sqlite"
    history_result = runner.invoke(
        app,
        ["drafts", "caption-history", "--post-id", str(draft.id), "--db", str(db_path)],
    )
    cost_result = runner.invoke(app, ["analytics", "llm-cost-summary", "--db", str(db_path)])

    assert history_result.exit_code == 0
    assert "Caption generation history for post" in history_result.output
    assert "abc123" in history_result.output
    assert cost_result.exit_code == 0
    assert "LLM cost summary" in cost_result.output
    assert "$0.0010" in cost_result.output

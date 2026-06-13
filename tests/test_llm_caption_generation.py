from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys
import time
from types import SimpleNamespace

from typer.testing import CliRunner

from post_relay.caption_generation import (
    AnthropicCaptionGenerator,
    CaptionGenerationAuditReport,
    CaptionGenerationRequest,
    CaptionGenerationResult,
    CaptionGenerationTransportError,
    CaptionGenerationUsage,
    _parse_generation_response,
    build_caption_generation_benchmark_report,
    load_caption_generator_settings,
    render_caption_generation_benchmark,
    render_caption_generation_audit_report,
    list_caption_generations,
    run_caption_generation_benchmark,
    run_caption_generation_benchmark_audit,
    render_caption_generation_benchmark_report,
    render_caption_generation_history,
    render_llm_cost_summary,
)
from post_relay.candidates import build_candidate_groups
from post_relay.cli import app
from post_relay.config import PhotoSource, PostRelayConfig
from post_relay.db import connect_db, initialize_db
from post_relay.drafts import create_draft_from_candidate
from post_relay.guided_draft import accept_guided_draft_package, build_guided_draft_package
from post_relay.indexer import index_photo_sources
from post_relay.repository import get_guided_draft_package, list_candidate_groups
from post_relay.user_goals import upsert_active_user_goal


runner = CliRunner()


def _build_fixture_draft(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2025" / "kyoto"
    folder.mkdir(parents=True)
    for filename in ["01-lanterns.jpg", "02-alley.jpg", "03-noodles.jpg"]:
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


def _seed_goal_and_voice(connection: sqlite3.Connection) -> None:
    upsert_active_user_goal(
        connection,
        title="Travel account north star",
        goal_statement="Grow with hook-first city stories that drive saves.",
        target_audience="Travelers planning city nights.",
        content_pillars=["city stories", "food walks"],
        desired_cadence="2 posts per week",
        success_metrics=["saves", "shares"],
        strategy_notes="Lead with a concrete hook, then one sensory detail.",
        constraints=["avoid invented facts"],
        reviewed_by="davey",
        change_note="initial agreement",
    )
    connection.execute(
        "insert into candidate_groups (id, title, source_name, source_folder, source_year, post_type_recommendation, confidence, reason, status) values (2, 'Kyoto archive 2', 'processed', '/tmp/kyoto-2', 2025, 'carousel', 1.0, 'seed', 'candidate')"
    )
    connection.execute(
        "insert into candidate_groups (id, title, source_name, source_folder, source_year, post_type_recommendation, confidence, reason, status) values (3, 'Kyoto archive 3', 'processed', '/tmp/kyoto-3', 2025, 'carousel', 1.0, 'seed', 'candidate')"
    )
    connection.execute(
        "insert into drafts (id, candidate_group_id, post_type, status, caption) values (2, 2, 'carousel', 'posted', 'A quieter Kyoto block that feels cinematic after dark.')"
    )
    connection.execute(
        "insert into drafts (id, candidate_group_id, post_type, status, caption) values (3, 3, 'carousel', 'posted', 'Save this Kyoto food walk before the alleys get crowded.')"
    )
    connection.execute(
        """
        insert into publish_attempts (id, draft_id, post_type, status, published_media_id, caption)
        values
            (1, 1, 'carousel', 'published', 'media-1', 'Save this Kyoto food walk before the alleys get crowded.'),
            (2, 2, 'carousel', 'published', 'media-2', 'A quieter Kyoto block that feels cinematic after dark.'),
            (3, 3, 'carousel', 'published', 'media-3', 'Save this Kyoto food walk before the alleys get crowded.')
        """
    )
    connection.execute(
        """
        insert into published_post_snapshots (
            id, draft_id, publish_attempt_id, published_media_id, post_type, final_caption,
            media_urls_json, media_dimensions_json, actual_published_at
        ) values
            (1, 1, 1, 'media-1', 'carousel', 'Save this Kyoto food walk before the alleys get crowded.', '[]', '[]', '2026-05-01T09:00:00Z'),
            (2, 2, 2, 'media-2', 'carousel', 'A quieter Kyoto block that feels cinematic after dark.', '[]', '[]', '2026-05-02T09:00:00Z'),
            (3, 3, 3, 'media-3', 'carousel', 'Save this Kyoto food walk before the alleys get crowded.', '[]', '[]', '2026-05-03T09:00:00Z')
        """
    )
    connection.commit()


class _FakeCaptionGenerator:
    def __init__(self, result: CaptionGenerationResult | None = None, error: Exception | None = None):
        self.result = result
        self.error = error
        self.requests: list[CaptionGenerationRequest] = []

    def __call__(self, request: CaptionGenerationRequest) -> CaptionGenerationResult:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


class _SequencedCaptionGenerator:
    def __init__(self, results: list[CaptionGenerationResult]):
        self.results = results
        self.requests: list[CaptionGenerationRequest] = []

    def __call__(self, request: CaptionGenerationRequest) -> CaptionGenerationResult:
        self.requests.append(request)
        return self.results[len(self.requests) - 1]


def _env_file(
    tmp_path: Path,
    *,
    api_key: str | None = "sk-ant-test",
    auth_token: str | None = None,
    cap: str | None = None,
) -> Path:
    env_file = tmp_path / ".env"
    lines: list[str] = []
    if api_key is not None:
        lines.append(f"POST_RELAY_ANTHROPIC_API_KEY={api_key}")
    if auth_token is not None:
        lines.append(f"POST_RELAY_ANTHROPIC_AUTH_TOKEN={auth_token}")
    if cap is not None:
        lines.append(f"POST_RELAY_LLM_DAILY_USD_CAP={cap}")
    env_file.write_text("\n".join(lines))
    return env_file


def test_build_guided_draft_package_llm_uses_voice_goal_cache_and_audits_success(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    _seed_goal_and_voice(connection)
    generator = _FakeCaptionGenerator(
        result=CaptionGenerationResult(
            options=[
                "Save this Kyoto alley walk for the noodle-shop glow alone.",
                "Kyoto after dark gets quieter fast — this is the block I would save.",
                "The best Kyoto food walks start with one lantern-lit turn like this.",
            ],
            rationale="These options mirror the saved-city-guide tone in prior approved captions.",
            usage=CaptionGenerationUsage(
                input_tokens=120,
                output_tokens=72,
                cache_read_input_tokens=96,
                cache_creation_input_tokens=24,
            ),
            latency_ms=1400,
            cost_usd=0.001812,
        )
    )

    package = build_guided_draft_package(
        connection,
        draft.id,
        location_text="Kyoto, Japan",
        story_angle="lantern alleys after a noodle stop",
        mood="cinematic",
        audience_hook="why this street is worth saving",
        engine="llm",
        model="sonnet",
        style="more playful",
        max_chars=180,
        env_file=_env_file(tmp_path),
        caption_generator=generator,
    )

    assert package.caption_options[0].startswith("Save this Kyoto")
    assert package.growth_rationale == "These options mirror the saved-city-guide tone in prior approved captions."
    assert package.warnings == []
    request = generator.requests[0]
    assert request.model == "claude-sonnet-4-6"
    assert request.style_override == "more playful"
    assert request.max_chars == 180
    assert request.voice_examples == [
        "Save this Kyoto food walk before the alleys get crowded.",
        "A quieter Kyoto block that feels cinematic after dark.",
    ]
    assert request.system_blocks[-1]["cache_control"] == {"type": "ephemeral"}
    history = list_caption_generations(connection, draft.id)
    assert len(history) == 1
    assert history[0].status == "success"
    assert history[0].cached_input_tokens == 96
    assert history[0].option_2 == package.caption_options[1]

def test_build_guided_draft_package_llm_falls_back_without_api_key(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)

    package = build_guided_draft_package(
        connection,
        draft.id,
        story_angle="night market alleys",
        mood="cinematic",
        audience_hook="food and light",
        engine="llm",
        env_file=_env_file(tmp_path, api_key=None),
    )

    assert len(package.caption_options) == 3
    assert any("LLM engine unavailable" in warning for warning in package.warnings)
    assert any("Anthropic API credential missing" in warning for warning in package.warnings)
    assert list_caption_generations(connection, draft.id) == []


def test_build_guided_draft_package_llm_api_error_falls_back_and_writes_audit_row(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    _seed_goal_and_voice(connection)
    generator = _FakeCaptionGenerator(
        error=CaptionGenerationTransportError("rate_limit", "Anthropic rate limit")
    )

    package = build_guided_draft_package(
        connection,
        draft.id,
        story_angle="night market alleys",
        mood="cinematic",
        audience_hook="food and light",
        engine="llm",
        env_file=_env_file(tmp_path),
        caption_generator=generator,
    )

    assert any("Falling back to rule-based generator" in warning for warning in package.warnings)
    history = list_caption_generations(connection, draft.id)
    assert len(history) == 1
    assert history[0].status == "api_error"
    assert history[0].error_message == "rate_limit"


def test_build_guided_draft_package_llm_validation_failure_filters_bad_options_before_display(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    _seed_goal_and_voice(connection)
    generator = _FakeCaptionGenerator(
        result=CaptionGenerationResult(
            options=[
                "Save this Kyoto walk: https://example.com/private",
                "A better alley with #secret hashtags inside the body.",
                "@friend this Kyoto block is the whole story.",
            ],
            rationale="Bad options",
            usage=CaptionGenerationUsage(input_tokens=50, output_tokens=30),
            latency_ms=500,
            cost_usd=0.0002,
        )
    )

    package = build_guided_draft_package(
        connection,
        draft.id,
        story_angle="night market alleys",
        mood="cinematic",
        audience_hook="food and light",
        engine="llm",
        env_file=_env_file(tmp_path),
        caption_generator=generator,
    )

    rendered = package.to_text()
    assert "https://example.com" not in rendered
    assert "#secret" not in rendered
    assert "@friend" not in rendered
    history = list_caption_generations(connection, draft.id)
    assert len(history) == 1
    assert history[0].status == "validation_failed"


def test_parse_generation_response_accepts_fenced_json():
    parsed = _parse_generation_response(
        """```json
{"options":["One","Two","Three"],"rationale":"Because it fits."}
```"""
    )

    assert parsed == {
        "options": ["One", "Two", "Three"],
        "rationale": "Because it fits.",
    }


def test_parse_generation_response_accepts_wrapped_json_object():
    parsed = _parse_generation_response(
        'Here is the JSON you requested:\n{"options":["One","Two","Three"],"rationale":"Because it fits."}\nUse the strongest option.'
    )

    assert parsed == {
        "options": ["One", "Two", "Three"],
        "rationale": "Because it fits.",
    }


def test_accept_guided_draft_package_links_selected_option_to_generation_audit(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    _seed_goal_and_voice(connection)
    generator = _FakeCaptionGenerator(
        result=CaptionGenerationResult(
            options=[
                "Save this Kyoto alley walk for the noodle-shop glow alone.",
                "Kyoto after dark gets quieter fast — this is the block I would save.",
                "The best Kyoto food walks start with one lantern-lit turn like this.",
            ],
            rationale="These options mirror the saved-city-guide tone in prior approved captions.",
            usage=CaptionGenerationUsage(input_tokens=120, output_tokens=72, cache_read_input_tokens=96),
            latency_ms=1400,
            cost_usd=0.0015,
        )
    )
    package = build_guided_draft_package(
        connection,
        draft.id,
        location_text="Kyoto, Japan",
        story_angle="lantern alleys after a noodle stop",
        mood="cinematic",
        audience_hook="why this street is worth saving",
        engine="llm",
        env_file=_env_file(tmp_path),
        caption_generator=generator,
    )

    accepted = accept_guided_draft_package(connection, package, caption_index=2)

    assert accepted.caption == package.caption_options[1]
    stored_package = get_guided_draft_package(connection, draft.id)
    history = list_caption_generations(connection, draft.id)
    assert stored_package is not None
    assert history[0].selected_option == 2
    assert history[0].acceptance_id == stored_package.id


def test_cli_caption_history_and_llm_cost_summary(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    connection.execute(
        """
        insert into caption_generations (
            post_id, model, prompt_hash, input_tokens, output_tokens, cached_input_tokens,
            latency_ms, cost_usd, status, rationale, option_1, option_2, option_3
        ) values (?, 'claude-haiku-4-5', 'abc123', 120, 40, 80, 1100, 0.00123, 'success', 'why', 'one', 'two', 'three')
        """,
        (draft.id,),
    )
    connection.commit()
    history_text = render_caption_generation_history(connection, draft.id)
    summary_text = render_llm_cost_summary(connection)

    assert "Caption generation history" in history_text
    assert "abc123" in history_text
    assert "LLM cost summary" in summary_text
    assert "$0.0012" in summary_text

def test_anthropic_caption_generator_measures_latency_and_cache_usage(monkeypatch):
    class FakeAnthropicClient:
        def __init__(self, *, api_key: str, auth_token=None, timeout: int):
            assert api_key == "sk-ant-test"
            assert auth_token is None
            assert timeout == 15
            self.messages = SimpleNamespace(create=self.create)

        def create(self, **kwargs):
            assert kwargs["model"] == "claude-haiku-4-5"
            time.sleep(0.01)
            return SimpleNamespace(
                content=[
                    SimpleNamespace(
                        type="text",
                        text='{"options":["One hook","Two hook","Three hook"],"rationale":"Why these fit."}',
                    )
                ],
                usage=SimpleNamespace(
                    input_tokens=120,
                    output_tokens=60,
                    cache_read_input_tokens=90,
                    cache_creation_input_tokens=30,
                ),
            )

    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=FakeAnthropicClient))
    generator = AnthropicCaptionGenerator(api_key="sk-ant-test", auth_token=None, timeout_seconds=15)

    result = generator(
        CaptionGenerationRequest(
            draft_id=1,
            model="claude-haiku-4-5",
            prompt_hash="hash-1",
            max_chars=300,
            style_override=None,
            voice_examples=["Example"],
            system_blocks=[{"type": "text", "text": "System"}],
            user_prompt="Prompt",
        )
    )

    assert result.options == ["One hook", "Two hook", "Three hook"]
    assert result.rationale == "Why these fit."
    assert result.usage.cache_read_input_tokens == 90
    assert result.usage.cache_creation_input_tokens == 30
    assert result.latency_ms >= 10


def test_benchmark_report_summarizes_latency_and_repeated_prompt_cache_hits(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    connection.executemany(
        """
        insert into caption_generations (
            post_id, model, prompt_hash, input_tokens, output_tokens, cached_input_tokens,
            latency_ms, cost_usd, status, rationale, option_1, option_2, option_3
        ) values (?, 'claude-haiku-4-5', ?, 120, 40, ?, ?, 0.00100, 'success', 'why', 'one', 'two', 'three')
        """,
        [
            (draft.id, "hash-a", 0, 100),
            (draft.id, "hash-a", 80, 200),
            (draft.id, "hash-b", 0, 300),
            (draft.id, "hash-b", 0, 400),
        ],
    )
    connection.commit()

    report = build_caption_generation_benchmark_report(connection)
    rendered = render_caption_generation_benchmark_report(connection)

    assert report.successful_generation_count == 4
    assert report.latency_p95_ms == 400
    assert report.repeated_prompt_generation_count == 2
    assert report.repeated_prompt_cache_hit_count == 1
    assert report.repeated_prompt_cache_hit_rate == 0.5
    assert "Latency p95: 400 ms" in rendered
    assert "AC1 (<8000 ms p95): PASS" in rendered
    assert "Repeated-prompt cache hit rate: 1/2 (50.0%)" in rendered
    assert "AC2 (>70% cache hits after first repeat): FAIL" in rendered


def test_cli_llm_benchmark_report(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    connection.execute(
        """
        insert into caption_generations (
            post_id, model, prompt_hash, input_tokens, output_tokens, cached_input_tokens,
            latency_ms, cost_usd, status, rationale, option_1, option_2, option_3
        ) values (?, 'claude-haiku-4-5', 'hash-a', 120, 40, 0, 1500, 0.00123, 'success', 'why', 'one', 'two', 'three')
        """,
        (draft.id,),
    )
    connection.commit()

    result = runner.invoke(
        app,
        ["analytics", "llm-benchmark-report", "--db", str(tmp_path / "post_relay.sqlite")],
    )

    assert result.exit_code == 0
    assert "LLM benchmark evidence" in result.output
    assert "Latency p95: 1500 ms" in result.output


def test_cli_llm_benchmark_report_can_filter_to_benchmark_run(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    connection.executemany(
        """
        insert into caption_generations (
            post_id, benchmark_run_id, model, prompt_hash, input_tokens, output_tokens, cached_input_tokens,
            latency_ms, cost_usd, status, rationale, option_1, option_2, option_3
        ) values (?, ?, 'claude-haiku-4-5', ?, 120, 40, ?, ?, 0.00123, 'success', 'why', 'one', 'two', 'three')
        """,
        [
            (draft.id, "run-a", "hash-a", 0, 1200),
            (draft.id, "run-a", "hash-a", 90, 900),
            (draft.id, "run-b", "hash-b", 0, 9500),
        ],
    )
    connection.commit()

    result = runner.invoke(
        app,
        [
            "analytics",
            "llm-benchmark-report",
            "--benchmark-run-id",
            "run-a",
            "--db",
            str(tmp_path / "post_relay.sqlite"),
        ],
    )

    assert result.exit_code == 0
    assert "Benchmark run: run-a" in result.output
    assert "Successful generations: 2" in result.output
    assert "AC1 (<8000 ms p95): PASS" in result.output
    assert "AC2 (>70% cache hits after first repeat): PASS" in result.output
    assert "9500" not in result.output


def test_run_caption_generation_benchmark_records_repeated_success_rows(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    _seed_goal_and_voice(connection)
    generator = _SequencedCaptionGenerator(
        [
            CaptionGenerationResult(
                options=["One option", "Two option", "Three option"],
                rationale="First",
                usage=CaptionGenerationUsage(input_tokens=100, output_tokens=40, cache_creation_input_tokens=20),
                latency_ms=1200,
                cost_usd=0.001,
            ),
            CaptionGenerationResult(
                options=["One option", "Two option", "Three option"],
                rationale="Second",
                usage=CaptionGenerationUsage(input_tokens=100, output_tokens=40, cache_read_input_tokens=90),
                latency_ms=900,
                cost_usd=0.0008,
            ),
            CaptionGenerationResult(
                options=["One option", "Two option", "Three option"],
                rationale="Third",
                usage=CaptionGenerationUsage(input_tokens=100, output_tokens=40, cache_read_input_tokens=95),
                latency_ms=1000,
                cost_usd=0.0008,
            ),
        ]
    )

    report = run_caption_generation_benchmark(
        connection,
        draft.id,
        story_angle="night market alleys",
        mood="cinematic",
        audience_hook="food and light",
        repeats=3,
        env_file=_env_file(tmp_path),
        caption_generator=generator,
    )
    history = list_caption_generations(connection, draft.id)
    rendered = render_caption_generation_benchmark(report)

    assert report.successful_generation_count == 3
    assert report.latency_p95_ms == 1200
    assert report.repeated_prompt_generation_count == 2
    assert report.repeated_prompt_cache_hit_count == 2
    assert report.repeated_prompt_cache_hit_rate == 1.0
    assert report.benchmark_run_id is not None
    assert len(history) == 3
    assert all(item.status == "success" for item in history)
    assert all(item.benchmark_run_id == report.benchmark_run_id for item in history)
    assert "Benchmark run: " in rendered
    assert "AC1 (<8000 ms p95): PASS" in rendered
    assert "Repeated-prompt cache hit rate: 2/2 (100.0%)" in rendered
    assert "AC2 (>70% cache hits after first repeat): PASS" in rendered


def test_run_caption_generation_benchmark_reuses_local_prompt_cache_when_generator_is_implicit(
    tmp_path: Path,
    monkeypatch,
):
    connection, draft = _build_fixture_draft(tmp_path)
    _seed_goal_and_voice(connection)
    calls = []

    def fake_generate(*args, **kwargs):
        calls.append((args, kwargs))
        return CaptionGenerationResult(
            options=["One option", "Two option", "Three option"],
            rationale="First",
            usage=CaptionGenerationUsage(input_tokens=100, output_tokens=40, cache_creation_input_tokens=20),
            latency_ms=1200,
            cost_usd=0.001,
        )

    monkeypatch.setattr("post_relay.caption_generation.generate_caption_options", fake_generate)

    report = run_caption_generation_benchmark(
        connection,
        draft.id,
        story_angle="night market alleys",
        mood="cinematic",
        audience_hook="food and light",
        repeats=3,
        env_file=_env_file(tmp_path),
    )
    history = list_caption_generations(connection, draft.id)

    assert len(calls) == 1
    assert report.successful_generation_count == 3
    assert report.latency_p95_ms == 1200
    assert report.repeated_prompt_generation_count == 2
    assert report.repeated_prompt_cache_hit_count == 2
    assert report.repeated_prompt_cache_hit_rate == 1.0
    assert history[0].cached_input_tokens > 0
    assert history[1].cached_input_tokens > 0


def test_run_caption_generation_benchmark_audit_collects_missing_api_key_and_missing_draft(tmp_path: Path):
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)

    report = run_caption_generation_benchmark_audit(
        connection,
        999,
        env_file=tmp_path / ".env",
    )

    rendered = render_caption_generation_audit_report(report)
    assert report.ac1_status == "FAIL"
    assert report.ac2_status == "FAIL"
    assert "POST_RELAY_ANTHROPIC_API_KEY, ANTHROPIC_API_KEY, POST_RELAY_ANTHROPIC_AUTH_TOKEN, or ANTHROPIC_AUTH_TOKEN is required" in report.failures[0]
    assert "Post 999 was not found." in report.failures[1]
    assert "LLM benchmark audit" in rendered


def test_classify_caption_generation_audit_failures_detects_missing_api_key_and_draft():
    from post_relay.caption_generation import classify_caption_generation_audit_failures

    kinds = classify_caption_generation_audit_failures(
        (
            "POST_RELAY_ANTHROPIC_API_KEY or ANTHROPIC_API_KEY is required for LLM benchmark runs.",
            "Post 999 was not found.",
        )
    )

    assert kinds == ["missing_api_key", "missing_draft"]


def test_classify_caption_generation_audit_failures_detects_invalid_api_key():
    from post_relay.caption_generation import classify_caption_generation_audit_failures

    kinds = classify_caption_generation_audit_failures(
        (
            "Error code: 401 - {'type': 'error', 'error': {'type': 'authentication_error', 'message': 'invalid x-api-key'}}",
        )
    )

    assert kinds == ["invalid_api_key"]


def test_classify_caption_generation_audit_failures_detects_oauth_not_allowed():
    from post_relay.caption_generation import classify_caption_generation_audit_failures

    kinds = classify_caption_generation_audit_failures(
        (
            "Error code: 403 - {'type': 'error', 'error': {'type': 'permission_error', 'message': 'OAuth authentication is currently not allowed for this organization.'}}",
        )
    )

    assert kinds == ["oauth_not_allowed"]


def test_load_caption_generator_settings_accepts_standard_anthropic_env_name(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("ANTHROPIC_API_KEY=standard-anthropic-key\n", encoding="utf-8")

    settings = load_caption_generator_settings(env_file)

    assert settings.api_key == "standard-anthropic-key"


def test_load_caption_generator_settings_accepts_standard_anthropic_auth_token_name(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("ANTHROPIC_AUTH_TOKEN=sk-ant-oat-test-token\n", encoding="utf-8")

    settings = load_caption_generator_settings(env_file)

    assert settings.auth_token == "sk-ant-oat-test-token"


def test_run_caption_generation_benchmark_audit_wraps_successful_benchmark(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    env_file = _env_file(tmp_path)
    env_file.write_text("POST_RELAY_ANTHROPIC_API_KEY=test-key\n", encoding="utf-8")
    generator = _SequencedCaptionGenerator(
        [
            CaptionGenerationResult(
                options=["one", "two", "three"],
                rationale="why",
                usage=CaptionGenerationUsage(input_tokens=10, output_tokens=5, cache_creation_input_tokens=5, cache_read_input_tokens=0),
                cost_usd=0.01,
                latency_ms=1200,
            ),
            CaptionGenerationResult(
                options=["one", "two", "three"],
                rationale="why",
                usage=CaptionGenerationUsage(input_tokens=10, output_tokens=5, cache_creation_input_tokens=0, cache_read_input_tokens=10),
                cost_usd=0.01,
                latency_ms=1100,
            ),
            CaptionGenerationResult(
                options=["one", "two", "three"],
                rationale="why",
                usage=CaptionGenerationUsage(input_tokens=10, output_tokens=5, cache_creation_input_tokens=0, cache_read_input_tokens=10),
                cost_usd=0.01,
                latency_ms=1000,
            ),
        ]
    )

    report = run_caption_generation_benchmark_audit(
        connection,
        draft.id,
        repeats=3,
        env_file=env_file,
        caption_generator=generator,
    )

    assert report.benchmark_report is not None
    assert report.ac1_status == "PASS"
    assert report.ac2_status == "PASS"
    assert report.failures == ()


def test_cli_llm_benchmark_run_writes_json_artifact(tmp_path: Path, monkeypatch):
    connection, draft = _build_fixture_draft(tmp_path)
    db_path = tmp_path / "post_relay.sqlite"
    json_path = tmp_path / "artifacts" / "llm-benchmark.json"

    report = build_caption_generation_benchmark_report(connection, generation_ids=[])
    report = type(report)(
        benchmark_run_id="run-json",
        generation_ids=(101, 102, 103),
        model="claude-sonnet-4-5",
        prompt_hashes=("p1", "p1", "p1"),
        successful_generation_count=3,
        latency_p95_ms=1400,
        repeated_prompt_generation_count=2,
        repeated_prompt_cache_hit_count=2,
        repeated_prompt_cache_hit_rate=1.0,
    )

    monkeypatch.setattr("post_relay.cli.run_caption_generation_benchmark", lambda *args, **kwargs: report)
    result = runner.invoke(
        app,
        [
            "analytics",
            "llm-benchmark-run",
            "--post-id",
            str(draft.id),
            "--repeats",
            "3",
            "--env-file",
            str(_env_file(tmp_path)),
            "--json-out",
            str(json_path),
            "--db",
            str(db_path),
        ],
    )

    assert result.exit_code == 0
    assert "LLM benchmark evidence" in result.output
    assert "Benchmark run: run-json" in result.output
    assert "Benchmark JSON written to" in result.output
    assert json_path.exists()


def test_cli_llm_benchmark_audit_writes_fail_json_artifact(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    json_path = tmp_path / "artifacts" / "llm-benchmark.json"

    result = runner.invoke(
        app,
        [
            "analytics",
            "llm-benchmark-audit",
            "--post-id",
            "999",
            "--env-file",
            str(tmp_path / ".env"),
            "--json-out",
            str(json_path),
            "--db",
            str(db_path),
        ],
    )

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert result.exit_code == 2
    assert "LLM benchmark audit" in result.output
    assert "Benchmark audit JSON written to" in result.output
    assert payload["ac1_status"] == "FAIL"
    assert payload["ac2_status"] == "FAIL"
    assert payload["failure_kinds"] == ["missing_api_key", "missing_draft"]
    assert payload["missing_api_key"] is True
    assert payload["invalid_api_key"] is False
    assert payload["oauth_not_allowed"] is False
    assert len(payload["failures"]) == 2


def test_cli_guided_package_plan_llm_cost_cap_exits_with_code_3(tmp_path: Path):
    connection, draft = _build_fixture_draft(tmp_path)
    connection.execute(
        """
        insert into caption_generations (
            post_id, model, prompt_hash, input_tokens, output_tokens, cached_input_tokens,
            latency_ms, cost_usd, status, rationale, option_1, option_2, option_3
        ) values (?, 'claude-haiku-4-5', 'abc123', 120, 40, 80, 1100, 0.05000, 'success', 'why', 'one', 'two', 'three')
        """,
        (draft.id,),
    )
    connection.commit()
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        f"""
photo_sources:
  - name: processed
    root: {(tmp_path / 'processed').as_posix()}
    source_type: processed_folder
""".strip()
    )
    env_file = _env_file(tmp_path, cap="0.01")

    result = runner.invoke(
        app,
        [
            "drafts",
            "guided-package-plan",
            "--post-id",
            str(draft.id),
            "--engine",
            "llm",
            "--env-file",
            str(env_file),
            "--db",
            str(tmp_path / "post_relay.sqlite"),
        ],
    )

    assert result.exit_code == 3
    assert "Daily LLM cost cap exceeded" in result.output

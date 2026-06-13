from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from post_relay.autonomous import (
    enable_autonomous_mode,
    list_autonomous_decisions,
    override_autonomous_decision,
    render_autonomous_digest,
    run_autonomous_tick,
)
from post_relay.caption_generation import (
    CaptionGenerationRequest,
    CaptionGenerationResult,
    CaptionGenerationUsage,
)
from post_relay.cli import app
from post_relay.config import PhotoSource, PostRelayConfig, R2StagingConfig
from post_relay.db import connect_db, initialize_db
from post_relay.indexer import index_photo_sources
from post_relay.candidates import build_candidate_groups
from post_relay.repository import get_draft, list_candidate_groups, list_drafts, list_publish_attempts
from post_relay.user_goals import upsert_active_user_goal


runner = CliRunner()


class _FakeCaptionGenerator:
    def __init__(self, result: CaptionGenerationResult):
        self.result = result
        self.requests: list[CaptionGenerationRequest] = []

    def __call__(self, request: CaptionGenerationRequest) -> CaptionGenerationResult:
        self.requests.append(request)
        return self.result


def _build_connection(tmp_path: Path, *, candidate_count: int = 1):
    root = tmp_path / "processed"
    for index in range(1, candidate_count + 1):
        folder = root / "2026" / f"set-{index:02d}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "01.jpg").write_bytes(b"fake image")
        (folder / "02.jpg").write_bytes(b"fake image")
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    config = PostRelayConfig(
        photo_sources=[PhotoSource(name="processed", root=root, source_type="processed_folder")]
    )
    index_photo_sources(connection, config)
    build_candidate_groups(connection)
    return connection, db_path, config


def _seed_goal(connection) -> None:
    upsert_active_user_goal(
        connection,
        title="Travel north star",
        goal_statement="Grow with saveable city travel posts.",
        target_audience="Travelers planning city nights.",
        content_pillars=["city stories"],
        desired_cadence="3 posts per week",
        success_metrics=["saves"],
        strategy_notes="Lead with a useful hook.",
        constraints=["avoid invented facts"],
        reviewed_by="davey",
        change_note="initial",
    )


def _env_file(tmp_path: Path) -> Path:
    env_file = tmp_path / ".env"
    env_file.write_text("POST_RELAY_ANTHROPIC_API_KEY=sk-ant-test\n", encoding="utf-8")
    return env_file


def _fake_generator() -> _FakeCaptionGenerator:
    return _FakeCaptionGenerator(
        CaptionGenerationResult(
            options=[
                "Save this Kyoto alley walk before the crowds stack up.",
                "Kyoto after dark feels quieter on the blocks worth saving.",
                "This lantern turn is why I would save this Kyoto walk.",
            ],
            rationale="Hook-first saveable city framing.",
            usage=CaptionGenerationUsage(input_tokens=100, output_tokens=60, cache_read_input_tokens=40),
            latency_ms=800,
            cost_usd=0.004,
        )
    )


def test_autonomous_tick_respects_weekly_cap_and_logs_decisions(tmp_path: Path):
    connection, _db_path, config = _build_connection(tmp_path, candidate_count=4)
    _seed_goal(connection)
    env_file = _env_file(tmp_path)
    generator = _fake_generator()
    enable_autonomous_mode(
        connection,
        trust_mode="draft_only",
        weekly_cap=3,
        weekly_llm_cost_usd_cap=10.0,
        escalation_triggers=[],
        max_concurrent=3,
    )

    results = [
        run_autonomous_tick(connection, app_config=config, env_file=env_file, now=f"2026-05-0{i}T09:00:00-07:00", caption_generator=generator)
        for i in range(1, 5)
    ]

    assert [result.action for result in results[:3]] == ["draft_created", "draft_created", "draft_created"]
    assert results[3].action == "weekly_cap_reached"
    assert len(list_drafts(connection)) == 3
    assert list_publish_attempts(connection, 1) == []
    decisions = list_autonomous_decisions(connection)
    assert sum(1 for item in decisions if item.decision_type == "draft_create") == 3
    assert any(item.decision_type == "weekly_cap_reached" for item in decisions)


def test_autonomous_tick_escalates_when_weekly_llm_cost_cap_is_reached(tmp_path: Path):
    connection, _db_path, config = _build_connection(tmp_path, candidate_count=1)
    _seed_goal(connection)
    env_file = _env_file(tmp_path)
    enable_autonomous_mode(
        connection,
        trust_mode="draft_only",
        weekly_cap=3,
        weekly_llm_cost_usd_cap=0.01,
        escalation_triggers=[],
        max_concurrent=3,
    )
    connection.execute(
        """
        insert into autonomous_decisions (
            post_id, decision_type, rationale, confidence, escalated, cost_usd, decided_at
        ) values (null, 'caption_choose', 'seed spend', 1.0, 0, 0.02, '2026-05-01T09:00:00-07:00')
        """
    )
    connection.commit()

    result = run_autonomous_tick(
        connection,
        app_config=config,
        env_file=env_file,
        now="2026-05-02T09:00:00-07:00",
        caption_generator=_fake_generator(),
    )

    assert result.action == "llm_cost_cap_reached"
    assert result.escalated is True
    assert list_drafts(connection) == []


def test_autonomous_tick_stops_when_kill_switch_exists(tmp_path: Path):
    connection, _db_path, config = _build_connection(tmp_path, candidate_count=1)
    _seed_goal(connection)
    env_file = _env_file(tmp_path)
    kill_switch = tmp_path / "auto.killswitch"
    kill_switch.write_text("stop", encoding="utf-8")
    config = PostRelayConfig(
        photo_sources=config.photo_sources,
        autonomous=config.autonomous.model_copy(update={"kill_switch_file": kill_switch}),
    )
    enable_autonomous_mode(
        connection,
        trust_mode="draft_only",
        weekly_cap=3,
        weekly_llm_cost_usd_cap=10.0,
        escalation_triggers=[],
        max_concurrent=3,
    )

    result = run_autonomous_tick(
        connection,
        app_config=config,
        env_file=env_file,
        now="2026-05-02T09:00:00-07:00",
        caption_generator=_fake_generator(),
    )

    assert result.action == "kill_switch_stop"
    assert list_drafts(connection) == []
    assert any(item.decision_type == "kill_switch_stop" for item in list_autonomous_decisions(connection))


def test_autonomous_tick_escalates_when_goal_missing_if_configured(tmp_path: Path):
    connection, _db_path, config = _build_connection(tmp_path, candidate_count=1)
    env_file = _env_file(tmp_path)
    enable_autonomous_mode(
        connection,
        trust_mode="draft_only",
        weekly_cap=3,
        weekly_llm_cost_usd_cap=10.0,
        escalation_triggers=["missing_goal"],
        max_concurrent=3,
    )

    result = run_autonomous_tick(
        connection,
        app_config=config,
        env_file=env_file,
        now="2026-05-02T09:00:00-07:00",
        caption_generator=_fake_generator(),
    )

    assert result.action == "missing_goal"
    assert result.escalated is True
    assert list_drafts(connection) == []


def test_autonomous_tick_is_idempotent_when_no_undrafted_candidates_remain(tmp_path: Path):
    connection, _db_path, config = _build_connection(tmp_path, candidate_count=1)
    _seed_goal(connection)
    env_file = _env_file(tmp_path)
    enable_autonomous_mode(
        connection,
        trust_mode="draft_only",
        weekly_cap=5,
        weekly_llm_cost_usd_cap=10.0,
        escalation_triggers=[],
        max_concurrent=5,
    )

    first = run_autonomous_tick(
        connection,
        app_config=config,
        env_file=env_file,
        now="2026-05-02T09:00:00-07:00",
        caption_generator=_fake_generator(),
    )
    second = run_autonomous_tick(
        connection,
        app_config=config,
        env_file=env_file,
        now="2026-05-02T10:00:00-07:00",
        caption_generator=_fake_generator(),
    )

    assert first.action == "draft_created"
    assert second.action == "no_candidate_available"
    assert len(list_drafts(connection)) == 1


def test_autonomous_digest_and_override_render_human_readable_history(tmp_path: Path):
    connection, _db_path, config = _build_connection(tmp_path, candidate_count=1)
    _seed_goal(connection)
    env_file = _env_file(tmp_path)
    enable_autonomous_mode(
        connection,
        trust_mode="draft_and_schedule",
        weekly_cap=3,
        weekly_llm_cost_usd_cap=10.0,
        escalation_triggers=[],
        max_concurrent=3,
    )

    result = run_autonomous_tick(
        connection,
        app_config=PostRelayConfig(
            photo_sources=config.photo_sources,
            r2_staging=R2StagingConfig(enabled=False),
            autonomous=config.autonomous,
        ),
        env_file=env_file,
        now="2026-05-02T09:00:00-07:00",
        caption_generator=_fake_generator(),
    )
    decision = override_autonomous_decision(connection, result.decision_ids[-1], reason="caption tone needs work")
    digest = render_autonomous_digest(connection, since="7d", now="2026-05-03T09:00:00-07:00")

    assert decision.human_overrode is True
    assert "Autonomous digest (7d)" in digest
    assert "final_approval_request" in digest
    assert "overridden" in digest


def test_auto_cli_enable_status_disable_and_digest(tmp_path: Path):
    connection, db_path, _config = _build_connection(tmp_path, candidate_count=1)
    connection.close()
    env_file = _env_file(tmp_path)
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        """
photo_sources:
  - name: processed
    root: /tmp/processed
autonomous:
  kill_switch_file: data/auto.killswitch
""".strip(),
        encoding="utf-8",
    )

    enable_result = runner.invoke(
        app,
        [
            "auto",
            "enable",
            "--trust-mode",
            "draft_only",
            "--weekly-cap",
            "3",
            "--db",
            str(db_path),
            "--env-file",
            str(env_file),
            "--config",
            str(config_path),
        ],
    )
    status_result = runner.invoke(
        app,
        ["auto", "status", "--db", str(db_path), "--config", str(config_path)],
    )
    digest_result = runner.invoke(
        app,
        ["auto", "digest", "--db", str(db_path)],
    )
    disable_result = runner.invoke(
        app,
        ["auto", "disable", "--db", str(db_path)],
    )

    assert enable_result.exit_code == 0
    assert "Autonomous mode active." in enable_result.output
    assert status_result.exit_code == 0
    assert "Autonomous mode status" in status_result.output
    assert digest_result.exit_code == 0
    assert "Autonomous digest (7d)" in digest_result.output
    assert disable_result.exit_code == 0
    assert "Autonomous mode disabled." in disable_result.output


def test_cli_auto_enable_requires_any_supported_anthropic_key_name(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        """
photo_sources: []
review_artifacts:
  root: review_artifacts
publish_exports:
  root: publish_exports
""".strip(),
        encoding="utf-8",
    )
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")

    result = runner.invoke(
        app,
        [
            "auto",
            "enable",
            "--trust-mode",
            "draft_only",
            "--weekly-cap",
            "3",
            "--db",
            str(db_path),
            "--env-file",
            str(env_file),
            "--config",
            str(config_path),
        ],
    )

    assert result.exit_code != 0
    assert "POST_RELAY_ANTHROPIC_API_KEY" in result.output
    assert "ANTHROPIC_API_KEY" in result.output
    assert "required before enabling autonomous mode" in result.output

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path
from typing import Optional, Sequence

from post_relay.approvals import approve_draft_content, submit_draft_for_review
from post_relay.caption_generation import (
    CaptionGenerationCostCapError,
    CaptionGenerationRecord,
    list_caption_generations,
    load_caption_generator_settings,
)
from post_relay.config import PostRelayConfig
from post_relay.drafts import create_draft_from_candidate
from post_relay.guided_draft import build_guided_draft_package, accept_guided_draft_package
from post_relay.post_opportunities import create_post_opportunity
from post_relay.r2_staging import R2StagingConfigError, plan_r2_staging_for_draft
from post_relay.recommendations import build_candidate_rankings, build_schedule_recommendations
from post_relay.repository import get_draft
from post_relay.scheduling import schedule_draft
from post_relay.user_goals import get_active_user_goal
from post_relay.vision import build_candidate_vision_stats


VALID_TRUST_MODES = {"manual", "draft_only", "draft_and_schedule", "full"}
VALID_ESCALATION_TRIGGERS = {
    "low_confidence",
    "low_quality",
    "near_dup_in_set",
    "missing_goal",
    "cost_cap_warning",
    "meta_api_error",
}
_ACTIVE_DRAFT_STATUSES = {
    "drafting",
    "awaiting_review",
    "approved_for_queue",
    "scheduled",
    "ready_to_publish",
    "awaiting_publish_approval",
    "posting",
}
_AUTONOMOUS_APPROVER = "post-relay-auto"


class AutonomousModeError(ValueError):
    pass


@dataclass(frozen=True)
class AutonomousConfigRecord:
    trust_mode: str
    weekly_cap: int
    weekly_llm_cost_usd_cap: Optional[float]
    escalation_triggers: list[str]
    max_concurrent: int
    enabled_at: Optional[str]
    disabled_at: Optional[str]

    @property
    def enabled(self) -> bool:
        return self.trust_mode != "manual"


@dataclass(frozen=True)
class AutonomousDecisionRecord:
    id: int
    post_id: Optional[int]
    decision_type: str
    rationale: str
    confidence: float
    escalated: bool
    human_overrode: Optional[bool]
    override_reason: Optional[str]
    llm_model: Optional[str]
    input_tokens: Optional[int]
    output_tokens: Optional[int]
    cost_usd: Optional[float]
    decided_at: str


@dataclass(frozen=True)
class AutonomousTickResult:
    action: str
    trust_mode: str
    draft_id: Optional[int]
    scheduled_for: Optional[str]
    escalated: bool
    confidence: float
    rationale: str
    decision_ids: list[int]

    def to_text(self) -> str:
        lines = [
            "Autonomous tick",
            f"Action: {self.action}",
            f"Trust mode: {self.trust_mode}",
            f"Confidence: {self.confidence:.2f}",
            f"Escalated: {'yes' if self.escalated else 'no'}",
        ]
        if self.draft_id is not None:
            lines.append(f"Post ID: {self.draft_id}")
        if self.scheduled_for is not None:
            lines.append(f"Scheduled for: {self.scheduled_for}")
        lines.append(f"Rationale: {self.rationale}")
        if self.decision_ids:
            lines.append("Decision log IDs: " + ", ".join(str(item) for item in self.decision_ids))
        return "\n".join(lines)


def enable_autonomous_mode(
    connection,
    *,
    trust_mode: str,
    weekly_cap: int,
    weekly_llm_cost_usd_cap: Optional[float],
    escalation_triggers: Sequence[str],
    max_concurrent: Optional[int] = None,
    enabled_at: Optional[str] = None,
) -> AutonomousConfigRecord:
    normalized_mode = _normalize_trust_mode(trust_mode)
    normalized_triggers = _normalize_escalation_triggers(escalation_triggers)
    resolved_max_concurrent = max_concurrent if max_concurrent is not None else max(weekly_cap, 1)
    if weekly_cap < 0:
        raise AutonomousModeError("Weekly cap must be zero or greater.")
    if resolved_max_concurrent < 1:
        raise AutonomousModeError("Max concurrent drafts must be at least 1.")
    timestamp = enabled_at or _now_iso()
    connection.execute(
        """
        insert into autonomous_config (
            id, trust_mode, weekly_cap, weekly_llm_cost_usd_cap,
            escalation_triggers_json, max_concurrent, enabled_at, disabled_at
        ) values (1, ?, ?, ?, ?, ?, ?, null)
        on conflict(id) do update set
            trust_mode = excluded.trust_mode,
            weekly_cap = excluded.weekly_cap,
            weekly_llm_cost_usd_cap = excluded.weekly_llm_cost_usd_cap,
            escalation_triggers_json = excluded.escalation_triggers_json,
            max_concurrent = excluded.max_concurrent,
            enabled_at = excluded.enabled_at,
            disabled_at = null
        """,
        (
            normalized_mode,
            weekly_cap,
            weekly_llm_cost_usd_cap,
            json.dumps(normalized_triggers),
            resolved_max_concurrent,
            timestamp,
        ),
    )
    connection.commit()
    return get_autonomous_config(connection)


def disable_autonomous_mode(connection, *, disabled_at: Optional[str] = None) -> AutonomousConfigRecord:
    timestamp = disabled_at or _now_iso()
    connection.execute(
        """
        insert into autonomous_config (
            id, trust_mode, weekly_cap, weekly_llm_cost_usd_cap,
            escalation_triggers_json, max_concurrent, enabled_at, disabled_at
        ) values (1, 'manual', 0, null, '[]', 1, null, ?)
        on conflict(id) do update set
            trust_mode = 'manual',
            disabled_at = excluded.disabled_at
        """,
        (timestamp,),
    )
    connection.commit()
    return get_autonomous_config(connection)


def get_autonomous_config(connection) -> AutonomousConfigRecord:
    row = connection.execute(
        """
        select trust_mode,
               weekly_cap,
               weekly_llm_cost_usd_cap,
               escalation_triggers_json,
               max_concurrent,
               enabled_at,
               disabled_at
        from autonomous_config
        where id = 1
        """
    ).fetchone()
    if row is None:
        return AutonomousConfigRecord(
            trust_mode="manual",
            weekly_cap=0,
            weekly_llm_cost_usd_cap=None,
            escalation_triggers=[],
            max_concurrent=1,
            enabled_at=None,
            disabled_at=None,
        )
    return AutonomousConfigRecord(
        trust_mode=str(row[0]),
        weekly_cap=int(row[1]),
        weekly_llm_cost_usd_cap=float(row[2]) if row[2] is not None else None,
        escalation_triggers=json.loads(row[3] or "[]"),
        max_concurrent=int(row[4] or 1),
        enabled_at=row[5],
        disabled_at=row[6],
    )


def list_autonomous_decisions(
    connection,
    *,
    since: Optional[str] = None,
) -> list[AutonomousDecisionRecord]:
    params: list[object] = []
    where = ""
    if since is not None:
        where = "where decided_at >= ?"
        params.append(since)
    rows = connection.execute(
        f"""
        select id,
               post_id,
               decision_type,
               rationale,
               confidence,
               escalated,
               human_overrode,
               override_reason,
               llm_model,
               input_tokens,
               output_tokens,
               cost_usd,
               decided_at
        from autonomous_decisions
        {where}
        order by decided_at desc, id desc
        """,
        tuple(params),
    ).fetchall()
    return [_decision_from_row(row) for row in rows]


def override_autonomous_decision(connection, decision_id: int, *, reason: str) -> AutonomousDecisionRecord:
    if not reason.strip():
        raise AutonomousModeError("Override reason must not be empty.")
    connection.execute(
        """
        update autonomous_decisions
        set human_overrode = 1,
            override_reason = ?,
            decided_at = decided_at
        where id = ?
        """,
        (reason.strip(), decision_id),
    )
    row = connection.execute(
        """
        select id,
               post_id,
               decision_type,
               rationale,
               confidence,
               escalated,
               human_overrode,
               override_reason,
               llm_model,
               input_tokens,
               output_tokens,
               cost_usd,
               decided_at
        from autonomous_decisions
        where id = ?
        """,
        (decision_id,),
    ).fetchone()
    if row is None:
        raise AutonomousModeError(f"Autonomous decision #{decision_id} was not found.")
    connection.commit()
    return _decision_from_row(row)


def render_autonomous_status(
    connection,
    *,
    config: AutonomousConfigRecord,
    app_config: PostRelayConfig,
    now: Optional[str] = None,
) -> str:
    reference = _parse_reference_time(now)
    week_start = (reference - timedelta(days=7)).isoformat(timespec="seconds")
    recent = list_autonomous_decisions(connection, since=week_start)
    drafted_this_week = sum(1 for item in recent if item.decision_type == "draft_create")
    llm_cost = sum(float(item.cost_usd or 0.0) for item in recent)
    in_flight = _count_in_flight_autonomous_drafts(connection)
    kill_switch = app_config.autonomous.kill_switch_file
    lines = [
        "Autonomous mode status",
        f"Trust mode: {config.trust_mode}",
        f"Enabled: {'yes' if config.enabled else 'no'}",
        f"Weekly cap: {config.weekly_cap}",
        f"Weekly LLM cost cap: {config.weekly_llm_cost_usd_cap if config.weekly_llm_cost_usd_cap is not None else '<none>'}",
        f"Weekly drafted posts: {drafted_this_week}",
        f"Weekly logged LLM cost: ${llm_cost:.4f}",
        f"Max concurrent autonomous drafts: {config.max_concurrent}",
        f"In-flight autonomous drafts: {in_flight}",
        f"Escalation triggers: {', '.join(config.escalation_triggers) or '<none>'}",
        f"Kill switch: {kill_switch} ({'present' if kill_switch.exists() else 'absent'})",
    ]
    if recent:
        latest = recent[0]
        lines.append(
            f"Latest decision: #{latest.id} {latest.decision_type} at {latest.decided_at}"
            + (" (escalated)" if latest.escalated else "")
        )
    else:
        lines.append("Latest decision: <none>")
    return "\n".join(lines)


def render_autonomous_digest(
    connection,
    *,
    since: str = "7d",
    now: Optional[str] = None,
) -> str:
    reference = _parse_reference_time(now)
    cutoff = reference - _parse_since_window(since)
    decisions = list_autonomous_decisions(connection, since=cutoff.isoformat(timespec="seconds"))
    escalations = [item for item in decisions if item.escalated]
    overrides = [item for item in decisions if item.human_overrode]
    llm_cost = sum(float(item.cost_usd or 0.0) for item in decisions)
    lines = [
        f"Autonomous digest ({since})",
        f"Decisions: {len(decisions)}",
        f"Escalations: {len(escalations)}",
        f"Human overrides: {len(overrides)}",
        f"Logged LLM cost: ${llm_cost:.4f}",
        "Recent actions:",
    ]
    if not decisions:
        lines.append("- <none>")
        return "\n".join(lines)
    for decision in decisions[:20]:
        post_label = f" post #{decision.post_id}" if decision.post_id is not None else ""
        escalation = " escalated" if decision.escalated else ""
        override = " overridden" if decision.human_overrode else ""
        lines.append(
            f"- #{decision.id} {decision.decision_type}{post_label}{escalation}{override}: {decision.rationale}"
        )
    return "\n".join(lines)


def run_autonomous_tick(
    connection,
    *,
    app_config: PostRelayConfig,
    env_file: Optional[Path] = Path(".env"),
    now: Optional[str] = None,
    caption_generator=None,
) -> AutonomousTickResult:
    config = get_autonomous_config(connection)
    if not config.enabled:
        raise AutonomousModeError("Autonomous mode is disabled. Run `post-relay auto enable` first.")
    reference = _parse_reference_time(now)
    decision_ids: list[int] = []
    kill_switch = app_config.autonomous.kill_switch_file
    if kill_switch.exists():
        record = _log_decision(
            connection,
            post_id=None,
            decision_type="kill_switch_stop",
            rationale=f"Kill switch present at {kill_switch}; autonomous loop stopped before mutating any post state.",
            confidence=1.0,
            escalated=True,
        )
        return AutonomousTickResult(
            action="kill_switch_stop",
            trust_mode=config.trust_mode,
            draft_id=None,
            scheduled_for=None,
            escalated=True,
            confidence=1.0,
            rationale=record.rationale,
            decision_ids=[record.id],
        )

    weekly_drafts = _count_weekly_autonomous_drafts(connection, reference)
    weekly_cost = _sum_weekly_autonomous_cost(connection, reference)
    if config.weekly_cap > 0 and weekly_drafts >= config.weekly_cap:
        record = _log_decision(
            connection,
            post_id=None,
            decision_type="weekly_cap_reached",
            rationale=f"Weekly autonomous draft cap reached ({weekly_drafts}/{config.weekly_cap}); no new draft was created.",
            confidence=1.0,
            escalated=True,
        )
        return AutonomousTickResult("weekly_cap_reached", config.trust_mode, None, None, True, 1.0, record.rationale, [record.id])

    if config.weekly_llm_cost_usd_cap is not None and weekly_cost >= config.weekly_llm_cost_usd_cap:
        record = _log_decision(
            connection,
            post_id=None,
            decision_type="llm_cost_cap_reached",
            rationale=(
                f"Weekly autonomous LLM cost cap reached (${weekly_cost:.4f}/${config.weekly_llm_cost_usd_cap:.4f}); "
                "human review is required before another autonomous caption run."
            ),
            confidence=1.0,
            escalated=True,
            cost_usd=weekly_cost,
        )
        return AutonomousTickResult("llm_cost_cap_reached", config.trust_mode, None, None, True, 1.0, record.rationale, [record.id])

    if _count_in_flight_autonomous_drafts(connection) >= config.max_concurrent:
        record = _log_decision(
            connection,
            post_id=None,
            decision_type="max_concurrent_reached",
            rationale=f"Autonomous in-flight draft limit reached ({config.max_concurrent}); no new draft was created this tick.",
            confidence=1.0,
            escalated=False,
        )
        return AutonomousTickResult("max_concurrent_reached", config.trust_mode, None, None, False, 1.0, record.rationale, [record.id])

    goal = get_active_user_goal(connection)
    if "missing_goal" in config.escalation_triggers and goal is None:
        record = _log_decision(
            connection,
            post_id=None,
            decision_type="missing_goal",
            rationale="Active user goal is missing; autonomous drafting stopped until a local goal artifact is agreed.",
            confidence=0.0,
            escalated=True,
        )
        return AutonomousTickResult("missing_goal", config.trust_mode, None, None, True, 0.0, record.rationale, [record.id])

    if (
        config.weekly_llm_cost_usd_cap is not None
        and "cost_cap_warning" in config.escalation_triggers
        and weekly_cost >= (config.weekly_llm_cost_usd_cap * 0.8)
    ):
        record = _log_decision(
            connection,
            post_id=None,
            decision_type="cost_cap_warning",
            rationale=(
                f"Autonomous weekly LLM spend is at ${weekly_cost:.4f}, above 80% of the configured cap "
                f"(${config.weekly_llm_cost_usd_cap:.4f}); human review requested before another draft."
            ),
            confidence=0.8,
            escalated=True,
            cost_usd=weekly_cost,
        )
        return AutonomousTickResult("cost_cap_warning", config.trust_mode, None, None, True, 0.8, record.rationale, [record.id])

    rankings = build_candidate_rankings(connection, limit=25, vision_enabled=True)
    candidate = next((item for item in rankings if item.draft_id is None), None)
    if candidate is None:
        record = _log_decision(
            connection,
            post_id=None,
            decision_type="no_candidate_available",
            rationale="No undrafted candidate groups are available for autonomous work.",
            confidence=1.0,
            escalated=False,
        )
        return AutonomousTickResult("no_candidate_available", config.trust_mode, None, None, False, 1.0, record.rationale, [record.id])

    vision_stats = build_candidate_vision_stats(connection).get(candidate.candidate_id)
    confidence, confidence_notes = _compute_confidence(candidate.score, goal_present=goal is not None, vision_stats=vision_stats)
    if "low_confidence" in config.escalation_triggers and confidence < 0.7:
        record = _log_decision(
            connection,
            post_id=None,
            decision_type="low_confidence",
            rationale=(
                f"Top candidate #{candidate.candidate_id} was not auto-drafted because confidence was {confidence:.2f}. "
                + " ".join(confidence_notes)
            ),
            confidence=confidence,
            escalated=True,
        )
        return AutonomousTickResult("low_confidence", config.trust_mode, None, None, True, confidence, record.rationale, [record.id])
    if "low_quality" in config.escalation_triggers and vision_stats is not None and vision_stats.avg_overall < 0.5:
        record = _log_decision(
            connection,
            post_id=None,
            decision_type="low_quality",
            rationale=(
                f"Top candidate #{candidate.candidate_id} averaged vision quality {vision_stats.avg_overall:.2f}; "
                "human review is required before autonomous drafting."
            ),
            confidence=confidence,
            escalated=True,
        )
        return AutonomousTickResult("low_quality", config.trust_mode, None, None, True, confidence, record.rationale, [record.id])
    if "near_dup_in_set" in config.escalation_triggers and vision_stats is not None and vision_stats.duplicate_pair_count > 0:
        record = _log_decision(
            connection,
            post_id=None,
            decision_type="near_dup_in_set",
            rationale=(
                f"Top candidate #{candidate.candidate_id} has {vision_stats.duplicate_pair_count} near-duplicate pair(s); "
                "human review is required before autonomous drafting."
            ),
            confidence=confidence,
            escalated=True,
        )
        return AutonomousTickResult("near_dup_in_set", config.trust_mode, None, None, True, confidence, record.rationale, [record.id])

    settings = load_caption_generator_settings(env_file)
    if not settings.api_key:
        raise AutonomousModeError(
            "POST_RELAY_ANTHROPIC_API_KEY, ANTHROPIC_API_KEY, POST_RELAY_ANTHROPIC_AUTH_TOKEN, or ANTHROPIC_AUTH_TOKEN is required for autonomous mode."
        )

    draft = create_draft_from_candidate(connection, candidate.candidate_id)
    decision_ids.append(
        _log_decision(
            connection,
            post_id=draft.id,
            decision_type="draft_create",
            rationale=f"Created post #{draft.id} from candidate #{candidate.candidate_id} ({candidate.title}) for autonomous drafting.",
            confidence=confidence,
            escalated=False,
        ).id
    )

    try:
        package = build_guided_draft_package(
            connection,
            draft.id,
            engine="llm",
            env_file=env_file,
            caption_generator=caption_generator,
        )
    except CaptionGenerationCostCapError as error:
        record = _log_decision(
            connection,
            post_id=draft.id,
            decision_type="caption_cost_cap",
            rationale=str(error),
            confidence=confidence,
            escalated=True,
        )
        decision_ids.append(record.id)
        return AutonomousTickResult("caption_cost_cap", config.trust_mode, draft.id, None, True, confidence, record.rationale, decision_ids)

    latest_generation = _latest_caption_generation(connection, draft.id)
    if latest_generation is None or latest_generation.status != "success" or package.warnings:
        rationale = "Autonomous caption generation did not return a clean LLM result; human review is required."
        if package.warnings:
            rationale = " ".join(package.warnings)
        elif latest_generation is not None and latest_generation.error_message:
            rationale = latest_generation.error_message
        record = _log_decision(
            connection,
            post_id=draft.id,
            decision_type="caption_escalation",
            rationale=rationale,
            confidence=confidence,
            escalated=True,
            llm_model=latest_generation.model if latest_generation else None,
            input_tokens=latest_generation.input_tokens if latest_generation else None,
            output_tokens=latest_generation.output_tokens if latest_generation else None,
            cost_usd=latest_generation.cost_usd if latest_generation else None,
        )
        decision_ids.append(record.id)
        return AutonomousTickResult("caption_escalation", config.trust_mode, draft.id, None, True, confidence, record.rationale, decision_ids)

    accept_guided_draft_package(connection, package, caption_index=1)
    decision_ids.append(
        _log_decision(
            connection,
            post_id=draft.id,
            decision_type="caption_choose",
            rationale="Accepted the first validated LLM caption option and persisted the guided package locally.",
            confidence=confidence,
            escalated=False,
            llm_model=latest_generation.model,
            input_tokens=latest_generation.input_tokens,
            output_tokens=latest_generation.output_tokens,
            cost_usd=latest_generation.cost_usd,
        ).id
    )

    submit_draft_for_review(connection, draft.id)
    approve_draft_content(connection, draft.id, approved_by=_AUTONOMOUS_APPROVER, notes="Autonomous content approval.")
    decision_ids.append(
        _log_decision(
            connection,
            post_id=draft.id,
            decision_type="content_approve",
            rationale="Submitted the autonomous draft for review and recorded content approval locally.",
            confidence=confidence,
            escalated=False,
        ).id
    )

    scheduled_for: Optional[str] = None
    if config.trust_mode in {"draft_and_schedule", "full"}:
        schedule_plan = build_schedule_recommendations(connection, now=reference.isoformat(timespec="seconds"), limit=1)
        scheduled_for = schedule_plan.recommendations[0].scheduled_for
        scheduled = schedule_draft(connection, draft.id, scheduled_for=scheduled_for)
        decision_ids.append(
            _log_decision(
                connection,
                post_id=draft.id,
                decision_type="schedule_set",
                rationale=f"Scheduled post #{draft.id} for {scheduled.scheduled_for} using the top local schedule recommendation.",
                confidence=confidence,
                escalated=False,
            ).id
        )

    if config.trust_mode == "full":
        try:
            stage_plan = plan_r2_staging_for_draft(
                connection,
                draft.id,
                app_config.r2_staging,
                review_artifact_root=app_config.review_artifacts.root,
                publish_export_root=app_config.publish_exports.root,
            )
            decision_ids.append(
                _log_decision(
                    connection,
                    post_id=draft.id,
                    decision_type="stage_plan",
                    rationale=(
                        f"Prepared a local R2 staging plan with {len(stage_plan.media_items)} media item(s); "
                        f"ready_to_upload={'yes' if stage_plan.ready_to_upload else 'no'}."
                    ),
                    confidence=confidence,
                    escalated=not stage_plan.ready_to_upload,
                ).id
            )
        except (R2StagingConfigError, ValueError) as error:
            decision_ids.append(
                _log_decision(
                    connection,
                    post_id=draft.id,
                    decision_type="stage_plan",
                    rationale=f"Autonomous staging requires operator follow-up: {error}",
                    confidence=confidence,
                    escalated=True,
                ).id
            )

    if config.trust_mode in {"draft_and_schedule", "full"}:
        create_post_opportunity(
            connection,
            trigger_type="cadence_due",
            trigger_key=f"auto-approval-{draft.id}",
            title=f"Autonomous post #{draft.id} is ready for final approval",
            summary="An autonomous draft is content-approved, scheduled, and waiting for final human publish approval.",
            rationale="Autonomous mode preserves the final human publish gate; review the preview, then approve or revise.",
            suggested_next_action=f"Send the private DM publish-approval prompt for post #{draft.id}.",
            draft_id=draft.id,
            due_at=scheduled_for,
        )
        record = _log_decision(
            connection,
            post_id=draft.id,
            decision_type="final_approval_request",
            rationale=(
                f"Post #{draft.id} is ready for final human approval. Next safe action: "
                f"post-relay discord dm-publish-approval-send --post-id {draft.id} --db data/post_relay.sqlite"
            ),
            confidence=confidence,
            escalated=True,
        )
        decision_ids.append(record.id)
        return AutonomousTickResult(
            action="final_approval_request",
            trust_mode=config.trust_mode,
            draft_id=draft.id,
            scheduled_for=scheduled_for,
            escalated=True,
            confidence=confidence,
            rationale=record.rationale,
            decision_ids=decision_ids,
        )

    final_draft = get_draft(connection, draft.id)
    return AutonomousTickResult(
        action="draft_created",
        trust_mode=config.trust_mode,
        draft_id=draft.id,
        scheduled_for=final_draft.scheduled_for if final_draft is not None else None,
        escalated=False,
        confidence=confidence,
        rationale=f"Autonomous draft #{draft.id} was created and content-approved locally.",
        decision_ids=decision_ids,
    )


def _normalize_trust_mode(value: str) -> str:
    normalized = value.strip().lower()
    if normalized not in VALID_TRUST_MODES:
        raise AutonomousModeError(f"Unsupported trust mode: {value}")
    return normalized


def _normalize_escalation_triggers(values: Sequence[str]) -> list[str]:
    normalized: list[str] = []
    for value in values:
        for piece in value.split(","):
            trigger = piece.strip().lower()
            if not trigger:
                continue
            if trigger not in VALID_ESCALATION_TRIGGERS:
                raise AutonomousModeError(f"Unsupported escalation trigger: {trigger}")
            if trigger not in normalized:
                normalized.append(trigger)
    return normalized


def _decision_from_row(row) -> AutonomousDecisionRecord:
    return AutonomousDecisionRecord(
        id=int(row[0]),
        post_id=int(row[1]) if row[1] is not None else None,
        decision_type=str(row[2]),
        rationale=str(row[3]),
        confidence=float(row[4]),
        escalated=bool(row[5]),
        human_overrode=bool(row[6]) if row[6] is not None else None,
        override_reason=row[7],
        llm_model=row[8],
        input_tokens=int(row[9]) if row[9] is not None else None,
        output_tokens=int(row[10]) if row[10] is not None else None,
        cost_usd=float(row[11]) if row[11] is not None else None,
        decided_at=str(row[12]),
    )


def _log_decision(
    connection,
    *,
    post_id: Optional[int],
    decision_type: str,
    rationale: str,
    confidence: float,
    escalated: bool,
    llm_model: Optional[str] = None,
    input_tokens: Optional[int] = None,
    output_tokens: Optional[int] = None,
    cost_usd: Optional[float] = None,
) -> AutonomousDecisionRecord:
    cursor = connection.execute(
        """
        insert into autonomous_decisions (
            post_id,
            decision_type,
            rationale,
            confidence,
            escalated,
            llm_model,
            input_tokens,
            output_tokens,
            cost_usd
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            post_id,
            decision_type,
            rationale.strip(),
            confidence,
            1 if escalated else 0,
            llm_model,
            input_tokens,
            output_tokens,
            cost_usd,
        ),
    )
    row = connection.execute(
        """
        select id,
               post_id,
               decision_type,
               rationale,
               confidence,
               escalated,
               human_overrode,
               override_reason,
               llm_model,
               input_tokens,
               output_tokens,
               cost_usd,
               decided_at
        from autonomous_decisions
        where id = ?
        """,
        (int(cursor.lastrowid),),
    ).fetchone()
    connection.commit()
    return _decision_from_row(row)


def _parse_reference_time(now: Optional[str]) -> datetime:
    if now is None:
        return datetime.now().astimezone()
    parsed = datetime.fromisoformat(now)
    if parsed.tzinfo is None:
        raise AutonomousModeError("Autonomous timestamps must include a timezone offset.")
    return parsed


def _parse_since_window(value: str) -> timedelta:
    raw = value.strip().lower()
    if raw.endswith("d") and raw[:-1].isdigit():
        return timedelta(days=int(raw[:-1]))
    if raw.endswith("h") and raw[:-1].isdigit():
        return timedelta(hours=int(raw[:-1]))
    raise AutonomousModeError(f"Unsupported --since value: {value}")


def _count_weekly_autonomous_drafts(connection, reference: datetime) -> int:
    row = connection.execute(
        """
        select count(*)
        from autonomous_decisions
        where decision_type = 'draft_create'
          and decided_at >= ?
        """,
        ((reference - timedelta(days=7)).isoformat(timespec="seconds"),),
    ).fetchone()
    return int(row[0] or 0)


def _sum_weekly_autonomous_cost(connection, reference: datetime) -> float:
    row = connection.execute(
        """
        select coalesce(sum(cost_usd), 0.0)
        from autonomous_decisions
        where decided_at >= ?
        """,
        ((reference - timedelta(days=7)).isoformat(timespec="seconds"),),
    ).fetchone()
    return float(row[0] or 0.0)


def _count_in_flight_autonomous_drafts(connection) -> int:
    row = connection.execute(
        f"""
        select count(distinct d.id)
        from drafts d
        join autonomous_decisions ad on ad.post_id = d.id
        where ad.decision_type = 'draft_create'
          and d.status in ({",".join("?" for _ in _ACTIVE_DRAFT_STATUSES)})
        """,
        tuple(sorted(_ACTIVE_DRAFT_STATUSES)),
    ).fetchone()
    return int(row[0] or 0)


def _compute_confidence(score: int, *, goal_present: bool, vision_stats) -> tuple[float, list[str]]:
    score_norm = min(max(score, 0), 20) / 20.0
    quality_norm = vision_stats.avg_overall if vision_stats is not None else 0.6
    confidence = 0.35 + (0.35 * score_norm) + (0.2 * quality_norm) + (0.1 if goal_present else 0.0)
    confidence = max(0.0, min(confidence, 0.99))
    notes = [
        f"Candidate score contributed {score_norm:.2f}.",
        f"Vision quality contributed {quality_norm:.2f}.",
        "Active goal present." if goal_present else "Active goal missing.",
    ]
    return confidence, notes


def _latest_caption_generation(connection, draft_id: int) -> Optional[CaptionGenerationRecord]:
    history = list_caption_generations(connection, draft_id)
    return history[0] if history else None


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")

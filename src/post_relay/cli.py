from __future__ import annotations

from contextlib import suppress
from dataclasses import asdict, replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import secrets
from typing import Optional
from urllib.error import URLError

import typer

from post_relay.acceptance_evidence import (
    build_acceptance_evidence_report,
    build_acceptance_next_steps_report,
    build_acceptance_readiness_report,
    bootstrap_acceptance_local_prerequisites,
    render_acceptance_seed_report,
    render_acceptance_evidence_report,
    render_acceptance_bootstrap_report,
    render_acceptance_next_steps_report,
    render_acceptance_readiness_report,
    seed_acceptance_local_evidence,
)
from post_relay.approvals import (
    DraftNotFound as ApprovalDraftNotFound,
    DraftNotReadyForApproval,
    approve_draft_content,
    edit_draft_content,
    submit_draft_for_review,
)
from post_relay.analytics_feedback import (
    DEFAULT_INSIGHT_METRICS,
    PublishedPostSnapshotNotReady,
    build_analytics_cadence_plan,
    build_feedback_summary,
    build_follower_growth_plan,
    build_follower_growth_summary,
    build_insights_collection_plan,
    collect_and_store_due_analytics,
    collect_and_store_follower_metrics,
    collect_and_store_media_insights,
    record_published_post_snapshot,
    render_analytics_cadence_plan,
    render_due_analytics_collection_result,
    render_due_analytics_dry_run,
    render_feedback_summary,
    render_follower_fetch_dry_run,
    render_follower_growth_summary,
    render_follower_metric_snapshot,
    render_insights_fetch_dry_run,
    render_insights_fetch_error,
    render_media_insight_snapshot,
    render_published_post_snapshot,
)
from post_relay.autonomous import (
    AutonomousModeError,
    disable_autonomous_mode,
    enable_autonomous_mode,
    get_autonomous_config,
    override_autonomous_decision,
    render_autonomous_digest,
    render_autonomous_status,
    run_autonomous_tick,
)
from post_relay.caption_generation import (
    CaptionGenerationCostCapError,
    build_caption_generation_benchmark_report,
    load_caption_generator_settings,
    render_caption_generation_audit_report,
    render_caption_generation_benchmark,
    render_caption_generation_benchmark_report,
    render_caption_generation_history,
    render_llm_cost_summary,
    run_caption_generation_benchmark,
    run_caption_generation_benchmark_audit,
    write_caption_generation_audit_report,
    write_caption_generation_benchmark_report,
)
from post_relay.candidates import build_candidate_groups
from post_relay.config import PostRelayConfig, load_config
from post_relay.daemon import (
    daemon_status_text,
    generate_or_load_api_key,
    start_daemon_process,
    stop_daemon_process,
)
from post_relay.daemon import DEFAULT_DAEMON_PORT
from post_relay.context_questions import (
    DraftNotFound as ContextDraftNotFound,
    generate_context_questions_for_draft,
)
from post_relay.db import (
    connect_db,
    connect_hosted_runtime_db,
    initialize_db,
    initialize_hosted_runtime_db,
)
from post_relay.drafts import CandidateNotFound, create_draft_from_candidate
from post_relay.dm_guided_review import DmGuidedReviewError, handle_dm_guided_review_reply
from post_relay.dm_intake import DmIntakeError, handle_dm_intake
from post_relay.dm_operating_loop import DmNextActionError, build_dm_next_action_plan
from post_relay.dm_scheduling import (
    DmSchedulingError,
    handle_dm_publish_approval_reply,
    handle_dm_schedule_reply,
    poll_dm_publish_approval_reply,
    poll_dm_schedule_reply,
    send_dm_publish_approval_prompt,
    send_dm_schedule_prompt,
)
from post_relay.discord_dm import (
    DiscordDmError,
    DiscordSelectionParseError,
    DiscordRestTransport,
    handle_dm_selection_reply,
    load_discord_dm_config_from_env,
    poll_dm_guided_review_reply,
    poll_dm_intake_reply,
    poll_dm_selection_reply,
    send_dm_guided_review_prompt,
    send_dm_selection_prompt,
)
from post_relay.discord_preview import (
    DraftNotFound as DiscordPreviewDraftNotFound,
    build_discord_preview_payload,
    build_discord_selection_payload,
)
from post_relay.discord_selection import (
    DraftNotFound as DiscordSelectionDraftNotFound,
    InvalidDiscordSelection,
    apply_discord_photo_selection,
    build_discord_selection_request,
)
from post_relay.guided_draft import (
    DraftNotFound as GuidedDraftNotFound,
    InvalidGuidedDraftPackage,
    accept_guided_draft_package,
    build_guided_draft_package,
    guided_package_from_record,
)
from post_relay.hosted_runtime import (
    bootstrap_hosted_runtime_from_settings,
    build_hosted_meta_kms_audit_error_report,
    build_hosted_meta_kms_audit_report,
    build_hosted_slo_audit_report,
    build_hosted_tenant_attestation_template,
    build_hosted_tenant_isolation_audit_error_report,
    build_hosted_tenant_isolation_audit_report,
    build_hosted_service_health_from_settings,
    load_hosted_runtime_settings,
    render_hosted_meta_kms_audit_report,
    render_hosted_local_smoke_report,
    render_hosted_runtime_bootstrap_report,
    render_hosted_service_health_report,
    render_hosted_slo_audit_report,
    render_hosted_tenant_isolation_audit_report,
    render_hosted_worker_loop_summary,
    render_hosted_runtime_settings,
    render_hosted_worker_batch_result,
    render_hosted_worker_result,
    run_hosted_local_smoke,
    run_hosted_publish_worker_batch_from_settings,
    run_hosted_publish_worker_loop,
    run_hosted_publish_worker_once_from_settings,
    serve_hosted_api_from_settings,
    write_hosted_meta_kms_audit_report,
    write_hosted_slo_audit_report,
    write_hosted_tenant_attestation_template,
    write_hosted_tenant_isolation_audit_report,
)
from post_relay.hosted_api import (
    HostedApiError,
    record_hosted_service_health_import,
    record_hosted_service_health_observation,
)
from post_relay.hosted_monitoring import (
    HostedMonitoringError,
    build_cloudwatch_monitor_source_template,
    build_cloudwatch_health_export,
    discover_enabled_aws_regions,
    discover_cloudwatch_health_candidates,
    parse_cloudwatch_dimensions,
    render_cloudwatch_health_discovery_report,
    render_cloudwatch_health_export_report,
    write_cloudwatch_health_discovery_report,
    write_cloudwatch_monitor_source_template,
    write_cloudwatch_health_observations,
)
from post_relay.hosted_deployment import (
    build_hosted_deployment_report,
    render_hosted_deployment_report,
)
from post_relay.final_post_artifacts import render_final_post_preview_artifact
from post_relay.final_publish_preview import build_final_publish_preview
from post_relay.indexer import index_photo_sources
from post_relay.location_tags import (
    DraftNotFound as LocationTagDraftNotFound,
    build_location_candidate_review,
    set_draft_location_tag,
    skip_draft_location_tag,
)
from post_relay.lightroom import (
    LightroomCatalogLocked,
    LightroomCatalogNotFound,
    LightroomCollectionNotFound,
    UnsupportedLightroomCatalog,
    connect_lightroom_catalog,
    detect_lightroom_catalogs,
    disconnect_lightroom_connection,
    render_lightroom_status,
    sync_lightroom_connections,
    watch_lightroom_connections,
)
from post_relay.lightroom_plugin import (
    build_lightroom_plugin_validation_report,
    build_lightroom_runtime_attestation_template,
    build_lightroom_runtime_validation_report,
    install_lightroom_plugin,
    load_lightroom_runtime_attestation,
    normalize_lightroom_runtime_platform,
    uninstall_lightroom_plugin,
    validate_lightroom_plugin_bundle,
    write_lightroom_plugin_validation_report,
    write_lightroom_runtime_attestation_template,
    write_lightroom_runtime_validation_report,
)
from post_relay.meta_graph import (
    AccountDiscoveryResult,
    DiscoveredMetaAccount,
    MetaGraphClient,
    MetaGraphConfig,
    MetaGraphConfigError,
    MetaGraphRequestError,
    TokenExtensionResult,
    build_meta_oauth_authorization_url,
    load_meta_graph_config,
    load_meta_oauth_config,
    update_meta_graph_access_token_env_file,
    update_meta_graph_account_ids_env_file,
    update_meta_graph_oauth_env_file,
)
from post_relay.media_selection import (
    DraftNotFound as MediaSelectionDraftNotFound,
    InvalidMediaSelection,
    apply_draft_crop_feedback,
    apply_draft_media_selection,
    build_draft_media_plan,
)
from post_relay.media_awareness import (
    mark_media_used,
    render_media_usage_record,
    render_media_usage_summary,
    summarize_media_usage,
)
from post_relay.publishing import (
    DraftNotFound as PublishDraftNotFound,
    DraftNotReadyForImagePublish,
    PublishValidationError,
    ReelPublishValidationAuditReport,
    UnsupportedPublishDraft,
    execute_carousel_publish_validation,
    execute_reel_publish_validation,
    execute_single_image_publish_validation,
    prepare_carousel_publish_validation,
    prepare_reel_publish_validation,
    prepare_single_image_publish_validation,
    resolve_staged_r2_publish_image_urls,
    write_reel_publish_validation_audit_report,
    write_reel_publish_validation_report,
)
from post_relay.opportunity_checks import execute_opportunity_checks, plan_opportunity_checks
from post_relay.publish_exports import (
    DraftNotFound as PublishExportDraftNotFound,
    UnsupportedLandscapeTreatment,
    UnsupportedPublishExportProfile,
    render_publish_exports_for_draft,
)
from post_relay.publish_destinations import (
    DEFAULT_DESTINATIONS,
    DestinationConfigError,
    build_multi_destination_plan,
    execute_multi_destination_publish,
    normalize_destinations,
    render_publish_attempt_status,
    resolve_enabled_destinations,
    set_enabled_destinations,
    test_destination_credentials,
)
from post_relay.post_opportunities import (
    PostOpportunityError,
    build_proactive_discord_suggestion_setup_plan,
    convert_post_opportunity_to_draft,
    create_post_opportunity_result,
    dismiss_post_opportunity,
    mark_post_opportunity_dm_sent,
    plan_proactive_opportunity_dm,
    render_proactive_discord_suggestion_setup_plan,
    snooze_post_opportunity,
)
from post_relay.repository import (
    get_draft,
    get_library_stats,
    get_guided_draft_package,
    list_candidate_group_photo_paths,
    list_active_approvals,
    list_candidate_groups,
    list_context_questions,
    list_drafts,
    list_post_opportunities,
)
from post_relay.r2_staging import (
    DraftNotFound as R2StagingDraftNotFound,
    R2PublishExportsRequired,
    R2StagingConfigError,
    plan_r2_staging_for_draft,
)
from post_relay.r2_staging_upload import (
    R2CleanupSafetyError,
    R2StagingUploadError,
    cleanup_r2_staged_objects_for_draft,
    upload_r2_staging_for_draft,
)
from post_relay.recommendations import (
    NO_MUTATION_STATEMENT,
    clear_recommendation_weight_override,
    record_caption_feedback,
    render_candidate_rankings,
    render_caption_feedback_result,
    render_caption_style_recommendations,
    render_recommendation_weight_retrain_result,
    render_recommendation_weights,
    render_schedule_recommendations,
    render_signal_baseline,
    retrain_recommendation_weights,
    set_recommendation_weight_override,
)
from post_relay.review_artifacts import DraftNotFound as ArtifactDraftNotFound
from post_relay.review_artifacts import (
    OversizedReviewArtifactSet,
    UnsafeArtifactRoot,
    render_review_artifacts_for_draft,
)
from post_relay.review_package import DraftNotFound, build_draft_review_package
from post_relay.scheduled_publish_runner import (
    ScheduledPublishNotReady,
    build_scriptless_scheduled_publish_plan,
    execute_due_scheduled_publish,
    preflight_due_scheduled_publish,
)
from post_relay.scheduled_posts import build_scheduled_post_feedback
from post_relay.scheduling import (
    DraftNotFound as SchedulingDraftNotFound,
    DraftNotReadyForPublishApproval,
    DraftNotReadyForScheduling,
    approve_draft_for_publishing,
    request_publish_approval,
    schedule_draft,
)
from post_relay.setup_doctor import build_setup_doctor_report, render_setup_doctor_report
from post_relay.setup_wizard import render_setup_wizard_result, run_setup_wizard
from post_relay.terminal_images import render_inline_file_paths
from post_relay.tunnel_staging import (
    ActiveTunnelSessionError,
    TunnelSmokeAuditReport,
    TunnelSmokeFetchError,
    TunnelSessionNotFound,
    TunnelStartError,
    execute_due_scheduled_publish_from_tunnel,
    plan_tunnel_staging_for_draft,
    preflight_due_scheduled_publish_from_tunnel,
    resolve_tunnel_publish_image_urls,
    run_tunnel_smoke_for_draft,
    start_tunnel_session,
    stop_tunnel_session,
    tunnel_status_text,
    write_tunnel_smoke_audit_report,
    write_tunnel_smoke_report,
)
from post_relay.user_goals import (
    get_active_user_goal,
    list_user_goal_versions,
    render_user_goal,
    render_user_goal_agent_brief,
    upsert_active_user_goal,
)
from post_relay.vision import (
    benchmark_vision_index_audit,
    benchmark_vision_index,
    build_candidate_near_duplicate_report,
    build_vision_status,
    index_vision_features,
    prepare_vision_model_assets,
    render_candidate_near_duplicate_report,
    render_vision_benchmark_audit_report,
    render_vision_benchmark_report,
    render_vision_setup_result,
    render_vision_status,
    write_vision_benchmark_audit_report,
    write_vision_benchmark_report,
)
from post_relay.web_review import start_web_review_server, stop_web_review_server, web_review_status
from post_relay.video_validation import ReelValidationError, extract_reel_thumbnail

app = typer.Typer(help="Post Relay local-first Instagram content workflow.")
db_app = typer.Typer(help="Database commands.")
index_app = typer.Typer(help="Media indexing commands.")
library_app = typer.Typer(help="Library inspection commands.")
lightroom_app = typer.Typer(help="Lightroom Classic integration commands.")
lightroom_catalogs_app = typer.Typer(help="Lightroom catalog discovery commands.")
daemon_app = typer.Typer(help="Local Lightroom ingest daemon commands.")
hosted_app = typer.Typer(help="Hosted SaaS-shell runtime commands.")
auto_app = typer.Typer(help="Autonomous draft-loop commands.")
media_app = typer.Typer(help="User-scoped media awareness commands.")
vision_app = typer.Typer(help="Local vision-scoring commands.")
web_app = typer.Typer(help="Local crop/order web review commands.")
tunnel_app = typer.Typer(help="Self-hosted public URL tunnel commands.")
destinations_app = typer.Typer(help="Per-platform destination credential commands.")
publish_app = typer.Typer(help="Cross-platform publish commands.")
meta_app = typer.Typer(help="Meta Graph validation commands.")
candidates_app = typer.Typer(help="Candidate post group commands.")
drafts_app = typer.Typer(help="Post lifecycle commands; records still use the existing drafts CLI namespace.")
dm_app = typer.Typer(help="Private DM simulation commands.")
discord_app = typer.Typer(help="Discord DM integration commands.")
opportunities_app = typer.Typer(help="Local post opportunity commands.")
analytics_app = typer.Typer(help="Post-publish analytics and feedback commands.")
acceptance_app = typer.Typer(help="Acceptance evidence audit commands.")
goals_app = typer.Typer(help="User/agent goal artifact commands.")
recommendations_app = typer.Typer(help="Local advisory recommendation commands.")
recommendation_weights_app = typer.Typer(help="Stored learned recommendation weight commands.")
draft_questions_app = typer.Typer(help="Post context question commands.")
draft_artifacts_app = typer.Typer(help="Post review artifact commands.")
draft_final_preview_artifact_app = typer.Typer(help="Post final preview artifact commands.")
draft_publish_exports_app = typer.Typer(help="Post publish export commands.")
draft_destinations_app = typer.Typer(help="Per-post destination selection commands.")
app.add_typer(db_app, name="db")
app.add_typer(index_app, name="index")
app.add_typer(library_app, name="library")
app.add_typer(lightroom_app, name="lightroom")
app.add_typer(daemon_app, name="daemon")
app.add_typer(hosted_app, name="hosted")
app.add_typer(auto_app, name="auto")
app.add_typer(media_app, name="media")
app.add_typer(vision_app, name="vision")
app.add_typer(web_app, name="web")
app.add_typer(tunnel_app, name="tunnel")
app.add_typer(destinations_app, name="destinations")
app.add_typer(publish_app, name="publish")
app.add_typer(meta_app, name="meta")
app.add_typer(candidates_app, name="candidates")
app.add_typer(drafts_app, name="drafts")
app.add_typer(dm_app, name="dm")
app.add_typer(discord_app, name="discord")
app.add_typer(opportunities_app, name="opportunities")
app.add_typer(analytics_app, name="analytics")
app.add_typer(acceptance_app, name="acceptance")
app.add_typer(goals_app, name="goals")
app.add_typer(recommendations_app, name="recommendations")
recommendations_app.add_typer(recommendation_weights_app, name="weights")
lightroom_app.add_typer(lightroom_catalogs_app, name="catalogs")
drafts_app.add_typer(draft_questions_app, name="questions")
drafts_app.add_typer(draft_artifacts_app, name="artifacts")
drafts_app.add_typer(draft_final_preview_artifact_app, name="final-preview-artifact")
drafts_app.add_typer(draft_publish_exports_app, name="publish-exports")
drafts_app.add_typer(draft_destinations_app, name="destinations")

DEFAULT_DB_PATH = Path("data/post_relay.sqlite")


@app.command()
def version() -> None:
    """Print the current Post Relay version."""
    typer.echo("post-relay 0.1.0")


@app.command("doctor")
def setup_doctor(
    config: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Path to photo_sources.yaml."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path to private .env file."),
) -> None:
    """Check local setup readiness without making network calls."""
    report = build_setup_doctor_report(config_path=config, db_path=db, env_file=env_file)
    typer.echo(render_setup_doctor_report(report))


@app.command("setup")
def setup_wizard(
    photo_root: Optional[Path] = typer.Option(
        None,
        "--photo-root",
        help="Processed/exported photo folder to use as the first local source.",
    ),
    config: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Path to write photo_sources.yaml."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path to initialize if missing."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path to write private .env if missing."),
    env_template: Path = typer.Option(Path(".env.example"), "--env-template", help="Template to copy for .env."),
    config_template: Path = typer.Option(
        Path("config/photo_sources.example.yaml"),
        "--config-template",
        help="Template to copy and customize for photo_sources.yaml.",
    ),
    initialize_database: bool = typer.Option(True, "--init-db/--no-init-db", help="Initialize the SQLite database if it is missing."),
) -> None:
    """Create a non-destructive local-first setup without network calls."""
    selected_photo_root = photo_root or Path(typer.prompt("Processed/exported photo folder"))
    result = run_setup_wizard(
        photo_root=selected_photo_root,
        env_file=env_file,
        config_path=config,
        db_path=db,
        env_template=env_template,
        config_template=config_template,
        initialize_database=initialize_database,
    )
    typer.echo(render_setup_wizard_result(result))
    if not result.success:
        raise typer.Exit(code=1)


@goals_app.command("init")
def goals_init(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
    title: str = typer.Option(..., "--title", help="Short name for the active user goal."),
    statement: str = typer.Option(..., "--statement", help="North-star goal statement for the user and agent."),
    target_audience: Optional[str] = typer.Option(None, "--target-audience", help="Audience the account is trying to serve."),
    pillar: Optional[list[str]] = typer.Option(None, "--pillar", help="Repeatable content pillar for recommendations."),
    cadence: Optional[str] = typer.Option(None, "--cadence", help="Desired posting cadence."),
    metric: Optional[list[str]] = typer.Option(None, "--metric", help="Repeatable success metric."),
    strategy_note: Optional[str] = typer.Option(None, "--strategy-note", help="Current strategy note for agent behavior."),
    constraint: Optional[list[str]] = typer.Option(None, "--constraint", help="Repeatable safety/product constraint."),
    reviewed_by: Optional[str] = typer.Option(None, "--reviewed-by", help="Person who reviewed/agreed to this goal."),
    change_note: Optional[str] = typer.Option(None, "--change-note", help="Audit note for this version."),
) -> None:
    """Create or update the active local user/agent goal artifact."""
    connection = connect_db(db)
    initialize_db(connection)
    goal = upsert_active_user_goal(
        connection,
        title=title,
        goal_statement=statement,
        target_audience=target_audience,
        content_pillars=pillar or [],
        desired_cadence=cadence,
        success_metrics=metric or [],
        strategy_notes=strategy_note,
        constraints=constraint or [],
        reviewed_by=reviewed_by,
        change_note=change_note,
    )
    versions = list_user_goal_versions(connection, goal.id)
    typer.echo(f"Saved active user goal #{goal.id} ({goal.title}) version {versions[-1].version_number}.")
    typer.echo("This goal is advisory and local-first; it does not mutate posts, approvals, schedules, or publish state.")
    typer.echo("No Discord, R2, or Meta network calls were made.")


@goals_app.command("show")
def goals_show(db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path.")) -> None:
    """Show the active user/agent goal artifact."""
    connection = connect_db(db)
    initialize_db(connection)
    typer.echo(render_user_goal(get_active_user_goal(connection)))


@auto_app.command("enable")
def auto_enable(
    trust_mode: str = typer.Option("draft_and_schedule", "--trust-mode", help="manual, draft_only, draft_and_schedule, or full."),
    weekly_cap: int = typer.Option(..., "--weekly-cap", min=0, help="Maximum autonomous drafts per rolling 7-day window."),
    weekly_llm_cost_usd_cap: Optional[float] = typer.Option(None, "--weekly-llm-cost-usd-cap", help="Optional rolling 7-day LLM spend cap."),
    escalate_on: list[str] = typer.Option([], "--escalate-on", help="Comma-separated or repeated escalation triggers."),
    max_concurrent: Optional[int] = typer.Option(None, "--max-concurrent", min=1, help="Optional cap on in-flight autonomous drafts."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Optional config path for kill-switch defaults."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Enable autonomous drafting with explicit caps and escalation triggers."""
    if trust_mode.strip().lower() != "manual":
        settings = load_caption_generator_settings(env_file)
        if not settings.api_key:
            raise typer.BadParameter(
                "POST_RELAY_ANTHROPIC_API_KEY, ANTHROPIC_API_KEY, POST_RELAY_ANTHROPIC_AUTH_TOKEN, or ANTHROPIC_AUTH_TOKEN is required before enabling autonomous mode.",
                param_hint="--env-file",
            )
    connection = connect_db(db)
    initialize_db(connection)
    loaded_config = _load_config_or_default(config_path)
    try:
        saved = enable_autonomous_mode(
            connection,
            trust_mode=trust_mode,
            weekly_cap=weekly_cap,
            weekly_llm_cost_usd_cap=weekly_llm_cost_usd_cap,
            escalation_triggers=escalate_on,
            max_concurrent=max_concurrent,
        )
    except AutonomousModeError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo("Autonomous mode active.")
    typer.echo(render_autonomous_status(connection, config=saved, app_config=loaded_config))


@auto_app.command("status")
def auto_status(
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Optional config path for kill-switch defaults."),
    now: Optional[str] = typer.Option(None, "--now", help="Optional ISO timestamp for deterministic status windows."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Show the current autonomous-mode configuration and recent usage."""
    connection = connect_db(db)
    initialize_db(connection)
    typer.echo(render_autonomous_status(connection, config=get_autonomous_config(connection), app_config=_load_config_or_default(config_path), now=now))


@auto_app.command("disable")
def auto_disable(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Disable autonomous mode without mutating in-flight drafts."""
    connection = connect_db(db)
    initialize_db(connection)
    saved = disable_autonomous_mode(connection)
    typer.echo("Autonomous mode disabled.")
    typer.echo(f"Trust mode: {saved.trust_mode}")


@auto_app.command("tick")
def auto_tick(
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Optional config path for autonomous defaults."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    now: Optional[str] = typer.Option(None, "--now", help="Optional ISO timestamp for deterministic testing."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Run one autonomous drafting cycle with no publish execution."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        result = run_autonomous_tick(
            connection,
            app_config=_load_config_or_default(config_path),
            env_file=env_file,
            now=now,
        )
    except AutonomousModeError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(result.to_text())


@auto_app.command("digest")
def auto_digest(
    since: str = typer.Option("7d", "--since", help="Rolling digest window such as 7d or 24h."),
    now: Optional[str] = typer.Option(None, "--now", help="Optional ISO timestamp for deterministic testing."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Render a readable summary of recent autonomous actions."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        typer.echo(render_autonomous_digest(connection, since=since, now=now))
    except AutonomousModeError as error:
        raise typer.BadParameter(str(error), param_hint="--since") from error


@auto_app.command("override")
def auto_override(
    decision_id: int = typer.Option(..., "--decision-id", help="Autonomous decision id to mark as human-overridden."),
    reason: str = typer.Option(..., "--reason", help="Reason the human overrode this decision."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Record a human override note against one autonomous decision."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        decision = override_autonomous_decision(connection, decision_id, reason=reason)
    except AutonomousModeError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(f"Marked autonomous decision #{decision.id} as human-overridden.")


@goals_app.command("agent-brief")
def goals_agent_brief(db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path.")) -> None:
    """Render a compact active-goal brief for future agent recommendations."""
    connection = connect_db(db)
    initialize_db(connection)
    typer.echo(render_user_goal_agent_brief(connection))


@recommendations_app.command("signals")
def recommendations_signals(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Summarize local recommendation signal coverage without side effects."""
    connection = connect_db(db)
    initialize_db(connection)
    typer.echo(render_signal_baseline(connection))


@recommendations_app.command("candidates")
def recommendations_candidates(
    limit: int = typer.Option(10, "--limit", min=1, help="Maximum number of candidate groups to rank."),
    include_used: bool = typer.Option(False, "--include-used", help="Show previously used media for audit or intentional reuse."),
    user_key: str = typer.Option("default", "--user-key", help="User/account memory scope for media awareness."),
    config: Optional[Path] = typer.Option(None, "--config", help="Optional config file; honors vision.enabled when provided."),
    no_vision: bool = typer.Option(False, "--no-vision", help="Ignore stored vision scores for this ranking run."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Rank candidate groups using deterministic local advisory signals."""
    connection = connect_db(db)
    initialize_db(connection)
    vision_enabled = not no_vision
    if config is not None:
        vision_enabled = vision_enabled and load_config(config).vision.enabled
    typer.echo(
        render_candidate_rankings(
            connection,
            limit=limit,
            include_used=include_used,
            user_key=user_key,
            vision_enabled=vision_enabled,
        )
    )


@recommendations_app.command("retrain")
def recommendations_retrain(
    target_metric: str = typer.Option("saves_plus_shares", "--target-metric", help="Stored insight metric to learn from."),
    half_life_days: int = typer.Option(90, "--half-life-days", min=1, help="Recency decay half-life in days."),
    min_total_samples: int = typer.Option(10, "--min-total-samples", min=1, help="Minimum published posts required before learning overrides priors."),
    confidence_threshold_n: int = typer.Option(10, "--confidence-threshold-n", min=1, help="Sample size that reaches full confidence."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Retrain deterministic recommendation weights from stored local insights."""
    connection = connect_db(db)
    initialize_db(connection)
    result = retrain_recommendation_weights(
        connection,
        target_metric=target_metric,
        half_life_days=half_life_days,
        min_total_samples=min_total_samples,
        confidence_threshold_n=confidence_threshold_n,
    )
    typer.echo(render_recommendation_weight_retrain_result(result))


@recommendations_app.command("schedule")
def recommendations_schedule(
    limit: int = typer.Option(3, "--limit", min=1, help="Maximum number of schedule windows to suggest."),
    now: Optional[str] = typer.Option(None, "--now", help="ISO timestamp to anchor deterministic schedule suggestions."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Suggest schedule windows using local advisory signals without scheduling posts."""
    connection = connect_db(db)
    initialize_db(connection)
    typer.echo(render_schedule_recommendations(connection, now=now, limit=limit))


@recommendation_weights_app.command("show")
def recommendation_weights_show(
    signal: Optional[str] = typer.Option(None, "--signal", help="Optional signal filter, e.g. post_type."),
    target_metric: str = typer.Option("saves_plus_shares", "--target-metric", help="Stored target metric namespace to inspect."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Show stored learned recommendation weights."""
    connection = connect_db(db)
    initialize_db(connection)
    typer.echo(render_recommendation_weights(connection, signal=signal, target_metric=target_metric))


@recommendation_weights_app.command("override")
def recommendation_weights_override(
    signal: str = typer.Option(..., "--signal", help="Signal to override, e.g. hour_of_day."),
    bucket: str = typer.Option(..., "--bucket", help="Bucket value to override, e.g. 9."),
    weight: float = typer.Option(..., "--weight", help="Manual weight in the learned range -2.0 to 2.0."),
    note: str = typer.Option(..., "--note", help="Short operator note explaining the override."),
    overridden_by: Optional[str] = typer.Option(None, "--overridden-by", help="Operator name for audit context."),
    target_metric: str = typer.Option("saves_plus_shares", "--target-metric", help="Stored target metric namespace to override."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Persist a manual recommendation-weight override."""
    connection = connect_db(db)
    initialize_db(connection)
    record = set_recommendation_weight_override(
        connection,
        signal=signal,
        bucket=bucket,
        weight=weight,
        note=note,
        overridden_by=overridden_by,
        target_metric=target_metric,
    )
    typer.echo(
        f"Stored recommendation weight override: {record.signal} {record.bucket} = {record.weight:.2f} "
        f"(confidence {record.confidence:.2f}, n={record.sample_size})"
    )
    typer.echo(NO_MUTATION_STATEMENT)


@recommendation_weights_app.command("clear-override")
def recommendation_weights_clear_override(
    signal: str = typer.Option(..., "--signal", help="Signal whose override should be cleared."),
    bucket: str = typer.Option(..., "--bucket", help="Bucket value whose override should be cleared."),
    target_metric: str = typer.Option("saves_plus_shares", "--target-metric", help="Stored target metric namespace to clear."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Clear a manual recommendation-weight override and restore computed weight rows."""
    connection = connect_db(db)
    initialize_db(connection)
    cleared = clear_recommendation_weight_override(
        connection,
        signal=signal,
        bucket=bucket,
        target_metric=target_metric,
    )
    if cleared:
        typer.echo(f"Cleared recommendation weight override for {signal} {bucket}.")
    else:
        typer.echo(f"No recommendation weight override was stored for {signal} {bucket}.")
    typer.echo(NO_MUTATION_STATEMENT)



@recommendations_app.command("caption-feedback")
def recommendations_caption_feedback(
    post_id: int = typer.Option(..., "--post-id", help="Post id to attach qualitative caption feedback to."),
    sentiment: str = typer.Option(..., "--sentiment", help="Short sentiment label, e.g. positive or needs_work."),
    signal: str = typer.Option(..., "--signal", help="Short feedback signal label, e.g. hook_first or too_generic."),
    note: str = typer.Option(..., "--note", help="Short human feedback note."),
    reviewed_by: Optional[str] = typer.Option(None, "--reviewed-by", help="Reviewer name or handle."),
    db_path: Path = typer.Option(Path("data/post_relay.sqlite"), "--db", help="SQLite database path."),
):
    """Record lightweight qualitative caption feedback for future advisory recommendations."""
    connection = connect_db(db_path)
    initialize_db(connection)
    try:
        result = record_caption_feedback(
            connection,
            post_id=post_id,
            sentiment=sentiment,
            signal=signal,
            note=note,
            reviewed_by=reviewed_by,
        )
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(render_caption_feedback_result(result))

@recommendations_app.command("caption-style")
def recommendations_caption_style(
    post_id: Optional[int] = typer.Option(None, "--post-id", "--draft-id", help="Optional post id to compare against local caption feedback."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Advise caption style from local approvals, revisions, and published feedback without rewriting copy."""
    connection = connect_db(db)
    initialize_db(connection)
    typer.echo(render_caption_style_recommendations(connection, post_id=post_id))


@db_app.command("init")
def db_init(db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path.")) -> None:
    """Initialize the SQLite database."""
    connection = connect_db(db)
    initialize_db(connection)
    typer.echo(f"Initialized database at {db}")


@index_app.command("scan")
def index_scan(
    config: Path = typer.Option(..., "--config", help="Path to photo_sources.yaml."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Scan configured photo sources and persist discovered media."""
    loaded_config = load_config(config)
    connection = connect_db(db)
    initialize_db(connection)
    result = index_photo_sources(connection, loaded_config)
    source_plural = "" if result.source_count == 1 else "s"
    typer.echo(
        f"Indexed {result.scanned_count} photos from {result.source_count} source{source_plural}."
    )
    photo_plural = "" if result.enriched_count == 1 else "s"
    typer.echo(f"Enriched local metadata for {result.enriched_count} photo{photo_plural}.")
    typer.echo("No network calls were made.")


@library_app.command("stats")
def library_stats(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Print basic library statistics."""
    connection = connect_db(db)
    initialize_db(connection)
    stats = get_library_stats(connection)
    typer.echo(f"Total photos: {stats.total_photos}")
    if stats.by_source:
        typer.echo("By source:")
        for source_name, count in stats.by_source.items():
            typer.echo(f"  {source_name}: {count}")
    if stats.by_year:
        typer.echo("By year:")
        for year, count in stats.by_year.items():
            year_label: Optional[int | str] = year if year is not None else "unknown"
            typer.echo(f"  {year_label}: {count}")


@lightroom_catalogs_app.command("list")
def lightroom_catalogs_list() -> None:
    """Discover Lightroom Classic catalogs in common local folders."""
    catalogs = detect_lightroom_catalogs()
    if not catalogs:
        typer.echo("No Lightroom catalogs found.")
        return
    for catalog in catalogs:
        schema_text = f" (schema {catalog.schema_version})" if catalog.schema_version else ""
        typer.echo(f"{catalog.path.as_posix()}{schema_text}")


@tunnel_app.command("start")
def tunnel_start(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path used for the tunnel lockfile."),
    port: Optional[int] = typer.Option(None, "--port", help="Optional localhost port for the media server."),
    provider: Optional[str] = typer.Option(None, "--provider", help="Optional tunnel provider override: cloudflared or ngrok."),
) -> None:
    """Launch a local media server and cloudflared tunnel."""
    try:
        session = start_tunnel_session(db_path=db, requested_port=port, provider=provider)
    except ActiveTunnelSessionError as error:
        raise typer.BadParameter(str(error)) from error
    except TunnelStartError as error:
        typer.echo(str(error))
        raise typer.Exit(code=4) from error
    typer.echo(f"Tunnel active: {session.public_url_prefix}")
    typer.echo(f"Media server: http://127.0.0.1:{session.port}")


@tunnel_app.command("status")
def tunnel_status(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path used for the tunnel lockfile."),
) -> None:
    """Show active tunnel session status."""
    typer.echo(tunnel_status_text(db_path=db))


@tunnel_app.command("stop")
def tunnel_stop(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path used for the tunnel lockfile."),
) -> None:
    """Stop the active local tunnel session."""
    if stop_tunnel_session(db_path=db):
        typer.echo("Tunnel stopped.")
        return
    typer.echo("No active tunnel session.")


@tunnel_app.command("smoke")
def tunnel_smoke(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id to bind and fetch through the tunnel."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path used for the tunnel session."),
    port: Optional[int] = typer.Option(None, "--port", help="Optional localhost port for the media server."),
    provider: Optional[str] = typer.Option(None, "--provider", help="Optional tunnel provider override: cloudflared or ngrok."),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON artifact path for smoke evidence."),
) -> None:
    """Start a real tunnel session, fetch one signed media URL, and render AC6.1 evidence."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        report = run_tunnel_smoke_for_draft(
            connection,
            draft_id,
            db_path=db,
            provider=provider,
            requested_port=port,
        )
    except (TunnelStartError, ActiveTunnelSessionError, TunnelSessionNotFound, PublishDraftNotFound) as error:
        raise typer.BadParameter(str(error)) from error
    except URLError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(report.to_text())
    if json_out is not None:
        artifact_path = write_tunnel_smoke_report(report, json_out)
        typer.echo(f"Smoke JSON written to {artifact_path.as_posix()}")


@tunnel_app.command("smoke-audit")
def tunnel_smoke_audit(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id to bind and fetch through the tunnel."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path used for the tunnel session."),
    port: Optional[int] = typer.Option(None, "--port", help="Optional localhost port for the media server."),
    provider: Optional[str] = typer.Option(None, "--provider", help="Optional tunnel provider override: cloudflared or ngrok."),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON artifact path for smoke audit evidence."),
) -> None:
    """Audit PRD 6 tunnel smoke prerequisites and emit a structured PASS/FAIL artifact."""
    connection = connect_db(db)
    initialize_db(connection)
    report: TunnelSmokeAuditReport
    try:
        smoke_report = run_tunnel_smoke_for_draft(
            connection,
            draft_id,
            db_path=db,
            provider=provider,
            requested_port=port,
        )
        report = TunnelSmokeAuditReport(draft_id=draft_id, smoke_report=smoke_report, failures=())
    except TunnelSmokeFetchError as error:
        report = TunnelSmokeAuditReport(draft_id=draft_id, smoke_report=error.smoke_report, failures=(str(error),))
    except (TunnelStartError, ActiveTunnelSessionError, TunnelSessionNotFound, PublishDraftNotFound, URLError) as error:
        report = TunnelSmokeAuditReport(draft_id=draft_id, smoke_report=None, failures=(str(error),))
    typer.echo(report.to_text())
    if json_out is not None:
        artifact_path = write_tunnel_smoke_audit_report(report, json_out)
        typer.echo(f"Smoke audit JSON written to {artifact_path.as_posix()}")
    if report.ac6_1_status != "PASS":
        raise typer.Exit(code=2)


@destinations_app.command("test")
def destinations_test(
    destinations: list[str] = typer.Option(
        list(DEFAULT_DESTINATIONS),
        "--destinations",
        help="Comma-separated or repeated destination names.",
    ),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
) -> None:
    """Validate configured destination credentials with read-only calls."""
    try:
        report = test_destination_credentials(destinations=normalize_destinations(destinations), env_file=env_file)
    except DestinationConfigError as error:
        raise typer.BadParameter(str(error), param_hint="--destinations") from error
    typer.echo(report.to_text())


@publish_app.command("destinations")
def publish_destinations(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Ready-to-publish post id (legacy --draft-id alias)."),
    from_tunnel: bool = typer.Option(False, "--from-tunnel", help="Use active tunnel URLs for Meta/Threads destinations."),
    from_staged_r2: bool = typer.Option(False, "--from-staged-r2", help="Use uploaded staged R2 URLs for Meta/Threads destinations."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and R2 staging config path."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    execute: bool = typer.Option(False, "--execute", help="Actually publish to all enabled destinations."),
    now: Optional[str] = typer.Option(None, "--now", help="Override current time for deterministic schedule enforcement checks."),
) -> None:
    """Preflight or publish to every enabled destination for a post."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        if not execute:
            plan = build_multi_destination_plan(
                connection,
                draft_id,
                db_path=db,
                config_path=config_path,
                env_file=env_file,
                from_tunnel=from_tunnel,
                from_staged_r2=from_staged_r2,
            )
            typer.echo(plan.to_text())
            return
        result = execute_multi_destination_publish(
            connection,
            draft_id,
            db_path=db,
            config_path=config_path,
            env_file=env_file,
            from_tunnel=from_tunnel,
            from_staged_r2=from_staged_r2,
            now=now,
        )
    except (
        DestinationConfigError,
        DraftNotReadyForImagePublish,
        PublishDraftNotFound,
        PublishValidationError,
        R2StagingConfigError,
        ScheduledPublishNotReady,
        UnsupportedPublishDraft,
    ) as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(result.to_text())


@publish_app.command("status")
def publish_status(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Show the latest recorded publish attempt per destination."""
    connection = connect_db(db)
    initialize_db(connection)
    typer.echo(render_publish_attempt_status(connection, draft_id))


@lightroom_app.command("connect")
def lightroom_connect(
    catalog: Path = typer.Option(..., "--catalog", help="Absolute path to a Lightroom Classic .lrcat file."),
    collection: str = typer.Option(..., "--collection", help="Collection name to sync into Post Relay."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Optional config path for Lightroom safety defaults."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Connect a Lightroom catalog/collection pair and perform the first sync."""
    loaded_config = _load_config_or_default(config_path)
    connection = connect_db(db)
    initialize_db(connection)
    try:
        record, result = connect_lightroom_catalog(
            connection,
            catalog_path=catalog,
            collection_name=collection,
            allow_locked_catalog_read=loaded_config.lightroom.allow_locked_catalog_read,
        )
    except LightroomCatalogLocked as error:
        typer.echo(str(error))
        raise typer.Exit(code=2) from error
    except (LightroomCatalogNotFound, LightroomCollectionNotFound, UnsupportedLightroomCatalog) as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(
        f"Connected Lightroom catalog {record.catalog_path} to collection {record.collection_name} as connection #{record.id}."
    )
    typer.echo(result.to_text())


@lightroom_app.command("sync")
def lightroom_sync(
    connection_id: Optional[int] = typer.Option(None, "--connection-id", help="Optional single Lightroom connection id to sync."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Optional config path for Lightroom safety defaults."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Sync active Lightroom connections into the local Post Relay index."""
    loaded_config = _load_config_or_default(config_path)
    connection = connect_db(db)
    initialize_db(connection)
    try:
        results = sync_lightroom_connections(
            connection,
            connection_id=connection_id,
            allow_locked_catalog_read=loaded_config.lightroom.allow_locked_catalog_read,
        )
    except LightroomCatalogLocked as error:
        typer.echo(str(error))
        raise typer.Exit(code=2) from error
    except (LightroomCatalogNotFound, LightroomCollectionNotFound, UnsupportedLightroomCatalog) as error:
        raise typer.BadParameter(str(error)) from error
    if not results:
        typer.echo("No active Lightroom connections to sync.")
        return
    for result in results:
        typer.echo(result.to_text())


@lightroom_app.command("status")
def lightroom_status(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Show connected Lightroom catalog status."""
    connection = connect_db(db)
    initialize_db(connection)
    typer.echo(render_lightroom_status(connection))


@lightroom_app.command("disconnect")
def lightroom_disconnect(
    connection_id: int = typer.Option(..., "--connection-id", help="Lightroom connection id to disconnect."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Disconnect a Lightroom catalog/collection pair without deleting indexed media."""
    connection = connect_db(db)
    initialize_db(connection)
    disconnect_lightroom_connection(connection, connection_id)
    typer.echo(f"Disconnected Lightroom connection #{connection_id}.")


@lightroom_app.command("watch")
def lightroom_watch(
    interval: Optional[int] = typer.Option(None, "--interval", help="Polling interval in seconds; defaults to config value."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Optional config path for Lightroom watch defaults."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Poll active Lightroom connections while the catalog is safe to read."""
    loaded_config = _load_config_or_default(config_path)
    connection = connect_db(db)
    initialize_db(connection)
    watch_interval = interval or loaded_config.lightroom.watch_interval_seconds
    try:
        watch_lightroom_connections(
            connection,
            interval_seconds=watch_interval,
            allow_locked_catalog_read=loaded_config.lightroom.allow_locked_catalog_read,
        )
    except KeyboardInterrupt:
        typer.echo("Stopped Lightroom watch.")
    except LightroomCatalogLocked as error:
        typer.echo(str(error))
        raise typer.Exit(code=2) from error


@lightroom_app.command("install-plugin")
def lightroom_install_plugin(
    modules_dir: Optional[Path] = typer.Option(None, "--modules-dir", help="Optional Lightroom Modules directory override."),
) -> None:
    """Install the Lightroom Publish Service plugin bundle."""
    errors = validate_lightroom_plugin_bundle()
    if errors:
        raise typer.BadParameter("; ".join(errors))
    installed_path = install_lightroom_plugin(modules_dir=modules_dir)
    typer.echo(f"Installed Lightroom plugin to {installed_path.as_posix()}")
    typer.echo("Restart Lightroom, then add the Post Relay Publish Service in the Publish Services panel.")


@lightroom_app.command("validate-plugin")
def lightroom_validate_plugin(
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON artifact path for plugin validation evidence."),
) -> None:
    """Validate the checked-in Lightroom plugin bundle before install."""
    report = build_lightroom_plugin_validation_report()
    typer.echo(report.to_text())
    if json_out is not None:
        artifact_path = write_lightroom_plugin_validation_report(report, json_out)
        typer.echo(f"Plugin validation JSON written to {artifact_path.as_posix()}")
    if not report.ok:
        raise typer.Exit(code=2)


@lightroom_app.command("runtime-audit")
def lightroom_runtime_audit(
    platform: str = typer.Option(..., "--platform", help="Target Lightroom runtime platform: macos or windows."),
    modules_dir: Optional[Path] = typer.Option(None, "--modules-dir", help="Optional Lightroom Modules directory override."),
    attestation_file: Optional[Path] = typer.Option(None, "--attestation-file", help="Optional JSON attestation file from manual Lightroom runtime validation."),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON artifact path for Lightroom runtime evidence."),
) -> None:
    """Audit Lightroom runtime validation for macOS or Windows without mutating the plugin install."""
    try:
        normalized_platform = normalize_lightroom_runtime_platform(platform)
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    attestation_payload = None
    if attestation_file is not None:
        try:
            attestation_payload = load_lightroom_runtime_attestation(attestation_file)
        except ValueError as error:
            raise typer.BadParameter(str(error)) from error
    report = build_lightroom_runtime_validation_report(
        platform=normalized_platform,
        modules_dir=modules_dir,
        attestation_payload=attestation_payload,
        attestation_source_path=attestation_file,
    )
    typer.echo(report.to_text())
    if json_out is not None:
        artifact_path = write_lightroom_runtime_validation_report(report, json_out)
        typer.echo(f"Lightroom runtime JSON written to {artifact_path.as_posix()}")
    if not report.ok:
        raise typer.Exit(code=2)


@lightroom_app.command("runtime-attestation-template")
def lightroom_runtime_attestation_template(
    platform: str = typer.Option(..., "--platform", help="Target runtime attestation platform: macos or windows."),
    modules_dir: Optional[Path] = typer.Option(None, "--modules-dir", help="Optional Lightroom Modules directory override."),
    output: Optional[Path] = typer.Option(None, "--output", help="Optional output file for the attestation template JSON."),
) -> None:
    """Generate a JSON template for manual Lightroom runtime attestation capture."""
    try:
        template = build_lightroom_runtime_attestation_template(platform=platform, modules_dir=modules_dir)
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    if output is None:
        typer.echo(json.dumps(template, indent=2))
        return
    written = write_lightroom_runtime_attestation_template(template, output)
    typer.echo(f"Lightroom runtime attestation template written to {written.as_posix()}")


@lightroom_app.command("uninstall-plugin")
def lightroom_uninstall_plugin(
    modules_dir: Optional[Path] = typer.Option(None, "--modules-dir", help="Optional Lightroom Modules directory override."),
) -> None:
    """Remove the Lightroom Publish Service plugin bundle."""
    removed = uninstall_lightroom_plugin(modules_dir=modules_dir)
    if removed:
        typer.echo("Removed Lightroom plugin bundle.")
    else:
        typer.echo("Lightroom plugin bundle was not installed.")


@daemon_app.command("api-key")
def daemon_api_key(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Show or create the daemon API key used by the Lightroom plugin."""
    typer.echo(generate_or_load_api_key(db_path=db))


@daemon_app.command("start")
def daemon_start(
    port: int = typer.Option(DEFAULT_DAEMON_PORT, "--port", help="Daemon port."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Start the local Lightroom ingest daemon in the background."""
    try:
        pid = start_daemon_process(db_path=db, port=port)
    except RuntimeError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(f"Daemon running with pid {pid} on http://127.0.0.1:{port}")


@daemon_app.command("stop")
def daemon_stop(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Stop the local Lightroom ingest daemon."""
    if stop_daemon_process(db_path=db):
        typer.echo("Daemon stopped.")
        return
    typer.echo("Daemon was not running.")


@daemon_app.command("status")
def daemon_status(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Show current daemon status."""
    typer.echo(daemon_status_text(db_path=db))


@hosted_app.command("print-config")
def hosted_print_config(
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
) -> None:
    """Render the hosted runtime configuration summary with secrets redacted."""
    settings = load_hosted_runtime_settings(env_file=env_file)
    typer.echo(render_hosted_runtime_settings(settings))


@hosted_app.command("serve")
def hosted_serve(
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    db: Optional[Path] = typer.Option(None, "--db", help="Optional hosted runtime database override."),
    host: Optional[str] = typer.Option(None, "--host", help="Optional bind host override."),
    port: Optional[int] = typer.Option(None, "--port", help="Optional bind port override."),
) -> None:
    """Launch the hosted SaaS-shell FastAPI runtime."""
    settings = load_hosted_runtime_settings(env_file=env_file)
    overrides: dict[str, object] = {}
    if db is not None:
        overrides["db_path"] = db
    if host is not None:
        overrides["host"] = host
    if port is not None:
        overrides["port"] = port
    if overrides:
        settings = replace(settings, **overrides)
    typer.echo(f"Serving hosted API on http://{settings.host}:{settings.port}")
    serve_hosted_api_from_settings(settings)


@hosted_app.command("doctor")
def hosted_doctor(
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
) -> None:
    """Validate hosted runtime bootstrap dependencies and readiness."""
    settings = load_hosted_runtime_settings(env_file=env_file)
    report = build_hosted_service_health_from_settings(settings)
    typer.echo(render_hosted_service_health_report(report))


@hosted_app.command("meta-kms-audit")
def hosted_meta_kms_audit(
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON artifact path for PRD 11 KMS evidence."),
) -> None:
    """Audit the hosted Meta token KMS/rotation foundation and optionally write a structured artifact."""
    try:
        settings = load_hosted_runtime_settings(env_file=env_file)
        report = build_hosted_meta_kms_audit_report(settings)
    except HostedApiError as error:
        report = build_hosted_meta_kms_audit_error_report(failure=str(error))
    typer.echo(render_hosted_meta_kms_audit_report(report))
    if json_out is not None:
        artifact_path = write_hosted_meta_kms_audit_report(report, json_out)
        typer.echo(f"Hosted Meta KMS audit JSON written to {artifact_path.as_posix()}")
    if report.ac11_2_status != "PASS":
        raise typer.Exit(code=2)


@hosted_app.command("bootstrap")
def hosted_bootstrap(
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
) -> None:
    """Initialize the hosted runtime database, key metadata, queue, and managed bucket foundation."""
    settings = load_hosted_runtime_settings(env_file=env_file)
    report = bootstrap_hosted_runtime_from_settings(settings)
    typer.echo(render_hosted_runtime_bootstrap_report(report))


@hosted_app.command("import-health-observations")
def hosted_import_health_observations(
    input_file: Path = typer.Option(..., "--input-file", help="JSON array or JSONL file of hosted health observations to import."),
    db: Path = typer.Option(Path("data/hosted.sqlite"), "--db", help="Hosted runtime database path."),
) -> None:
    """Import real hosted health observations from an external monitor export into the hosted runtime DB."""
    try:
        observations = _load_hosted_health_observations_import(input_file)
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    connection = connect_hosted_runtime_db(db)
    initialize_hosted_runtime_db(connection)
    source_path = input_file.expanduser().resolve().as_posix()
    source_sha256 = hashlib.sha256(input_file.read_bytes()).hexdigest()
    _record_hosted_health_observations_import(
        connection,
        observations=observations,
        source_path=source_path,
        source_sha256=source_sha256,
    )
    connection.commit()
    typer.echo(
        f"Imported {len(observations)} hosted health observations into {Path(db).expanduser().as_posix()}."
    )


@hosted_app.command("discover-cloudwatch-health")
def hosted_discover_cloudwatch_health(
    all_enabled_regions: bool = typer.Option(
        False,
        "--all-enabled-regions",
        help="Discover across every enabled AWS region in the current account instead of only explicit --region values or the default pair.",
    ),
    region: list[str] = typer.Option(
        [],
        "--region",
        help="AWS region to scan for EC2-backed CloudWatch health candidates. Repeat for multiple regions.",
    ),
    keyword: Optional[str] = typer.Option(
        None,
        "--keyword",
        help="Optional case-insensitive substring filter against EC2 instance id/name/tags.",
    ),
    namespace: str = typer.Option("AWS/EC2", "--namespace", help="CloudWatch metric namespace."),
    metric_name: str = typer.Option("StatusCheckFailed", "--metric-name", help="CloudWatch metric name."),
    window_days: int = typer.Option(30, "--window-days", min=1, help="CloudWatch lookback window in days."),
    period_seconds: int = typer.Option(300, "--period-seconds", min=60, help="CloudWatch metric period in seconds."),
    statistic: str = typer.Option("Maximum", "--statistic", help="CloudWatch statistic to query, e.g. Maximum or Average."),
    fail_when_above: float = typer.Option(0.0, "--fail-when-above", help="Mark an observation as fail when the metric value is above this threshold."),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON report path for discovered candidates."),
) -> None:
    """Discover EC2-backed CloudWatch health candidates and print ready-to-run PRD 11 SLO commands."""
    try:
        region_names = region or ["us-east-1", "us-west-2"]
        if all_enabled_regions:
            region_names = list(discover_enabled_aws_regions())
            if not region_names:
                raise HostedMonitoringError("No enabled AWS regions were discovered in the current account.")
        report = discover_cloudwatch_health_candidates(
            region_names=region_names,
            keyword=keyword,
            namespace=namespace,
            metric_name=metric_name,
            statistic=statistic,
            period_seconds=period_seconds,
            window_days=window_days,
            fail_when_above=fail_when_above,
        )
    except HostedMonitoringError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(render_cloudwatch_health_discovery_report(report))
    if json_out is not None:
        artifact_path = write_cloudwatch_health_discovery_report(report, json_out)
        typer.echo(f"CloudWatch health discovery JSON written to {artifact_path.as_posix()}")
    if report.candidate_count == 0:
        raise typer.Exit(code=2)


@hosted_app.command("monitor-source-template")
def hosted_monitor_source_template(
    discovery_file: Optional[Path] = typer.Option(
        None,
        "--discovery-file",
        help="Optional discovery JSON from `hosted discover-cloudwatch-health` to embed candidate summaries.",
    ),
    output: Optional[Path] = typer.Option(
        None,
        "--output",
        help="Optional output path for the hosted monitor-source attestation template JSON.",
    ),
) -> None:
    """Generate a JSON template for PRD 11 hosted monitor-source ownership attestation."""
    discovery_payload = None
    if discovery_file is not None:
        try:
            discovery_payload = json.loads(discovery_file.expanduser().read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise typer.BadParameter(f"Discovery file not found: {discovery_file}") from error
        except json.JSONDecodeError as error:
            raise typer.BadParameter(f"Discovery file is not valid JSON: {discovery_file}") from error
    template = build_cloudwatch_monitor_source_template(discovery_payload=discovery_payload)
    if output is None:
        typer.echo(json.dumps(template, indent=2))
        return
    written = write_cloudwatch_monitor_source_template(template, output)
    typer.echo(f"Hosted monitor source template written to {written.as_posix()}")


@hosted_app.command("export-cloudwatch-health")
def hosted_export_cloudwatch_health(
    namespace: str = typer.Option(..., "--namespace", help="CloudWatch metric namespace, e.g. AWS/EC2."),
    metric_name: str = typer.Option(..., "--metric-name", help="CloudWatch metric name, e.g. StatusCheckFailed."),
    dimension: list[str] = typer.Option(
        ...,
        "--dimension",
        help="CloudWatch metric dimension as KEY=VALUE or Name=KEY,Value=VALUE. Repeat for multiple dimensions.",
    ),
    output_file: Path = typer.Option(..., "--output-file", help="JSON file path to write importable health observations."),
    region: Optional[str] = typer.Option(None, "--region", help="Optional AWS region override."),
    window_days: int = typer.Option(30, "--window-days", min=1, help="CloudWatch lookback window in days."),
    period_seconds: int = typer.Option(300, "--period-seconds", min=60, help="CloudWatch metric period in seconds."),
    statistic: str = typer.Option("Maximum", "--statistic", help="CloudWatch statistic to query, e.g. Maximum or Average."),
    fail_when_above: float = typer.Option(0.0, "--fail-when-above", help="Mark an observation as fail when the metric value is above this threshold."),
    latency_ms: int = typer.Option(0, "--latency-ms", min=0, help="Latency value to attach to each exported observation when the metric does not carry latency."),
    detail_prefix: Optional[str] = typer.Option(None, "--detail-prefix", help="Optional prefix text for each exported observation detail."),
) -> None:
    """Export real CloudWatch metric history into the hosted health-observation JSON import format."""
    try:
        dimensions = parse_cloudwatch_dimensions(dimension)
        report = build_cloudwatch_health_export(
            namespace=namespace,
            metric_name=metric_name,
            dimensions=dimensions,
            region_name=region,
            window_days=window_days,
            period_seconds=period_seconds,
            statistic=statistic,
            fail_when_above=fail_when_above,
            latency_ms=latency_ms,
            detail_prefix=detail_prefix,
        )
    except HostedMonitoringError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(render_cloudwatch_health_export_report(report))
    artifact_path = write_cloudwatch_health_observations(report, output_file)
    typer.echo(f"CloudWatch health observations JSON written to {artifact_path.as_posix()}")


@hosted_app.command("cloudwatch-slo-audit")
def hosted_cloudwatch_slo_audit(
    namespace: str = typer.Option(..., "--namespace", help="CloudWatch metric namespace, e.g. AWS/EC2."),
    metric_name: str = typer.Option(..., "--metric-name", help="CloudWatch metric name, e.g. StatusCheckFailed."),
    dimension: list[str] = typer.Option(
        ...,
        "--dimension",
        help="CloudWatch metric dimension as KEY=VALUE or Name=KEY,Value=VALUE. Repeat for multiple dimensions.",
    ),
    output_file: Path = typer.Option(..., "--output-file", help="JSON file path to write importable health observations."),
    db: Path = typer.Option(Path("data/hosted.sqlite"), "--db", help="Hosted runtime database path."),
    region: Optional[str] = typer.Option(None, "--region", help="Optional AWS region override."),
    window_days: int = typer.Option(30, "--window-days", min=1, help="CloudWatch lookback window in days."),
    period_seconds: int = typer.Option(300, "--period-seconds", min=60, help="CloudWatch metric period in seconds."),
    statistic: str = typer.Option("Maximum", "--statistic", help="CloudWatch statistic to query, e.g. Maximum or Average."),
    fail_when_above: float = typer.Option(0.0, "--fail-when-above", help="Mark an observation as fail when the metric value is above this threshold."),
    latency_ms: int = typer.Option(0, "--latency-ms", min=0, help="Latency value to attach to each exported observation when the metric does not carry latency."),
    detail_prefix: Optional[str] = typer.Option(None, "--detail-prefix", help="Optional prefix text for each exported observation detail."),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON artifact path for PRD 11 uptime evidence."),
) -> None:
    """Export CloudWatch health datapoints, import them into the hosted DB, and run the SLO audit."""
    try:
        dimensions = parse_cloudwatch_dimensions(dimension)
        export_report = build_cloudwatch_health_export(
            namespace=namespace,
            metric_name=metric_name,
            dimensions=dimensions,
            region_name=region,
            window_days=window_days,
            period_seconds=period_seconds,
            statistic=statistic,
            fail_when_above=fail_when_above,
            latency_ms=latency_ms,
            detail_prefix=detail_prefix,
        )
    except HostedMonitoringError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(render_cloudwatch_health_export_report(export_report))
    artifact_path = write_cloudwatch_health_observations(export_report, output_file)
    typer.echo(f"CloudWatch health observations JSON written to {artifact_path.as_posix()}")

    connection = connect_hosted_runtime_db(db)
    initialize_hosted_runtime_db(connection)
    source_sha256 = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
    _record_hosted_health_observations_import(
        connection,
        observations=list(export_report.observations),
        source_path=artifact_path.expanduser().resolve().as_posix(),
        source_sha256=source_sha256,
    )
    connection.commit()
    typer.echo(
        f"Imported {len(export_report.observations)} hosted health observations into {Path(db).expanduser().as_posix()}."
    )
    report = build_hosted_slo_audit_report(db_path=db, window_days=window_days)
    typer.echo(render_hosted_slo_audit_report(report))
    if json_out is not None:
        audit_path = write_hosted_slo_audit_report(report, json_out)
        typer.echo(f"Hosted SLO audit JSON written to {audit_path.as_posix()}")
    if report.ac11_5_status != "PASS":
        raise typer.Exit(code=2)


@hosted_app.command("slo-audit")
def hosted_slo_audit(
    db: Path = typer.Option(Path("data/hosted.sqlite"), "--db", help="Hosted runtime database path."),
    window_days: int = typer.Option(30, "--window-days", min=1, help="Availability evidence window in days."),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON artifact path for PRD 11 uptime evidence."),
) -> None:
    """Audit hosted uptime/SLO observations and optionally write a structured artifact."""
    report = build_hosted_slo_audit_report(db_path=db, window_days=window_days)
    typer.echo(render_hosted_slo_audit_report(report))
    if json_out is not None:
        artifact_path = write_hosted_slo_audit_report(report, json_out)
        typer.echo(f"Hosted SLO audit JSON written to {artifact_path.as_posix()}")
    if report.ac11_5_status != "PASS":
        raise typer.Exit(code=2)


@hosted_app.command("tenant-isolation-audit")
def hosted_tenant_isolation_audit(
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    attestation_file: Optional[Path] = typer.Option(None, "--attestation-file", help="Optional external pen-test attestation file to include in the audit."),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON artifact path for PRD 11 tenant-isolation evidence."),
) -> None:
    """Audit hosted tenant isolation locally and combine it with optional external pen-test attestation."""
    extra_failures: list[str] = []
    attestation_text: Optional[str] = None
    if attestation_file is not None:
        try:
            attestation_text = attestation_file.read_text(encoding="utf-8")
        except OSError as error:
            extra_failures.append(f"Attestation file could not be read: {error}")
    try:
        settings = load_hosted_runtime_settings(env_file=env_file)
        report = build_hosted_tenant_isolation_audit_report(
            settings,
            external_attestation_text=attestation_text,
            external_attestation_source_path=attestation_file,
            extra_failures=tuple(extra_failures),
        )
    except HostedApiError as error:
        report = build_hosted_tenant_isolation_audit_error_report(failure=str(error))
    typer.echo(render_hosted_tenant_isolation_audit_report(report))
    if json_out is not None:
        artifact_path = write_hosted_tenant_isolation_audit_report(report, json_out)
        typer.echo(f"Hosted tenant isolation audit JSON written to {artifact_path.as_posix()}")
    if report.ac11_3_status != "PASS":
        raise typer.Exit(code=2)


@hosted_app.command("tenant-attestation-template")
def hosted_tenant_attestation_template(
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    output: Optional[Path] = typer.Option(None, "--output", help="Optional output path for the external tenant-attestation template."),
) -> None:
    """Generate a text template for external PRD 11 tenant-isolation attestation capture."""
    settings = load_hosted_runtime_settings(env_file=env_file)
    template = build_hosted_tenant_attestation_template(db_path=settings.db_path)
    if output is None:
        typer.echo(template)
        return
    written = write_hosted_tenant_attestation_template(template, output)
    typer.echo(f"Hosted tenant attestation template written to {written.as_posix()}")


@hosted_app.command("deployment-check")
def hosted_deployment_check(
    compose_file: Path = typer.Option(Path("docker-compose.hosted.yml"), "--compose-file", help="Hosted docker-compose path."),
) -> None:
    """Validate the checked-in hosted deployment stack manifest."""
    report = build_hosted_deployment_report(compose_file)
    typer.echo(render_hosted_deployment_report(report))


@hosted_app.command("smoke-local")
def hosted_smoke_local(
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
) -> None:
    """Run a local-safe hosted signup-to-publish smoke path with a fake publish executor."""
    settings = load_hosted_runtime_settings(env_file=env_file)
    report = run_hosted_local_smoke(settings)
    typer.echo(render_hosted_local_smoke_report(report))


@hosted_app.command("worker-once")
def hosted_worker_once(
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
) -> None:
    """Process one due hosted publish attempt using standalone worker runtime settings."""
    settings = load_hosted_runtime_settings(env_file=env_file)
    result = run_hosted_publish_worker_once_from_settings(settings)
    typer.echo(render_hosted_worker_result(result))


@hosted_app.command("worker-batch")
def hosted_worker_batch(
    max_attempts: int = typer.Option(10, "--max-attempts", min=1, help="Maximum queued publish attempts to process."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
) -> None:
    """Process a bounded batch of due hosted publish attempts using standalone worker runtime settings."""
    settings = load_hosted_runtime_settings(env_file=env_file)
    result = run_hosted_publish_worker_batch_from_settings(settings, max_attempts=max_attempts)
    typer.echo(render_hosted_worker_batch_result(result))


@hosted_app.command("worker-loop")
def hosted_worker_loop(
    max_attempts: int = typer.Option(10, "--max-attempts", min=1, help="Maximum queued publish attempts per cycle."),
    poll_interval_seconds: float = typer.Option(30.0, "--poll-interval-seconds", min=0.01, help="Seconds to sleep between worker cycles."),
    max_cycles: Optional[int] = typer.Option(None, "--max-cycles", min=1, help="Optional bounded cycle count for tests or controlled runs."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
) -> None:
    """Continuously process due hosted publish attempts using standalone worker runtime settings."""
    settings = load_hosted_runtime_settings(env_file=env_file)
    summary = run_hosted_publish_worker_loop(
        settings,
        max_attempts=max_attempts,
        poll_interval_seconds=poll_interval_seconds,
        max_cycles=max_cycles,
    )
    typer.echo(render_hosted_worker_loop_summary(summary))


@media_app.command("mark-used")
def media_mark_used(
    path: Path = typer.Option(..., "--path", help="Indexed local media path to mark as used."),
    user_key: str = typer.Option("default", "--user-key", help="User/account memory scope."),
    status: str = typer.Option("posted", "--status", help="Usage status: posted, scheduled, queued, manually_excluded, or allowed_reuse."),
    reason: Optional[str] = typer.Option(None, "--reason", help="Human note explaining why the media is used."),
    post_id: Optional[int] = typer.Option(None, "--post-id", help="Optional Post Relay post id related to this usage."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Record user-scoped memory that an indexed media item was used elsewhere."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        record = mark_media_used(
            connection,
            local_file_path=path.as_posix(),
            user_key=user_key,
            usage_status=status,
            draft_id=post_id,
            note=reason,
        )
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(render_media_usage_record(record))


@media_app.command("used-summary")
def media_used_summary(
    user_key: str = typer.Option("default", "--user-key", help="User/account memory scope."),
    post_id: Optional[int] = typer.Option(None, "--post-id", help="Optionally mark included media from this posted Post Relay post before summarizing."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Summarize user-scoped media usage memory without source-file mutation."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        summary = summarize_media_usage(connection, user_key=user_key, post_id=post_id)
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(render_media_usage_summary(summary))


@vision_app.command("setup")
def vision_setup(
    model: str = typer.Option("basic_local_v1", "--model", help="Vision model identifier to prepare."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Optional config path for vision cache defaults."),
) -> None:
    """Prepare local vision model assets."""
    loaded_config = _load_config_or_default(config_path)
    try:
        result = prepare_vision_model_assets(model_id=model, cache_dir=loaded_config.vision.model_cache_dir)
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(render_vision_setup_result(result))


@vision_app.command("status")
def vision_status(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Show local vision coverage without external side effects."""
    connection = connect_db(db)
    initialize_db(connection)
    typer.echo(render_vision_status(build_vision_status(connection)))


@vision_app.command("benchmark")
def vision_benchmark(
    model: str = typer.Option("basic_local_v1", "--model", help="Vision model identifier to benchmark."),
    sample_size: int = typer.Option(1000, "--sample-size", min=1, help="Number of photos to benchmark."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Optional config path for vision cache defaults."),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON artifact path for benchmark evidence."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Benchmark local vision indexing throughput and render AC5.2 evidence."""
    loaded_config = _load_config_or_default(config_path)
    connection = connect_db(db)
    initialize_db(connection)
    try:
        report = benchmark_vision_index(
            connection,
            model_id=model,
            cache_dir=loaded_config.vision.model_cache_dir,
            device=loaded_config.vision.device,
            sample_size=sample_size,
            near_dup_threshold=loaded_config.vision.near_dup_threshold,
        )
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(render_vision_benchmark_report(report))
    if json_out is not None:
        artifact_path = write_vision_benchmark_report(report, json_out)
        typer.echo(f"Benchmark JSON written to {artifact_path.as_posix()}")


@vision_app.command("benchmark-audit")
def vision_benchmark_audit(
    model: str = typer.Option("basic_local_v1", "--model", help="Vision model identifier to benchmark."),
    sample_size: int = typer.Option(1000, "--sample-size", min=1, help="Number of photos to benchmark when prerequisites are satisfied."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Optional config path for vision cache defaults."),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON artifact path for benchmark audit evidence."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Audit PRD 5 benchmark prerequisites and emit a structured PASS/FAIL artifact."""
    loaded_config = _load_config_or_default(config_path)
    connection = connect_db(db)
    initialize_db(connection)
    report = benchmark_vision_index_audit(
        connection,
        model_id=model,
        cache_dir=loaded_config.vision.model_cache_dir,
        device=loaded_config.vision.device,
        sample_size=sample_size,
        near_dup_threshold=loaded_config.vision.near_dup_threshold,
    )
    typer.echo(render_vision_benchmark_audit_report(report))
    if json_out is not None:
        artifact_path = write_vision_benchmark_audit_report(report, json_out)
        typer.echo(f"Benchmark audit JSON written to {artifact_path.as_posix()}")
    if report.ac5_2_status != "PASS":
        raise typer.Exit(code=2)


@vision_app.command("index")
def vision_index(
    model: str = typer.Option("basic_local_v1", "--model", help="Vision model identifier to use for indexing."),
    threshold: float = typer.Option(0.92, "--threshold", help="Near-duplicate similarity threshold."),
    photo_id: Optional[int] = typer.Option(None, "--photo-id", help="Optional single photo id to index."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Optional config path for vision cache defaults."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Compute local vision embeddings and quality scores for indexed photos."""
    loaded_config = _load_config_or_default(config_path)
    connection = connect_db(db)
    initialize_db(connection)
    try:
        result = index_vision_features(
            connection,
            model_id=model,
            cache_dir=loaded_config.vision.model_cache_dir,
            device=loaded_config.vision.device,
            photo_id=photo_id,
            force=False,
            near_dup_threshold=threshold,
        )
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(
        f"Vision index complete: processed {result.processed_count}, skipped {result.skipped_count}, missing {result.missing_count}."
    )
    for warning in result.warnings:
        typer.echo(f"Warning: {warning}")
    typer.echo(result.mutation_statement)


@vision_app.command("reindex")
def vision_reindex(
    model: str = typer.Option("basic_local_v1", "--model", help="Vision model identifier to use for indexing."),
    threshold: float = typer.Option(0.92, "--threshold", help="Near-duplicate similarity threshold."),
    photo_id: Optional[int] = typer.Option(None, "--photo-id", help="Optional single photo id to reindex."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Optional config path for vision cache defaults."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Force a local vision re-index even when source files look unchanged."""
    loaded_config = _load_config_or_default(config_path)
    connection = connect_db(db)
    initialize_db(connection)
    try:
        result = index_vision_features(
            connection,
            model_id=model,
            cache_dir=loaded_config.vision.model_cache_dir,
            device=loaded_config.vision.device,
            photo_id=photo_id,
            force=True,
            near_dup_threshold=threshold,
        )
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(
        f"Vision reindex complete: processed {result.processed_count}, skipped {result.skipped_count}, missing {result.missing_count}."
    )
    for warning in result.warnings:
        typer.echo(f"Warning: {warning}")
    typer.echo(result.mutation_statement)


@vision_app.command("dedupe")
def vision_dedupe(
    candidate_id: int = typer.Option(..., "--candidate-id", help="Candidate group id to inspect for near duplicates."),
    threshold: float = typer.Option(0.92, "--threshold", help="Near-duplicate similarity threshold."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Show near-duplicate pairs inside one candidate group."""
    connection = connect_db(db)
    initialize_db(connection)
    typer.echo(
        render_candidate_near_duplicate_report(
            build_candidate_near_duplicate_report(connection, candidate_id=candidate_id, threshold=threshold)
        )
    )


@analytics_app.command("snapshot")
def analytics_snapshot(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    actual_published_at: Optional[str] = typer.Option(
        None,
        "--actual-published-at",
        help="Actual publish timestamp to persist; defaults to current local time.",
    ),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Persist and render a local post-publish audit snapshot without network calls."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        snapshot = record_published_post_snapshot(
            connection,
            draft_id,
            actual_published_at=actual_published_at,
        )
    except PublishedPostSnapshotNotReady as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo(render_published_post_snapshot(snapshot))


@analytics_app.command("insights-plan")
def analytics_insights_plan(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Render a read-only Meta insights collection plan without network calls."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        plan = build_insights_collection_plan(connection, draft_id)
    except PublishedPostSnapshotNotReady as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    typer.echo(plan.to_text())


@analytics_app.command("feedback-summary")
def analytics_feedback_summary(
    draft_id: Optional[int] = typer.Option(None, "--post-id", "--draft-id", help="Optional post id to summarize (legacy --draft-id alias)."),
    limit: int = typer.Option(10, "--limit", help="Recent published snapshots to summarize when --post-id is omitted."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Render local-only recommendation feedback from stored snapshots and insights."""
    connection = connect_db(db)
    initialize_db(connection)
    summary = build_feedback_summary(connection, draft_id=draft_id, limit=limit)
    typer.echo(render_feedback_summary(summary))


@analytics_app.command("cadence-plan")
def analytics_cadence_plan(
    now: Optional[str] = typer.Option(None, "--now", help="Deterministic current timestamp for due-window planning."),
    instagram_account_id: Optional[str] = typer.Option(None, "--instagram-account-id", help="Instagram professional account id for weekly account analytics planning."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Render a no-network analytics cadence plan for due post/account read-only checks."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        plan = build_analytics_cadence_plan(
            connection,
            now=now,
            instagram_account_id=instagram_account_id,
            db_cli_path=db.as_posix(),
        )
    except ValueError as error:
        typer.echo(f"Invalid analytics cadence timestamp: {error}")
        raise typer.Exit(code=1) from error
    typer.echo(render_analytics_cadence_plan(plan))


@analytics_app.command("collect-due")
def analytics_collect_due(
    now: Optional[str] = typer.Option(None, "--now", help="Deterministic collection timestamp and due-window clock."),
    instagram_account_id: Optional[str] = typer.Option(None, "--instagram-account-id", help="Instagram professional account id for weekly account analytics collection."),
    metric: list[str] = typer.Option(None, "--metric", help="Insight metric to collect for due posts; repeat for multiple metrics."),
    execute: bool = typer.Option(False, "--execute", help="Actually call read-only Meta endpoints and store due analytics."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
) -> None:
    """Collect due read-only post/account analytics only when --execute is explicit."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        plan = build_analytics_cadence_plan(
            connection,
            now=now,
            instagram_account_id=instagram_account_id,
            db_cli_path=db.as_posix(),
        )
    except ValueError as error:
        typer.echo(f"Invalid analytics collection timestamp: {error}")
        raise typer.Exit(code=1) from error
    if not execute:
        typer.echo(render_due_analytics_dry_run(plan))
        return
    config = None
    try:
        config = load_meta_graph_config(env_file=env_file)
        client = MetaGraphClient(config)
        result = collect_and_store_due_analytics(
            connection,
            now=now,
            instagram_account_id=instagram_account_id,
            metrics=metric or DEFAULT_INSIGHT_METRICS,
            client=client,
        )
    except (MetaGraphConfigError, MetaGraphRequestError, PublishedPostSnapshotNotReady) as error:
        token = config.access_token if config is not None else None
        typer.echo(render_insights_fetch_error(error, token=token))
        raise typer.Exit(code=1) from error
    typer.echo(render_due_analytics_collection_result(result))


@analytics_app.command("follower-summary")
def analytics_follower_summary(
    target_followers: int = typer.Option(5000, "--target-followers", help="Follower goal for progress reporting."),
    limit: int = typer.Option(10, "--limit", help="Recent account metric snapshots to summarize."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Render local follower-growth progress from stored account metric snapshots."""
    connection = connect_db(db)
    initialize_db(connection)
    summary = build_follower_growth_summary(connection, target_followers=target_followers, limit=limit)
    typer.echo(render_follower_growth_summary(summary))


@analytics_app.command("follower-fetch")
def analytics_follower_fetch(
    instagram_account_id: Optional[str] = typer.Option(None, "--instagram-account-id", help="Instagram professional account id to inspect."),
    collected_at: Optional[str] = typer.Option(None, "--collected-at", help="Collection timestamp to persist; defaults to current local time."),
    execute: bool = typer.Option(False, "--execute", help="Actually call the read-only Meta account endpoint and store follower metrics."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
) -> None:
    """Fetch/store read-only follower metrics only when --execute is explicit."""
    connection = connect_db(db)
    initialize_db(connection)
    config = None
    if instagram_account_id is None:
        try:
            config = load_meta_graph_config(env_file=env_file)
        except MetaGraphConfigError as error:
            typer.echo(render_insights_fetch_error(error))
            raise typer.Exit(code=1) from error
        instagram_account_id = config.instagram_account_id
    if not instagram_account_id:
        typer.echo(
            "Instagram account id is required via --instagram-account-id, POST_RELAY_INSTAGRAM_ACCOUNT_ID, or INSTAGRAM_ACCOUNT_ID."
        )
        raise typer.Exit(code=1)
    plan = build_follower_growth_plan(instagram_account_id)
    if not execute:
        typer.echo(render_follower_fetch_dry_run(plan))
        return
    try:
        if config is None:
            config = load_meta_graph_config(env_file=env_file)
        client = MetaGraphClient(config)
        record = collect_and_store_follower_metrics(
            connection,
            instagram_account_id,
            client=client,
            collected_at=collected_at,
        )
    except (MetaGraphConfigError, MetaGraphRequestError) as error:
        token = config.access_token if config is not None else None
        typer.echo(render_insights_fetch_error(error, token=token))
        raise typer.Exit(code=1) from error
    typer.echo(render_follower_metric_snapshot(record))


@analytics_app.command("llm-cost-summary")
def analytics_llm_cost_summary(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Summarize local LLM caption-generation spend."""
    connection = connect_db(db)
    initialize_db(connection)
    typer.echo(render_llm_cost_summary(connection))


@analytics_app.command("llm-benchmark-report")
def analytics_llm_benchmark_report(
    benchmark_run_id: Optional[str] = typer.Option(None, "--benchmark-run-id", help="Optional benchmark run id to summarize."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Summarize stored LLM latency and repeated-prompt cache evidence."""
    connection = connect_db(db)
    initialize_db(connection)
    if benchmark_run_id:
        typer.echo(render_caption_generation_benchmark(build_caption_generation_benchmark_report(connection, benchmark_run_id=benchmark_run_id)))
        return
    typer.echo(render_caption_generation_benchmark_report(connection))


@analytics_app.command("llm-benchmark-run")
def analytics_llm_benchmark_run(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    repeats: int = typer.Option(3, "--repeats", min=1, help="Number of repeated generations to run for one prompt."),
    location_text: Optional[str] = typer.Option(None, "--location", help="Confirmed location/place text."),
    story_angle: Optional[str] = typer.Option(None, "--story-angle", help="Story or memory to center."),
    mood: Optional[str] = typer.Option(None, "--mood", help="Caption tone or mood."),
    audience_hook: Optional[str] = typer.Option(None, "--audience-hook", help="First-line audience hook."),
    include: Optional[str] = typer.Option(None, "--include", help="Details to include."),
    avoid: Optional[str] = typer.Option(None, "--avoid", help="Things to avoid."),
    model: Optional[str] = typer.Option(None, "--model", help="Model alias or exact model id."),
    style: Optional[str] = typer.Option(None, "--style", help="Optional style override for LLM captions."),
    max_chars: int = typer.Option(300, "--max-chars", help="Maximum characters per generated caption."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path for LLM configuration."),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON artifact path for benchmark evidence."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Run repeated LLM generations for one prompt and emit AC1/AC2 evidence."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        report = run_caption_generation_benchmark(
            connection,
            draft_id,
            repeats=repeats,
            location_text=location_text,
            story_angle=story_angle,
            mood=mood,
            audience_hook=audience_hook,
            include=include,
            avoid=avoid,
            model=model,
            style_override=style,
            max_chars=max_chars,
            env_file=env_file,
        )
    except CaptionGenerationCostCapError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=3) from exc
    except ValueError as error:
        raise typer.BadParameter(str(error)) from error
    typer.echo(render_caption_generation_benchmark(report))
    if json_out is not None:
        artifact_path = write_caption_generation_benchmark_report(report, json_out)
        typer.echo(f"Benchmark JSON written to {artifact_path.as_posix()}")


@analytics_app.command("llm-benchmark-audit")
def analytics_llm_benchmark_audit(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    repeats: int = typer.Option(3, "--repeats", min=1, help="Number of repeated generations to run for one prompt when prerequisites are satisfied."),
    location_text: Optional[str] = typer.Option(None, "--location", help="Confirmed location/place text."),
    story_angle: Optional[str] = typer.Option(None, "--story-angle", help="Story or memory to center."),
    mood: Optional[str] = typer.Option(None, "--mood", help="Caption tone or mood."),
    audience_hook: Optional[str] = typer.Option(None, "--audience-hook", help="First-line audience hook."),
    include: Optional[str] = typer.Option(None, "--include", help="Details to include."),
    avoid: Optional[str] = typer.Option(None, "--avoid", help="Things to avoid."),
    model: Optional[str] = typer.Option(None, "--model", help="Model alias or exact model id."),
    style: Optional[str] = typer.Option(None, "--style", help="Optional style override for LLM captions."),
    max_chars: int = typer.Option(300, "--max-chars", help="Maximum characters per generated caption."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path for LLM configuration."),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON artifact path for benchmark audit evidence."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Audit PRD 1 benchmark prerequisites and emit a structured PASS/FAIL artifact."""
    connection = connect_db(db)
    initialize_db(connection)
    report = run_caption_generation_benchmark_audit(
        connection,
        draft_id,
        repeats=repeats,
        location_text=location_text,
        story_angle=story_angle,
        mood=mood,
        audience_hook=audience_hook,
        include=include,
        avoid=avoid,
        model=model,
        style_override=style,
        max_chars=max_chars,
        env_file=env_file,
    )
    typer.echo(render_caption_generation_audit_report(report))
    if json_out is not None:
        artifact_path = write_caption_generation_audit_report(report, json_out)
        typer.echo(f"Benchmark audit JSON written to {artifact_path.as_posix()}")
    if report.ac1_status != "PASS" or report.ac2_status != "PASS":
        raise typer.Exit(code=2)


@acceptance_app.command("evidence-status")
def acceptance_evidence_status(
    artifact_root: Path = typer.Option(Path("artifacts"), "--artifact-root", help="Root directory containing captured acceptance evidence artifacts."),
) -> None:
    """Audit captured local/external acceptance evidence artifacts without mutating state."""
    report = build_acceptance_evidence_report(artifact_root)
    typer.echo(render_acceptance_evidence_report(report))


@acceptance_app.command("readiness-status")
def acceptance_readiness_status(
    project_root: Path = typer.Option(Path("."), "--project-root", help="Project root to inspect for live-proof prerequisites."),
) -> None:
    """Audit local prerequisites for capturing the remaining live/external evidence."""
    report = build_acceptance_readiness_report(project_root)
    typer.echo(render_acceptance_readiness_report(report))


@acceptance_app.command("bootstrap-local")
def acceptance_bootstrap_local(
    project_root: Path = typer.Option(Path("."), "--project-root", help="Project root where local acceptance prerequisites should be created."),
) -> None:
    """Create non-secret local files and directories needed before capturing live/external evidence."""
    report = bootstrap_acceptance_local_prerequisites(project_root)
    typer.echo(render_acceptance_bootstrap_report(report))


@acceptance_app.command("seed-local-evidence")
def acceptance_seed_local_evidence(
    project_root: Path = typer.Option(Path("."), "--project-root", help="Project root where deterministic local evidence fixtures should be created."),
    photo_count: int = typer.Option(1000, "--photo-count", min=1, help="Number of seeded local images to create for PRD 5 benchmarking."),
    image_size_px: int = typer.Option(96, "--image-size-px", min=32, help="Square pixel size for each seeded local image."),
    reel_duration_seconds: int = typer.Option(4, "--reel-duration-seconds", min=3, help="Duration for the seeded local reel fixture."),
    ffmpeg_path: str = typer.Option("ffmpeg", "--ffmpeg-path", help="ffmpeg binary used to render the seeded reel fixture."),
) -> None:
    """Create deterministic local fixture media, candidate groups, and drafts for PRD 1/5/6/8 evidence capture."""
    report = seed_acceptance_local_evidence(
        project_root,
        photo_count=photo_count,
        image_size_px=image_size_px,
        reel_duration_seconds=reel_duration_seconds,
        ffmpeg_path=ffmpeg_path,
    )
    typer.echo(render_acceptance_seed_report(report))


@acceptance_app.command("prepare-external-evidence")
def acceptance_prepare_external_evidence(
    project_root: Path = typer.Option(Path("."), "--project-root", help="Project root where external-evidence templates should be prepared."),
    artifact_root: Path = typer.Option(Path("artifacts"), "--artifact-root", help="Artifact directory where template files should be written."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path used for hosted attestation context."),
) -> None:
    """Write template artifacts for the remaining external/manual PRD evidence gaps."""
    resolved_project_root = project_root.expanduser()
    resolved_artifact_root = artifact_root.expanduser()
    if not resolved_artifact_root.is_absolute():
        resolved_artifact_root = resolved_project_root / resolved_artifact_root
    resolved_env_file = None if env_file is None else env_file.expanduser()
    if resolved_env_file is not None and not resolved_env_file.is_absolute():
        resolved_env_file = resolved_project_root / resolved_env_file

    settings = load_hosted_runtime_settings(env_file=resolved_env_file)
    tenant_template_path = write_hosted_tenant_attestation_template(
        build_hosted_tenant_attestation_template(db_path=settings.db_path),
        resolved_artifact_root / "tenant-pen-test-template.md",
    )
    macos_template_path = write_lightroom_runtime_attestation_template(
        build_lightroom_runtime_attestation_template(platform="macos"),
        resolved_artifact_root / "lightroom-attestation-macos.json",
    )
    windows_template_path = write_lightroom_runtime_attestation_template(
        build_lightroom_runtime_attestation_template(platform="windows"),
        resolved_artifact_root / "lightroom-attestation-windows.json",
    )
    discovery_artifact_path = resolved_artifact_root / "cloudwatch-health-discovery.json"
    discovery_payload = None
    if discovery_artifact_path.is_file():
        with suppress(json.JSONDecodeError):
            discovery_payload = json.loads(discovery_artifact_path.read_text(encoding="utf-8"))
    monitor_source_template_path = write_cloudwatch_monitor_source_template(
        build_cloudwatch_monitor_source_template(discovery_payload=discovery_payload),
        resolved_artifact_root / "hosted-monitor-source.json",
    )
    monitor_template_path = resolved_artifact_root / "monitor-export.template.json"
    monitor_template_path.parent.mkdir(parents=True, exist_ok=True)
    monitor_template_path.write_text(
        json.dumps(
            [
                {
                    "status": "ok",
                    "detail": "REPLACE_WITH_REAL_MONITOR_DETAIL",
                    "latency_ms": "<integer-ms>",
                    "checked_at": "YYYY-MM-DDTHH:MM:SS+00:00",
                }
            ],
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    typer.echo("Prepared external evidence templates")
    typer.echo(f"tenant_attestation: {tenant_template_path.as_posix()}")
    typer.echo(f"lightroom_macos_attestation: {macos_template_path.as_posix()}")
    typer.echo(f"lightroom_windows_attestation: {windows_template_path.as_posix()}")
    typer.echo(f"monitor_source_template: {monitor_source_template_path.as_posix()}")
    typer.echo(f"monitor_export_template: {monitor_template_path.as_posix()}")


@acceptance_app.command("next-steps")
def acceptance_next_steps(
    project_root: Path = typer.Option(Path("."), "--project-root", help="Project root to inspect for live-proof prerequisites."),
    artifact_root: Path = typer.Option(Path("artifacts"), "--artifact-root", help="Root directory containing captured acceptance evidence artifacts."),
) -> None:
    """Render a prioritized checklist for the remaining readiness and evidence gaps."""
    report = build_acceptance_next_steps_report(project_root, artifact_root)
    typer.echo(render_acceptance_next_steps_report(report))


@analytics_app.command("insights-fetch")
def analytics_insights_fetch(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    metric: list[str] = typer.Option(None, "--metric", help="Insight metric to collect; repeat for multiple metrics."),
    collected_at: Optional[str] = typer.Option(None, "--collected-at", help="Collection timestamp to persist; defaults to current local time."),
    execute: bool = typer.Option(False, "--execute", help="Actually call the read-only Meta insights endpoint and store results."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
) -> None:
    """Fetch/store read-only Meta insights only when --execute is explicit."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        plan = build_insights_collection_plan(connection, draft_id)
    except PublishedPostSnapshotNotReady as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error
    metrics = metric or plan.metrics
    if not execute:
        typer.echo(render_insights_fetch_dry_run(plan))
        return
    config = None
    try:
        config = load_meta_graph_config(env_file=env_file)
        client = MetaGraphClient(config)
        record = collect_and_store_media_insights(
            connection,
            draft_id,
            client=client,
            metrics=metrics,
            collected_at=collected_at,
        )
    except (MetaGraphConfigError, MetaGraphRequestError, PublishedPostSnapshotNotReady) as error:
        token = config.access_token if config is not None else None
        typer.echo(render_insights_fetch_error(error, token=token))
        raise typer.Exit(code=1) from error
    typer.echo(render_media_insight_snapshot(record))


@meta_app.command("oauth-login")
def meta_oauth_login(
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    redirect_uri: str = typer.Option("http://localhost:8765/callback", "--redirect-uri", help="OAuth redirect URI configured for the Meta app."),
    state: Optional[str] = typer.Option(None, "--state", help="OAuth state value. Generated automatically when omitted."),
    code: Optional[str] = typer.Option(None, "--code", help="Authorization code copied from the redirect callback URL."),
    execute: bool = typer.Option(False, "--execute", help="Exchange the authorization code for a user token."),
    update_env: bool = typer.Option(False, "--update-env", help="Save the returned user token and optional account IDs in the env file."),
    page_id: Optional[str] = typer.Option(None, "--page-id", help="Discovered Facebook Page ID to save with --update-env."),
    instagram_account_id: Optional[str] = typer.Option(None, "--instagram-account-id", help="Discovered Instagram account ID to save with --update-env."),
) -> None:
    """Guide trusted testers through Meta OAuth login while keeping tokens local."""
    try:
        config = load_meta_oauth_config(env_file=env_file)
    except MetaGraphConfigError as error:
        raise typer.BadParameter(str(error), param_hint="--env-file") from error

    resolved_state = state or secrets.token_urlsafe(24)
    login_url = build_meta_oauth_authorization_url(
        config,
        redirect_uri=redirect_uri,
        state=resolved_state,
    )
    if not execute:
        typer.echo("Meta OAuth login (dry run)")
        typer.echo(f"Authorization URL: {login_url}")
        typer.echo(f"Redirect URI: {redirect_uri}")
        typer.echo(f"State: {resolved_state}")
        typer.echo("Requested scopes: pages_show_list,pages_read_engagement,instagram_basic,instagram_content_publish")
        typer.echo("App secret: <redacted>")
        typer.echo("No network calls were made.")
        typer.echo("No env file was changed.")
        typer.echo("Publishing endpoints called: no")
        return

    if not code:
        raise typer.BadParameter("--execute requires --code from the OAuth redirect", param_hint="--code")
    if update_env and env_file is None:
        raise typer.BadParameter("--update-env requires an --env-file path", param_hint="--env-file")
    if update_env and ((page_id and not instagram_account_id) or (instagram_account_id and not page_id)):
        raise typer.BadParameter(
            "Saving account IDs requires both --page-id and --instagram-account-id",
            param_hint="--page-id/--instagram-account-id",
        )

    client = MetaGraphClient(config)
    try:
        token_result = client.exchange_oauth_authorization_code(
            code=code,
            redirect_uri=redirect_uri,
        )
        discovery_result = MetaGraphClient(
            MetaGraphConfig(
                access_token=token_result.access_token,
                page_id=page_id,
                instagram_account_id=instagram_account_id,
                app_id=config.app_id,
                app_secret=config.app_secret,
                base_url=config.base_url,
                api_version=config.api_version,
            )
        ).discover_accounts()
    except (MetaGraphConfigError, MetaGraphRequestError) as error:
        raise typer.BadParameter(str(error), param_hint="--code") from error

    env_updated = False
    if update_env:
        assert env_file is not None
        update_meta_graph_oauth_env_file(
            env_file,
            access_token=token_result.access_token,
            page_id=page_id,
            instagram_account_id=instagram_account_id,
        )
        env_updated = True

    typer.echo("Meta OAuth login completed")
    typer.echo(token_result.to_text(env_updated=env_updated))
    typer.echo(discovery_result.to_text(env_updated=env_updated))


@meta_app.command("token-extend")
def meta_token_extend(
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    execute: bool = typer.Option(False, "--execute", help="Call Meta Graph OAuth token exchange endpoint."),
    update_env: bool = typer.Option(False, "--update-env", help="Replace POST_RELAY_USER_ACCESS_TOKEN in the env file with the extended token."),
) -> None:
    """Exchange a valid short-lived Meta user token for a long-lived token."""
    try:
        config = load_meta_graph_config(env_file=env_file)
    except MetaGraphConfigError as error:
        raise typer.BadParameter(str(error), param_hint="--env-file") from error

    client = MetaGraphClient(config)
    if not execute:
        typer.echo("Meta Graph user token extension (dry run)")
        typer.echo(config.safe_summary())
        typer.echo(
            f"Endpoint: {config.base_url.rstrip('/')}/{config.api_version}/oauth/access_token"
        )
        typer.echo("Grant type: fb_exchange_token")
        typer.echo("Access token and app secret: <redacted>")
        typer.echo("No network calls were made.")
        typer.echo("No env file was changed.")
        typer.echo("Publishing endpoints called: no")
        return
    if update_env and env_file is None:
        raise typer.BadParameter("--update-env requires an --env-file path", param_hint="--env-file")
    try:
        result = client.exchange_long_lived_user_token()
    except (MetaGraphConfigError, MetaGraphRequestError) as error:
        raise typer.BadParameter(str(error), param_hint="--env-file") from error
    env_updated = False
    if update_env:
        if env_file is None:
            raise typer.BadParameter("--update-env requires an --env-file path", param_hint="--env-file")
        update_meta_graph_access_token_env_file(env_file, result.access_token)
        env_updated = True
    typer.echo(result.to_text(env_updated=env_updated))


@meta_app.command("discover-accounts")
def meta_discover_accounts(
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print sanitized planned read-only requests without calling Meta."),
    execute: bool = typer.Option(False, "--execute", help="Call read-only Meta Graph account discovery endpoints."),
    update_env: bool = typer.Option(False, "--update-env", help="Update non-secret Page and Instagram account IDs in the env file."),
    page_id: Optional[str] = typer.Option(None, "--page-id", help="Discovered Facebook Page ID to save with --update-env."),
    instagram_account_id: Optional[str] = typer.Option(None, "--instagram-account-id", help="Discovered Instagram account ID to save with --update-env."),
) -> None:
    """Discover visible Facebook Pages and linked Instagram accounts."""
    try:
        config = load_meta_graph_config(env_file=env_file)
    except MetaGraphConfigError as error:
        raise typer.BadParameter(str(error), param_hint="--env-file") from error

    client = MetaGraphClient(config)
    if dry_run or not execute:
        typer.echo("Meta Graph account discovery (dry run)")
        typer.echo(config.safe_summary())
        typer.echo("Read-only requests:")
        for url in client.discovery_dry_run_urls():
            typer.echo(f"  - {url}")
        typer.echo("No network calls were made.")
        typer.echo("No env file was changed.")
        typer.echo("Publishing endpoints called: no")
        return

    if update_env:
        if env_file is None:
            raise typer.BadParameter("--update-env requires an --env-file path", param_hint="--env-file")
        if not page_id or not instagram_account_id:
            raise typer.BadParameter(
                "--update-env requires --page-id and --instagram-account-id",
                param_hint="--page-id/--instagram-account-id",
            )
    try:
        result = client.discover_accounts()
    except MetaGraphRequestError as error:
        raise typer.BadParameter(str(error), param_hint="--env-file") from error

    env_updated = False
    if update_env:
        assert env_file is not None
        update_meta_graph_account_ids_env_file(
            env_file,
            page_id=str(page_id),
            instagram_account_id=str(instagram_account_id),
        )
        env_updated = True
    typer.echo(result.to_text(env_updated=env_updated))


@meta_app.command("validate-readonly")
def meta_validate_readonly(
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print sanitized planned read-only requests without calling Meta."),
) -> None:
    """Validate read-only Meta Graph account visibility without publishing."""
    try:
        config = load_meta_graph_config(env_file=env_file)
    except MetaGraphConfigError as error:
        raise typer.BadParameter(str(error), param_hint="--env-file") from error

    client = MetaGraphClient(config)
    if dry_run:
        typer.echo("Meta Graph read-only validation (dry run)")
        typer.echo(config.safe_summary())
        typer.echo("Read-only requests:")
        for url in client.dry_run_urls():
            typer.echo(f"  - {url}")
        typer.echo("No publishing endpoints will be called.")
        return

    try:
        result = client.validate_readonly_access()
    except MetaGraphRequestError as error:
        raise typer.BadParameter(str(error), param_hint="--env-file") from error
    typer.echo(result.to_text())


@meta_app.command("validate-image-publish")
def meta_validate_image_publish(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Ready-to-publish single-image post id (legacy --draft-id alias)."),
    image_url: Optional[str] = typer.Option(None, "--image-url", help="Public HTTPS image URL for Meta container creation."),
    from_staged_r2: bool = typer.Option(False, "--from-staged-r2", help="Resolve the publish image URL from uploaded R2 staged media records."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and R2 staging config path."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Record and print the sanitized plan without calling Meta."),
    execute: bool = typer.Option(False, "--execute", help="Actually create, poll, and publish through Meta Graph."),
    now: Optional[str] = typer.Option(None, "--now", help="Override current time for deterministic schedule enforcement checks."),
    publish_now: bool = typer.Option(False, "--publish-now", help="Explicitly bypass scheduled_for and publish immediately; use only with active-session authorization."),
) -> None:
    """Validate a controlled single-image publish after explicit publish approval."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        resolved_image_url = _resolve_single_publish_image_url(
            connection,
            draft_id,
            image_url=image_url,
            from_tunnel=False,
            from_staged_r2=from_staged_r2,
            db_path=db,
            config_path=config_path,
        )
    except (PublishDraftNotFound, UnsupportedPublishDraft, R2StagingConfigError) as error:
        raise typer.BadParameter(str(error), param_hint="--image-url/--from-staged-r2") from error
    if dry_run or not execute:
        try:
            result = prepare_single_image_publish_validation(connection, draft_id, image_url=resolved_image_url)
        except (PublishDraftNotFound, DraftNotReadyForImagePublish, UnsupportedPublishDraft) as error:
            raise typer.BadParameter(str(error), param_hint="--post-id") from error
        typer.echo(result.to_text())
        typer.echo("No Meta publishing endpoints were called.")
        return

    try:
        config = load_meta_graph_config(env_file=env_file)
    except MetaGraphConfigError as error:
        raise typer.BadParameter(str(error), param_hint="--env-file") from error

    try:
        result = execute_single_image_publish_validation(
            connection,
            draft_id,
            image_url=resolved_image_url,
            client=MetaGraphClient(config),
            now=now,
            publish_now=publish_now,
        )
    except (PublishDraftNotFound, DraftNotReadyForImagePublish, UnsupportedPublishDraft) as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    except PublishValidationError as error:
        raise typer.BadParameter(str(error), param_hint="--env-file") from error
    typer.echo(result.to_text())


@meta_app.command("validate-carousel-publish")
def meta_validate_carousel_publish(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Ready-to-publish carousel post id (legacy --draft-id alias)."),
    image_urls: Optional[list[str]] = typer.Option(
        None, "--image-url", help="Public HTTPS image URL for each carousel image, in post order."
    ),
    from_staged_r2: bool = typer.Option(False, "--from-staged-r2", help="Resolve ordered publish image URLs from uploaded R2 staged media records."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and R2 staging config path."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Record and print the sanitized plan without calling Meta."),
    execute: bool = typer.Option(False, "--execute", help="Actually create, poll, and publish through Meta Graph."),
    now: Optional[str] = typer.Option(None, "--now", help="Override current time for deterministic schedule enforcement checks."),
    publish_now: bool = typer.Option(False, "--publish-now", help="Explicitly bypass scheduled_for and publish immediately; use only with active-session authorization."),
) -> None:
    """Validate a controlled carousel publish after explicit publish approval."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        resolved_image_urls = _resolve_publish_image_urls(
            connection,
            draft_id,
            image_urls=image_urls or [],
            from_tunnel=False,
            from_staged_r2=from_staged_r2,
            db_path=db,
            config_path=config_path,
        )
    except (PublishDraftNotFound, UnsupportedPublishDraft, R2StagingConfigError) as error:
        raise typer.BadParameter(str(error), param_hint="--image-url/--from-staged-r2") from error
    if dry_run or not execute:
        try:
            result = prepare_carousel_publish_validation(connection, draft_id, image_urls=resolved_image_urls)
        except (PublishDraftNotFound, DraftNotReadyForImagePublish, UnsupportedPublishDraft) as error:
            raise typer.BadParameter(str(error), param_hint="--post-id") from error
        typer.echo(result.to_text())
        typer.echo("No Meta publishing endpoints were called.")
        return

    try:
        config = load_meta_graph_config(env_file=env_file)
    except MetaGraphConfigError as error:
        raise typer.BadParameter(str(error), param_hint="--env-file") from error

    try:
        result = execute_carousel_publish_validation(
            connection,
            draft_id,
            image_urls=resolved_image_urls,
            client=MetaGraphClient(config),
            now=now,
            publish_now=publish_now,
        )
    except (PublishDraftNotFound, DraftNotReadyForImagePublish, UnsupportedPublishDraft) as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    except PublishValidationError as error:
        raise typer.BadParameter(str(error), param_hint="--env-file") from error
    typer.echo(result.to_text())


@meta_app.command("validate-reel-publish")
def meta_validate_reel_publish(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Ready-to-publish reel post id (legacy --draft-id alias)."),
    video_url: Optional[str] = typer.Option(None, "--video-url", help="Public HTTPS video URL for Meta reel container creation."),
    from_tunnel: bool = typer.Option(False, "--from-tunnel", help="Resolve the publish video URL from the active tunnel session."),
    from_staged_r2: bool = typer.Option(False, "--from-staged-r2", help="Resolve the publish video URL from uploaded R2 staged media records."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and R2 staging config path."),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON artifact path for reel publish validation evidence."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Record and print the sanitized plan without calling Meta."),
    execute: bool = typer.Option(False, "--execute", help="Actually create, poll, and publish through Meta Graph."),
    now: Optional[str] = typer.Option(None, "--now", help="Override current time for deterministic schedule enforcement checks."),
    publish_now: bool = typer.Option(False, "--publish-now", help="Explicitly bypass scheduled_for and publish immediately; use only with active-session authorization."),
) -> None:
    """Validate a controlled reel publish after explicit publish approval."""
    connection = connect_db(db)
    initialize_db(connection)
    ephemeral_tunnel_started = _ensure_ephemeral_tunnel_session(from_tunnel=from_tunnel, db_path=db)
    try:
        try:
            resolved_video_url = _resolve_single_publish_image_url(
                connection,
                draft_id,
                image_url=video_url,
                from_tunnel=from_tunnel,
                from_staged_r2=from_staged_r2,
                db_path=db,
                config_path=config_path,
            )
        except (PublishDraftNotFound, UnsupportedPublishDraft, R2StagingConfigError, TunnelSessionNotFound) as error:
            raise typer.BadParameter(str(error), param_hint="--video-url/--from-tunnel/--from-staged-r2") from error
        source_mode = "explicit_url"
        if from_tunnel:
            source_mode = "tunnel"
        elif from_staged_r2:
            source_mode = "staged_r2"
        validation_run_id = f"reel-validate-{draft_id}-{secrets.token_hex(4)}"
        generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if dry_run or not execute:
            try:
                result = prepare_reel_publish_validation(connection, draft_id, video_url=resolved_video_url)
            except (PublishDraftNotFound, DraftNotReadyForImagePublish, UnsupportedPublishDraft) as error:
                raise typer.BadParameter(str(error), param_hint="--post-id") from error
            result = replace(
                result,
                validation_run_id=validation_run_id,
                source_mode=source_mode,
                meta_called=False,
                generated_at=generated_at,
            )
            typer.echo(result.to_text())
            typer.echo("No Meta publishing endpoints were called.")
            if json_out is not None:
                artifact_path = write_reel_publish_validation_report(result, json_out)
                typer.echo(f"Reel validation JSON written to {artifact_path.as_posix()}")
            return

        try:
            config = load_meta_graph_config(env_file=env_file)
        except MetaGraphConfigError as error:
            raise typer.BadParameter(str(error), param_hint="--env-file") from error

        try:
            result = execute_reel_publish_validation(
                connection,
                draft_id,
                video_url=resolved_video_url,
                client=MetaGraphClient(config),
                now=now,
                publish_now=publish_now,
                polling_interval_seconds=5,
                polling_max_seconds=300,
            )
        except (PublishDraftNotFound, DraftNotReadyForImagePublish, UnsupportedPublishDraft) as error:
            raise typer.BadParameter(str(error), param_hint="--post-id") from error
        except PublishValidationError as error:
            raise typer.BadParameter(str(error), param_hint="--env-file") from error
        result = replace(
            result,
            validation_run_id=validation_run_id,
            source_mode=source_mode,
            meta_called=True,
            generated_at=generated_at,
        )
        typer.echo(result.to_text())
        if json_out is not None:
            artifact_path = write_reel_publish_validation_report(result, json_out)
            typer.echo(f"Reel validation JSON written to {artifact_path.as_posix()}")
    finally:
        _cleanup_ephemeral_tunnel_session(started=ephemeral_tunnel_started, db_path=db)


@meta_app.command("reel-publish-audit")
def meta_reel_publish_audit(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Ready-to-publish reel post id (legacy --draft-id alias)."),
    video_url: Optional[str] = typer.Option(None, "--video-url", help="Public HTTPS video URL for Meta reel container creation."),
    from_tunnel: bool = typer.Option(False, "--from-tunnel", help="Resolve the publish video URL from the active tunnel session."),
    from_staged_r2: bool = typer.Option(False, "--from-staged-r2", help="Resolve the publish video URL from uploaded R2 staged media records."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and R2 staging config path."),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="Optional JSON artifact path for reel publish audit evidence."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path."),
    now: Optional[str] = typer.Option(None, "--now", help="Override current time for deterministic schedule enforcement checks."),
    publish_now: bool = typer.Option(False, "--publish-now", help="Explicitly bypass scheduled_for and publish immediately; use only with active-session authorization."),
) -> None:
    """Audit PRD 8 reel publish prerequisites and emit a structured PASS/FAIL artifact."""
    connection = connect_db(db)
    initialize_db(connection)
    failures: list[str] = []
    try:
        ephemeral_tunnel_started = _ensure_ephemeral_tunnel_session(from_tunnel=from_tunnel, db_path=db)
    except TunnelStartError as error:
        ephemeral_tunnel_started = False
        failures.append(str(error))
    try:
        source_mode = "explicit_url"
        if from_tunnel:
            source_mode = "tunnel"
        elif from_staged_r2:
            source_mode = "staged_r2"
        validation_run_id = f"reel-validate-{draft_id}-{secrets.token_hex(4)}"
        generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        resolved_video_url: Optional[str] = None
        planned_result = None
        config = None

        try:
            resolved_video_url = _resolve_single_publish_image_url(
                connection,
                draft_id,
                image_url=video_url,
                from_tunnel=from_tunnel,
                from_staged_r2=from_staged_r2,
                db_path=db,
                config_path=config_path,
            )
        except (PublishDraftNotFound, UnsupportedPublishDraft, R2StagingConfigError, TunnelSessionNotFound) as error:
            failures.append(str(error))

        try:
            config = load_meta_graph_config(env_file=env_file)
        except MetaGraphConfigError as error:
            failures.append(str(error))

        if resolved_video_url is not None:
            try:
                planned_result = prepare_reel_publish_validation(connection, draft_id, video_url=resolved_video_url)
                planned_result = replace(
                    planned_result,
                    validation_run_id=validation_run_id,
                    source_mode=source_mode,
                    meta_called=False,
                    generated_at=generated_at,
                )
            except (PublishDraftNotFound, DraftNotReadyForImagePublish, UnsupportedPublishDraft) as error:
                failures.append(str(error))

        result = planned_result
        if not failures and config is not None and resolved_video_url is not None:
            try:
                result = execute_reel_publish_validation(
                    connection,
                    draft_id,
                    video_url=resolved_video_url,
                    client=MetaGraphClient(config),
                    now=now,
                    publish_now=publish_now,
                    polling_interval_seconds=5,
                    polling_max_seconds=300,
                )
                result = replace(
                    result,
                    validation_run_id=validation_run_id,
                    source_mode=source_mode,
                    meta_called=True,
                    generated_at=generated_at,
                )
            except (PublishDraftNotFound, DraftNotReadyForImagePublish, UnsupportedPublishDraft, PublishValidationError) as error:
                failures.append(str(error))
                if planned_result is not None:
                    result = replace(
                        planned_result,
                        status="execution_failed",
                        meta_called=True,
                        status_message=str(error),
                    )

        audit_report = ReelPublishValidationAuditReport(
            draft_id=draft_id,
            validation_result=result,
            failures=tuple(failures),
        )
        typer.echo(audit_report.to_text())
        if json_out is not None:
            artifact_path = write_reel_publish_validation_audit_report(audit_report, json_out)
            typer.echo(f"Reel audit JSON written to {artifact_path.as_posix()}")
        if audit_report.ac8_3_status != "PASS":
            raise typer.Exit(code=2)
    finally:
        _cleanup_ephemeral_tunnel_session(started=ephemeral_tunnel_started, db_path=db)


@meta_app.command("final-publish-preview")
def meta_final_publish_preview(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Ready-to-publish post id (legacy --draft-id alias)."),
    from_staged_r2: bool = typer.Option(False, "--from-staged-r2", help="Resolve ordered publish image URLs from uploaded R2 staged media records."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and R2 staging config path."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Print the exact Meta-bound caption/media preview plus local-only metadata."""
    if not from_staged_r2:
        raise typer.BadParameter("Final publish preview currently requires --from-staged-r2", param_hint="--from-staged-r2")
    connection = connect_db(db)
    initialize_db(connection)
    try:
        config = load_config(config_path)
        result = build_final_publish_preview(connection, draft_id, r2_config=config.r2_staging)
    except R2StagingConfigError as error:
        raise typer.BadParameter(str(error), param_hint="--config") from error
    except (PublishDraftNotFound, UnsupportedPublishDraft) as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(result.to_text())


@meta_app.command("publish-scheduled")
def meta_publish_scheduled(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Ready-to-publish scheduled post id (legacy --draft-id alias)."),
    from_tunnel: bool = typer.Option(False, "--from-tunnel", help="Resolve ordered publish image URLs from a local tunnel session."),
    from_staged_r2: bool = typer.Option(False, "--from-staged-r2", help="Resolve ordered publish image URLs from uploaded R2 staged media records."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and R2 staging config path."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path for execute mode."),
    execute: bool = typer.Option(False, "--execute", help="Actually publish through Meta Graph after due preflight passes."),
    now: Optional[str] = typer.Option(None, "--now", help="Override current time for deterministic schedule runner checks."),
) -> None:
    """Preflight or execute a due scheduled publish using uploaded staged R2 media."""
    if from_tunnel and from_staged_r2:
        raise typer.BadParameter("Use either --from-tunnel or --from-staged-r2, not both")
    if not from_tunnel and not from_staged_r2:
        raise typer.BadParameter(
            "Scheduled publish runner currently requires --from-tunnel or --from-staged-r2",
            param_hint="--from-tunnel/--from-staged-r2",
        )
    connection = connect_db(db)
    initialize_db(connection)
    config = load_config(config_path) if config_path.exists() else PostRelayConfig()
    if from_tunnel:
        if not execute:
            try:
                result = preflight_due_scheduled_publish_from_tunnel(
                    connection,
                    draft_id,
                    db_path=db,
                    now=now,
                )
            except (ScheduledPublishNotReady, TunnelSessionNotFound) as error:
                raise typer.BadParameter(str(error), param_hint="--post-id") from error
            typer.echo(result.to_text())
            return
        try:
            meta_config = load_meta_graph_config(env_file=env_file)
        except MetaGraphConfigError as error:
            raise typer.BadParameter(str(error), param_hint="--env-file") from error
        try:
            result = execute_due_scheduled_publish_from_tunnel(
                connection,
                draft_id,
                db_path=db,
                client=MetaGraphClient(meta_config),
                now=now,
            )
        except (ScheduledPublishNotReady, TunnelStartError, ActiveTunnelSessionError) as error:
            raise typer.BadParameter(str(error), param_hint="--post-id") from error
        typer.echo(result.to_text())
        return
    try:
        config = load_config(config_path)
    except R2StagingConfigError as error:
        raise typer.BadParameter(str(error), param_hint="--config") from error
    if not execute:
        try:
            result = preflight_due_scheduled_publish(
                connection,
                draft_id,
                r2_config=config.r2_staging,
                now=now,
            )
        except ScheduledPublishNotReady as error:
            raise typer.BadParameter(str(error), param_hint="--post-id") from error
        typer.echo(result.to_text())
        return

    try:
        meta_config = load_meta_graph_config(env_file=env_file)
    except MetaGraphConfigError as error:
        raise typer.BadParameter(str(error), param_hint="--env-file") from error
    try:
        result = execute_due_scheduled_publish(
            connection,
            draft_id,
            r2_config=config.r2_staging,
            client=MetaGraphClient(meta_config),
            now=now,
        )
    except ScheduledPublishNotReady as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(result.to_text())


@meta_app.command("unattended-publish-plan")
def meta_unattended_publish_plan(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Ready-to-publish scheduled post id (legacy --draft-id alias)."),
    from_staged_r2: bool = typer.Option(False, "--from-staged-r2", help="Resolve ordered publish image URLs from uploaded R2 staged media records."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and R2 staging config path."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Private .env file path for scheduled execute mode."),
) -> None:
    """Verify a scheduled post is ready for unattended publish and print a scriptless scheduled-job command."""
    if not from_staged_r2:
        raise typer.BadParameter("Unattended publish planning currently requires --from-staged-r2", param_hint="--from-staged-r2")
    connection = connect_db(db)
    initialize_db(connection)
    try:
        config = load_config(config_path)
        result = build_scriptless_scheduled_publish_plan(
            connection,
            draft_id,
            r2_config=config.r2_staging,
            config_path=config_path,
            db_path=db,
            env_file=env_file,
        )
    except R2StagingConfigError as error:
        raise typer.BadParameter(str(error), param_hint="--config") from error
    except ScheduledPublishNotReady as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(result.to_text())


@candidates_app.command("build")
def candidates_build(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Build reviewable candidate groups from indexed photos."""
    connection = connect_db(db)
    initialize_db(connection)
    result = build_candidate_groups(connection)
    group_plural = "" if result.created_count == 1 else "s"
    typer.echo(
        f"Created {result.created_count} candidate group{group_plural} from {result.considered_photo_count} indexed photos."
    )


@candidates_app.command("list")
def candidates_list(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """List candidate groups ready for review."""
    connection = connect_db(db)
    initialize_db(connection)
    groups = list_candidate_groups(connection)
    if not groups:
        typer.echo("No candidate groups found.")
        return
    for group in groups:
        photo_plural = "" if group.photo_count == 1 else "s"
        typer.echo(
            f"#{group.id} {group.title} — {group.post_type_recommendation}, {group.photo_count} photo{photo_plural}, confidence {group.confidence:.2f}"
        )


@opportunities_app.command("check")
def opportunities_check(
    execute: bool = typer.Option(False, "--execute", help="Persist planned local opportunities."),
    now: Optional[str] = typer.Option(None, "--now", help="ISO timestamp for deterministic local checks."),
    cadence_due_after_days: int = typer.Option(3, "--cadence-due-after-days", help="Days after last scheduled/posted item before cadence is due."),
    inactivity_after_days: int = typer.Option(14, "--inactivity-after-days", help="Days threshold for no local posting history."),
    include_new_media: bool = typer.Option(True, "--include-new-media/--no-new-media", help="Include indexed candidate media checks."),
    max_new_media_candidates: int = typer.Option(5, "--max-new-media-candidates", help="Maximum undrafted candidate media opportunities to plan."),
    manual_trigger_type: Optional[str] = typer.Option(None, "--manual-trigger-type", help="Optional manual opportunity trigger type."),
    manual_trigger_key: Optional[str] = typer.Option(None, "--manual-trigger-key", help="Optional manual opportunity trigger key."),
    manual_title: Optional[str] = typer.Option(None, "--manual-title", help="Optional manual opportunity title."),
    manual_summary: Optional[str] = typer.Option(None, "--manual-summary", help="Optional manual opportunity summary."),
    manual_rationale: Optional[str] = typer.Option(None, "--manual-rationale", help="Optional manual opportunity rationale."),
    manual_suggested_next_action: Optional[str] = typer.Option(None, "--manual-suggested-next-action", help="Optional manual opportunity next action."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Run safe local opportunity trigger checks without sending DMs."""
    connection = connect_db(db)
    initialize_db(connection)
    check_now = now or datetime.now(timezone.utc).isoformat()
    try:
        if execute:
            result = execute_opportunity_checks(
                connection,
                now=check_now,
                cadence_due_after_days=cadence_due_after_days,
                inactivity_after_days=inactivity_after_days,
                include_new_media=include_new_media,
                max_new_media_candidates=max_new_media_candidates,
                manual_trigger_type=manual_trigger_type,
                manual_trigger_key=manual_trigger_key,
                manual_title=manual_title,
                manual_summary=manual_summary,
                manual_rationale=manual_rationale,
                manual_suggested_next_action=manual_suggested_next_action,
            )
        else:
            result = plan_opportunity_checks(
                connection,
                now=check_now,
                cadence_due_after_days=cadence_due_after_days,
                inactivity_after_days=inactivity_after_days,
                include_new_media=include_new_media,
                max_new_media_candidates=max_new_media_candidates,
                manual_trigger_type=manual_trigger_type,
                manual_trigger_key=manual_trigger_key,
                manual_title=manual_title,
                manual_summary=manual_summary,
                manual_rationale=manual_rationale,
                manual_suggested_next_action=manual_suggested_next_action,
            )
    except (ValueError, PostOpportunityError) as error:
        raise typer.BadParameter(str(error), param_hint="--manual-trigger-type/--now") from error
    typer.echo(result.to_text())


@opportunities_app.command("create")
def opportunities_create(
    trigger_type: str = typer.Option(..., "--trigger-type", help="Opportunity trigger type."),
    trigger_key: str = typer.Option(..., "--trigger-key", help="Stable dedupe key for the trigger."),
    title: str = typer.Option(..., "--title", help="Human-readable opportunity title."),
    summary: str = typer.Option(..., "--summary", help="Sanitized summary of the opportunity."),
    rationale: str = typer.Option(..., "--rationale", help="Why this opportunity is worth considering."),
    suggested_next_action: str = typer.Option(..., "--suggested-next-action", help="Concrete next action to offer Andrew."),
    candidate_id: Optional[int] = typer.Option(None, "--candidate-id", help="Optional candidate group to link."),
    due_at: Optional[str] = typer.Option(None, "--due-at", help="Optional due time/window."),
    expires_at: Optional[str] = typer.Option(None, "--expires-at", help="Optional expiration time/window."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Create or dedupe a local post opportunity without sending DMs."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        result = create_post_opportunity_result(
            connection,
            trigger_type=trigger_type,
            trigger_key=trigger_key,
            title=title,
            summary=summary,
            rationale=rationale,
            suggested_next_action=suggested_next_action,
            candidate_group_id=candidate_id,
            due_at=due_at,
            expires_at=expires_at,
        )
    except PostOpportunityError as error:
        raise typer.BadParameter(str(error), param_hint="--trigger-type/--trigger-key") from error
    connection.commit()
    typer.echo(result.to_text())


@opportunities_app.command("list")
def opportunities_list(
    status: Optional[str] = typer.Option(None, "--status", help="Optional opportunity status filter."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """List local post opportunities."""
    connection = connect_db(db)
    initialize_db(connection)
    opportunities = list_post_opportunities(connection, status=status)
    if not opportunities:
        typer.echo("No post opportunities found. No Discord or Meta network calls were made.")
        return
    for opportunity in opportunities:
        candidate = f", candidate #{opportunity.candidate_group_id}" if opportunity.candidate_group_id else ""
        draft = f", post #{opportunity.draft_id}" if opportunity.draft_id else ""
        typer.echo(
            f"#{opportunity.id} {opportunity.title} — {opportunity.trigger_type}, {opportunity.status}{candidate}{draft}"
        )
    typer.echo("No Discord or Meta network calls were made.")



@opportunities_app.command("proactive-setup")
def opportunities_proactive_setup(
    opportunity_id: int = typer.Option(..., "--opportunity-id", help="Opportunity id."),
    discord_channel_id: Optional[str] = typer.Option(None, "--discord-channel-id", help="Optional target Discord DM/channel id for operator notes."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Render the explicit proactive Discord suggestion setup path without sending."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        plan = build_proactive_discord_suggestion_setup_plan(
            connection,
            opportunity_id=opportunity_id,
            discord_channel_id=discord_channel_id,
        )
    except PostOpportunityError as error:
        raise typer.BadParameter(str(error), param_hint="--opportunity-id") from error
    typer.echo(render_proactive_discord_suggestion_setup_plan(plan))

@opportunities_app.command("dm-plan")
def opportunities_dm_plan(
    opportunity_id: int = typer.Option(..., "--opportunity-id", help="Opportunity id."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Render an operator-approved proactive DM plan without sending Discord."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        plan = plan_proactive_opportunity_dm(connection, opportunity_id)
    except PostOpportunityError as error:
        raise typer.BadParameter(str(error), param_hint="--opportunity-id") from error
    typer.echo(plan.to_text())


@opportunities_app.command("mark-dm-sent")
def opportunities_mark_dm_sent(
    opportunity_id: int = typer.Option(..., "--opportunity-id", help="Opportunity id."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Mark an opportunity as proactively DM-sent after an explicitly authorized send."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        opportunity = mark_post_opportunity_dm_sent(connection, opportunity_id)
    except PostOpportunityError as error:
        raise typer.BadParameter(str(error), param_hint="--opportunity-id") from error
    connection.commit()
    typer.echo(
        f"Post opportunity #{opportunity.id} marked DM sent. No Discord, R2, or Meta network calls were made."
    )


@opportunities_app.command("dismiss")
def opportunities_dismiss(
    opportunity_id: int = typer.Option(..., "--opportunity-id", help="Opportunity id."),
    reason: Optional[str] = typer.Option(None, "--reason", help="Dismissal reason."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Dismiss a local post opportunity without sending DMs."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        opportunity = dismiss_post_opportunity(connection, opportunity_id, reason=reason)
    except PostOpportunityError as error:
        raise typer.BadParameter(str(error), param_hint="--opportunity-id") from error
    connection.commit()
    typer.echo(f"Post opportunity #{opportunity.id} dismissed. No Discord or Meta network calls were made.")


@opportunities_app.command("snooze")
def opportunities_snooze(
    opportunity_id: int = typer.Option(..., "--opportunity-id", help="Opportunity id."),
    snoozed_until: str = typer.Option(..., "--until", help="When to revisit this opportunity."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Snooze a local post opportunity without sending DMs."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        opportunity = snooze_post_opportunity(connection, opportunity_id, snoozed_until=snoozed_until)
    except PostOpportunityError as error:
        raise typer.BadParameter(str(error), param_hint="--opportunity-id/--until") from error
    connection.commit()
    typer.echo(
        f"Post opportunity #{opportunity.id} snoozed until {opportunity.snoozed_until}. No Discord or Meta network calls were made."
    )


@opportunities_app.command("convert-to-draft")
def opportunities_convert_to_draft(
    opportunity_id: int = typer.Option(..., "--opportunity-id", help="Opportunity id."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Convert a candidate-linked opportunity into a local draft."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        opportunity = convert_post_opportunity_to_draft(connection, opportunity_id)
    except PostOpportunityError as error:
        raise typer.BadParameter(str(error), param_hint="--opportunity-id") from error
    connection.commit()
    typer.echo(
        f"Post opportunity #{opportunity.id} converted to post #{opportunity.draft_id}. No Discord or Meta network calls were made."
    )


@dm_app.command("intake")
def dm_intake(
    message: str = typer.Option(..., "--message", help="DM-style text from Andrew."),
    discord_channel_id: Optional[str] = typer.Option(None, "--discord-channel-id", help="Sanitized Discord DM/channel id for local thread reuse."),
    draft_id: Optional[int] = typer.Option(None, "--post-id", "--draft-id", help="Optional active post id to attach context to (legacy --draft-id alias)."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Simulate user-initiated private DM intake without calling Discord."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        result = handle_dm_intake(
            connection,
            message,
            discord_channel_id=discord_channel_id,
            draft_id=draft_id,
        )
    except DmIntakeError as error:
        raise typer.BadParameter(str(error), param_hint="--message/--post-id") from error
    typer.echo(result.to_text())


@dm_app.command("next-action")
def dm_next_action(
    draft_id: Optional[int] = typer.Option(None, "--post-id", "--draft-id", help="Optional post id to plan from (legacy --draft-id alias)."),
    discord_channel_id: Optional[str] = typer.Option(None, "--discord-channel-id", help="Optional private DM channel id to resume an active local thread."),
    target_count: int = typer.Option(5, "--target-count", help="Preferred photo-selection count when the next step is media selection."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Render the next safe private-DM operating-loop action without network calls."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        plan = build_dm_next_action_plan(
            connection,
            draft_id=draft_id,
            discord_channel_id=discord_channel_id,
            target_count=target_count,
        )
    except DmNextActionError as error:
        raise typer.BadParameter(str(error), param_hint="--post-id/--discord-channel-id") from error
    typer.echo(plan.to_text())


@discord_app.command("dm-intake-poll")
def discord_dm_intake_poll(
    after_message_id: Optional[str] = typer.Option(
        None,
        "--after-message-id",
        help="Only inspect Discord DMs after this message id. Optional for user-initiated intake.",
    ),
    draft_id: Optional[int] = typer.Option(None, "--post-id", "--draft-id", help="Optional active post id to attach context to (legacy --draft-id alias)."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Poll Andrew's private Discord DM for a natural user-initiated Post Relay message."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        config = load_discord_dm_config_from_env()
        result = poll_dm_intake_reply(
            connection,
            target_user_id=config.target_user_id,
            after_message_id=after_message_id,
            draft_id=draft_id,
            transport=DiscordRestTransport(config.bot_token, api_base_url=config.api_base_url),
        )
    except DiscordDmError as error:
        raise typer.BadParameter(str(error), param_hint="--after-message-id/--post-id") from error
    typer.echo(result.confirmation_text)


@discord_app.command("dm-selection-send")
def discord_dm_selection_send(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    target_count: int = typer.Option(..., "--target-count", help="Number of photos Andrew should select."),
    post_type: Optional[str] = typer.Option(None, "--post-type", help="Optional post type: single_image, carousel, or reel."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Send a live private Discord DM selection prompt using env-configured bot credentials."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        config = load_discord_dm_config_from_env()
        result = send_dm_selection_prompt(
            connection,
            draft_id,
            target_count=target_count,
            post_type=post_type,
            config=config,
        )
    except (DiscordDmError, DiscordSelectionDraftNotFound, InvalidDiscordSelection) as error:
        raise typer.BadParameter(str(error), param_hint="--post-id/--target-count") from error
    typer.echo(result.to_text())


@discord_app.command("dm-selection-poll")
def discord_dm_selection_poll(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    channel_id: str = typer.Option(..., "--channel-id", help="Discord DM channel id returned by dm-selection-send."),
    target_count: int = typer.Option(..., "--target-count", help="Expected selected photo count."),
    after_message_id: Optional[str] = typer.Option(None, "--after-message-id", help="Only inspect Discord replies after this message id."),
    post_type: Optional[str] = typer.Option(None, "--post-type", help="Optional post type: single_image, carousel, or reel."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Poll a private Discord DM for Andrew's selection reply and send a confirmation."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        config = load_discord_dm_config_from_env()
        result = poll_dm_selection_reply(
            connection,
            draft_id,
            channel_id=channel_id,
            target_count=target_count,
            target_user_id=config.target_user_id,
            after_message_id=after_message_id,
            post_type=post_type,
            transport=DiscordRestTransport(config.bot_token, api_base_url=config.api_base_url),
        )
    except (DiscordDmError, DiscordSelectionParseError) as error:
        raise typer.BadParameter(str(error), param_hint="--channel-id/--post-id") from error
    typer.echo(result.confirmation_text)


@discord_app.command("dm-selection-apply")
def discord_dm_selection_apply(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    message: str = typer.Option(..., "--message", help="Andrew's DM reply, e.g. 'select 3,1,5 lead 3'."),
    target_count: int = typer.Option(..., "--target-count", help="Expected selected photo count."),
    post_type: Optional[str] = typer.Option(None, "--post-type", help="Optional post type: single_image, carousel, or reel."),
    discord_channel_id: Optional[str] = typer.Option(None, "--discord-channel-id", help="Sanitized Discord DM channel id for local thread update."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Apply a private-DM selection reply locally without calling Discord or Meta."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        result = handle_dm_selection_reply(
            connection,
            draft_id,
            message,
            target_count=target_count,
            post_type=post_type,
            discord_channel_id=discord_channel_id,
        )
    except (DiscordDmError, DiscordSelectionParseError) as error:
        raise typer.BadParameter(str(error), param_hint="--message") from error
    typer.echo(result.to_text())


@discord_app.command("dm-schedule-send")
def discord_dm_schedule_send(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Approved post id (legacy --draft-id alias)."),
    now: Optional[str] = typer.Option(None, "--now", help="Override current time for deterministic local testing."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Send a live private Discord DM schedule prompt using env-configured bot credentials."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        config = load_discord_dm_config_from_env()
        result = send_dm_schedule_prompt(
            connection,
            draft_id,
            now=now,
            config=config,
            transport=DiscordRestTransport(config.bot_token, api_base_url=config.api_base_url),
        )
    except (DiscordDmError, DmSchedulingError) as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(result.to_text())


@discord_app.command("dm-schedule-poll")
def discord_dm_schedule_poll(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    channel_id: str = typer.Option(..., "--channel-id", help="Discord DM channel id returned by dm-schedule-send."),
    after_message_id: str = typer.Option(..., "--after-message-id", help="Only inspect Discord replies after this prompt message id."),
    now: Optional[str] = typer.Option(None, "--now", help="Override current time for deterministic local testing."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Poll a private Discord DM for Andrew's schedule reply and send a confirmation."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        config = load_discord_dm_config_from_env()
        result = poll_dm_schedule_reply(
            connection,
            draft_id,
            channel_id=channel_id,
            target_user_id=config.target_user_id,
            after_message_id=after_message_id,
            now=now,
            transport=DiscordRestTransport(config.bot_token, api_base_url=config.api_base_url),
        )
    except (DiscordDmError, DmSchedulingError) as error:
        raise typer.BadParameter(str(error), param_hint="--channel-id/--post-id") from error
    typer.echo(result.confirmation_text)


@discord_app.command("dm-schedule-apply")
def discord_dm_schedule_apply(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    message: str = typer.Option(..., "--message", help="Andrew's DM schedule reply."),
    now: Optional[str] = typer.Option(None, "--now", help="Override current time for deterministic local testing."),
    discord_channel_id: Optional[str] = typer.Option(None, "--discord-channel-id", help="Sanitized Discord DM channel id for local thread update."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Apply a private-DM schedule reply locally without calling Discord or Meta."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        result = handle_dm_schedule_reply(
            connection,
            draft_id,
            message,
            now=now,
            discord_channel_id=discord_channel_id,
        )
    except DmSchedulingError as error:
        raise typer.BadParameter(str(error), param_hint="--message/--post-id") from error
    typer.echo(result.to_text())


@discord_app.command("dm-publish-approval-send")
def discord_dm_publish_approval_send(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Scheduled post id (legacy --draft-id alias)."),
    now: Optional[str] = typer.Option(None, "--now", help="Override current time for deterministic local testing."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Send a live private Discord DM final publish approval prompt using env-configured bot credentials."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        config = load_discord_dm_config_from_env()
        result = send_dm_publish_approval_prompt(
            connection,
            draft_id,
            now=now,
            config=config,
            transport=DiscordRestTransport(config.bot_token, api_base_url=config.api_base_url),
        )
    except (DiscordDmError, DmSchedulingError) as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(result.to_text())


@discord_app.command("dm-publish-approval-poll")
def discord_dm_publish_approval_poll(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    channel_id: str = typer.Option(..., "--channel-id", help="Discord DM channel id returned by dm-publish-approval-send."),
    after_message_id: str = typer.Option(..., "--after-message-id", help="Only inspect Discord replies after this prompt/confirmation message id."),
    now: Optional[str] = typer.Option(None, "--now", help="Override current time for deterministic local testing."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Poll a private Discord DM for final publish approval and send a confirmation."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        config = load_discord_dm_config_from_env()
        result = poll_dm_publish_approval_reply(
            connection,
            draft_id,
            channel_id=channel_id,
            target_user_id=config.target_user_id,
            after_message_id=after_message_id,
            now=now,
            transport=DiscordRestTransport(config.bot_token, api_base_url=config.api_base_url),
        )
    except (DiscordDmError, DmSchedulingError) as error:
        raise typer.BadParameter(str(error), param_hint="--channel-id/--post-id") from error
    typer.echo(result.confirmation_text)


@discord_app.command("dm-publish-approval-apply")
def discord_dm_publish_approval_apply(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Scheduled post id (legacy --draft-id alias)."),
    message: str = typer.Option(
        ...,
        "--message",
        help="Andrew's final approval reply, e.g. 'confirm publish approval for post #1'.",
    ),
    now: Optional[str] = typer.Option(None, "--now", help="Override current time for deterministic local testing."),
    discord_channel_id: Optional[str] = typer.Option(None, "--discord-channel-id", help="Sanitized Discord DM channel id for local thread update."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Apply a private-DM final publish approval locally without calling Discord or Meta."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        result = handle_dm_publish_approval_reply(
            connection,
            draft_id,
            message,
            now=now,
            discord_channel_id=discord_channel_id,
        )
    except DmSchedulingError as error:
        raise typer.BadParameter(str(error), param_hint="--message/--post-id") from error
    typer.echo(result.to_text())


@discord_app.command("dm-guided-review-send")
def discord_dm_guided_review_send(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    location_text: Optional[str] = typer.Option(None, "--location", help="Confirmed location/place text."),
    story_angle: Optional[str] = typer.Option(None, "--story-angle", help="Story or memory to center."),
    mood: Optional[str] = typer.Option(None, "--mood", help="Caption tone or mood."),
    audience_hook: Optional[str] = typer.Option(None, "--audience-hook", help="First-line audience hook."),
    include: Optional[str] = typer.Option(None, "--include", help="Details to include."),
    avoid: Optional[str] = typer.Option(None, "--avoid", help="Things to avoid."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Send a live private Discord DM guided-review prompt using env-configured bot credentials."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        config = load_discord_dm_config_from_env()
        result = send_dm_guided_review_prompt(
            connection,
            draft_id,
            location_text=location_text,
            story_angle=story_angle,
            mood=mood,
            audience_hook=audience_hook,
            include=include,
            avoid=avoid,
            config=config,
            transport=DiscordRestTransport(config.bot_token, api_base_url=config.api_base_url),
        )
    except DiscordDmError as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(result.to_text())


@discord_app.command("dm-guided-review-poll")
def discord_dm_guided_review_poll(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    channel_id: str = typer.Option(..., "--channel-id", help="Discord DM channel id returned by dm-guided-review-send."),
    after_message_id: str = typer.Option(..., "--after-message-id", help="Only inspect Discord replies after this prompt message id."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Poll a private Discord DM for Andrew's guided-review reply and send a confirmation."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        config = load_discord_dm_config_from_env()
        result = poll_dm_guided_review_reply(
            connection,
            draft_id,
            channel_id=channel_id,
            target_user_id=config.target_user_id,
            after_message_id=after_message_id,
            transport=DiscordRestTransport(config.bot_token, api_base_url=config.api_base_url),
        )
    except DiscordDmError as error:
        raise typer.BadParameter(str(error), param_hint="--channel-id/--post-id") from error
    typer.echo(result.confirmation_text)


@discord_app.command("dm-guided-review-apply")
def discord_dm_guided_review_apply(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    message: str = typer.Option(..., "--message", help="Andrew's DM guided-review reply."),
    discord_channel_id: Optional[str] = typer.Option(None, "--discord-channel-id", help="Sanitized Discord DM channel id for local thread update."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Apply a private-DM guided-review reply locally without calling Discord or Meta."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        result = handle_dm_guided_review_reply(
            connection,
            draft_id,
            message,
            discord_channel_id=discord_channel_id,
        )
    except DmGuidedReviewError as error:
        raise typer.BadParameter(str(error), param_hint="--message/--post-id") from error
    typer.echo(result.to_text())


@drafts_app.command("create")
def drafts_create(
    candidate_id: int = typer.Option(..., "--candidate-id", help="Candidate group id."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Create an initial post record from a candidate group."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        draft = create_draft_from_candidate(connection, candidate_id)
    except CandidateNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--candidate-id") from error
    typer.echo(f"Created post #{draft.id} from candidate #{draft.candidate_group_id}; initial status is {draft.status}.")


@drafts_app.command("list")
def drafts_list(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """List post records."""
    connection = connect_db(db)
    initialize_db(connection)
    drafts = list_drafts(connection)
    if not drafts:
        typer.echo("No posts found.")
        return
    for draft in drafts:
        typer.echo(
            f"#{draft.id} candidate #{draft.candidate_group_id} — {draft.post_type}, {draft.status}"
        )


@drafts_app.command("preview")
def drafts_preview(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Print a structured local review package for a post."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        package = build_draft_review_package(connection, draft_id)
    except DraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(package.to_text())


@drafts_app.command("media-plan")
def drafts_media_plan(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    config_path: Path = typer.Option(
        Path("config/photo_sources.yaml"),
        "--config",
        help="Optional config path used to locate existing review artifacts for inline preview.",
    ),
    no_inline: bool = typer.Option(False, "--no-inline", help="Disable inline terminal image previews."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Print numbered post media for contact-sheet review instructions."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        plan = build_draft_media_plan(connection, draft_id)
    except MediaSelectionDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(plan.to_text())
    _echo_inline_preview_notes(_existing_review_artifact_paths(draft_id, config_path), no_inline=no_inline)


@drafts_app.command("media-edit")
def drafts_media_edit(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    lead: int = typer.Option(..., "--lead", help="Review media number to make lead/cover."),
    keep: Optional[str] = typer.Option(None, "--keep", help="Comma-separated review media numbers to keep."),
    remove: Optional[str] = typer.Option(None, "--remove", help="Comma-separated review media numbers to exclude."),
    post_type: Optional[str] = typer.Option(None, "--post-type", help="Optional post type: single_image, carousel, or reel."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Apply explicit keep/remove/lead media choices to a draft."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        result = apply_draft_media_selection(
            connection,
            draft_id,
            lead=lead,
            keep=_split_ints(keep),
            remove=_split_ints(remove),
            post_type=post_type,
        )
    except MediaSelectionDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    except InvalidMediaSelection as error:
        raise typer.BadParameter(str(error), param_hint="--lead/--keep/--remove") from error
    typer.echo(result.to_text())


@drafts_app.command("crop-feedback")
def drafts_crop_feedback(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    shift: Optional[list[str]] = typer.Option(None, "--shift", help="Crop anchor as REVIEW_NUMBER:A1-E5, e.g. 3:B2."),
    center: Optional[list[int]] = typer.Option(None, "--center", help="Review media number to recenter to C3; repeatable."),
    tighten: Optional[list[int]] = typer.Option(None, "--tighten", help="Review media number to make one step tighter; repeatable."),
    loosen: Optional[list[int]] = typer.Option(None, "--loosen", help="Review media number to make one step wider; repeatable."),
    ratio: Optional[list[str]] = typer.Option(None, "--ratio", help="Crop ratio as REVIEW_NUMBER:RATIO, e.g. 3:4:5 or 3:1:1."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Apply chat-style crop/center feedback to post media without network calls."""
    edits = _build_crop_feedback_edits(shift or [], center or [], tighten or [], loosen or [], ratio or [])
    connection = connect_db(db)
    initialize_db(connection)
    try:
        result = apply_draft_crop_feedback(connection, draft_id, crop_edits=edits)
    except MediaSelectionDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    except InvalidMediaSelection as error:
        raise typer.BadParameter(str(error), param_hint="--shift/--center/--tighten/--loosen/--ratio") from error
    typer.echo(result.to_text())


@drafts_app.command("review")
def drafts_review(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    web: bool = typer.Option(False, "--web", help="Launch the local browser-based crop/order review UI."),
    port: Optional[int] = typer.Option(None, "--port", help="Optional explicit localhost port for the web UI."),
    force: bool = typer.Option(False, "--force", help="Stop any existing web review session before starting a new one."),
    open_browser: bool = typer.Option(True, "--open-browser/--no-open-browser", help="Open the default browser automatically."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Optional config path for web_ui defaults."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Render the text review plan or launch the local web review UI for one post."""
    connection = connect_db(db)
    initialize_db(connection)
    if not web:
        try:
            typer.echo(build_draft_media_plan(connection, draft_id).to_text())
        except MediaSelectionDraftNotFound as error:
            raise typer.BadParameter(str(error), param_hint="--post-id") from error
        return
    if config_path.exists():
        loaded_config = load_config(config_path)
        shutdown_grace_seconds = loaded_config.web_ui.shutdown_grace_seconds
        port_range = loaded_config.web_ui.default_port_range
    else:
        shutdown_grace_seconds = 5
        port_range = (8000, 9000)
    try:
        session = start_web_review_server(
            db_path=db,
            draft_id=draft_id,
            port=port,
            force=force,
            open_browser=open_browser,
            shutdown_grace_seconds=shutdown_grace_seconds,
            port_range=port_range,
        )
    except ValueError as error:
        raise typer.BadParameter(str(error), param_hint="--web/--port/--force") from error
    typer.echo(f"Web review launched for post #{draft_id} on 127.0.0.1:{session.port}")
    typer.echo(f"URL: {session.url}")
    typer.echo("The server binds only to 127.0.0.1 and requires the session token in the URL.")
    typer.echo(NO_MUTATION_STATEMENT)


@draft_final_preview_artifact_app.command("render")
def drafts_final_preview_artifact_render(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    ratio: str = typer.Option("4:5", "--ratio", help="Locked preview ratio, e.g. 4:5 or 1:1."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and review artifact config path."),
    no_inline: bool = typer.Option(False, "--no-inline", help="Disable inline terminal image previews."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Render a local final carousel/post preview artifact without network calls."""
    from post_relay.contact_sheet_design import ratio_from_label

    config = load_config(config_path)
    connection = connect_db(db)
    initialize_db(connection)
    try:
        package = render_final_post_preview_artifact(
            connection,
            draft_id,
            config.review_artifacts,
            ffmpeg_path=config.video.ffmpeg_path,
            thumbnail_offset_seconds=config.video.thumbnail_default_offset_seconds,
            ratio=ratio_from_label(ratio),
        )
    except ValueError as error:
        raise typer.BadParameter(str(error), param_hint="--post-id/--ratio") from error
    typer.echo(package.to_text())
    _echo_inline_preview_notes([package.preview_path], no_inline=no_inline)


@web_app.command("status")
def web_status(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path used to resolve the web UI lockfile."),
) -> None:
    """Show local web review server status."""
    typer.echo(web_review_status(db_path=db))


@web_app.command("stop")
def web_stop(
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path used to resolve the web UI lockfile."),
) -> None:
    """Stop the active local web review server if one exists."""
    if stop_web_review_server(db_path=db):
        typer.echo("Stopped the active local web review session.")
    else:
        typer.echo("No local web review session is active.")
    typer.echo(NO_MUTATION_STATEMENT)


@draft_publish_exports_app.command("render")
def drafts_publish_exports_render(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    profile: str = typer.Option("feed_portrait_3x4", "--profile", help="Publish export profile."),
    landscape_treatment: str = typer.Option("clean_mat", "--landscape-treatment", help="Landscape-in-portrait treatment."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and publish export config path."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Render Instagram-optimized publish assets without mutating source media."""
    config = load_config(config_path)
    connection = connect_db(db)
    initialize_db(connection)
    try:
        package = render_publish_exports_for_draft(
            connection,
            draft_id,
            config.publish_exports,
            profile_name=profile,
            landscape_treatment=landscape_treatment,
            protected_source_roots=[source.root for source in config.photo_sources],
        )
    except PublishExportDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    except (UnsupportedPublishExportProfile, UnsupportedLandscapeTreatment, UnsafeArtifactRoot) as error:
        raise typer.BadParameter(str(error), param_hint="--profile/--landscape-treatment/--config") from error
    typer.echo(package.to_text())


@drafts_app.command("guided-package-plan")
def drafts_guided_package_plan(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    location_text: Optional[str] = typer.Option(None, "--location", help="Confirmed location/place text."),
    story_angle: Optional[str] = typer.Option(None, "--story-angle", help="Story or memory to center."),
    mood: Optional[str] = typer.Option(None, "--mood", help="Caption tone or mood."),
    audience_hook: Optional[str] = typer.Option(None, "--audience-hook", help="First-line audience hook."),
    include: Optional[str] = typer.Option(None, "--include", help="Details to include."),
    avoid: Optional[str] = typer.Option(None, "--avoid", help="Things to avoid."),
    engine: str = typer.Option("rule_based", "--engine", help="Caption engine: rule_based or llm."),
    model: Optional[str] = typer.Option(None, "--model", help="Model alias or exact model id."),
    style: Optional[str] = typer.Option(None, "--style", help="Optional style override for LLM captions."),
    max_chars: int = typer.Option(300, "--max-chars", help="Maximum characters per generated caption."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path for LLM configuration."),
    db_path: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    connection = connect_db(db_path)
    initialize_db(connection)
    try:
        package = build_guided_draft_package(
            connection,
            draft_id,
            location_text=location_text,
            story_angle=story_angle,
            mood=mood,
            audience_hook=audience_hook,
            include=include,
            avoid=avoid,
            engine=engine,
            model=model,
            style=style,
            max_chars=max_chars,
            env_file=env_file,
        )
    except CaptionGenerationCostCapError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=3) from exc
    except GuidedDraftNotFound as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(package.to_text())


@drafts_app.command("guided-package-accept")
def drafts_guided_package_accept(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    caption_index: int = typer.Option(1, "--caption-index", help="Generated caption option to accept."),
    location_text: Optional[str] = typer.Option(None, "--location", help="Confirmed location/place text."),
    story_angle: Optional[str] = typer.Option(None, "--story-angle", help="Story or memory to center."),
    mood: Optional[str] = typer.Option(None, "--mood", help="Caption tone or mood."),
    audience_hook: Optional[str] = typer.Option(None, "--audience-hook", help="First-line audience hook."),
    include: Optional[str] = typer.Option(None, "--include", help="Details to include."),
    avoid: Optional[str] = typer.Option(None, "--avoid", help="Things to avoid."),
    engine: str = typer.Option("rule_based", "--engine", help="Caption engine: rule_based or llm."),
    model: Optional[str] = typer.Option(None, "--model", help="Model alias or exact model id."),
    style: Optional[str] = typer.Option(None, "--style", help="Optional style override for LLM captions."),
    max_chars: int = typer.Option(300, "--max-chars", help="Maximum characters per generated caption."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path for LLM configuration."),
    db_path: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    connection = connect_db(db_path)
    initialize_db(connection)
    try:
        stored_package = get_guided_draft_package(connection, draft_id)
        package = (
            guided_package_from_record(stored_package)
            if stored_package is not None
            else build_guided_draft_package(
                connection,
                draft_id,
                location_text=location_text,
                story_angle=story_angle,
                mood=mood,
                audience_hook=audience_hook,
                include=include,
                avoid=avoid,
                engine=engine,
                model=model,
                style=style,
                max_chars=max_chars,
                env_file=env_file,
            )
        )
        accepted = accept_guided_draft_package(connection, package, caption_index=caption_index)
    except CaptionGenerationCostCapError as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=3) from exc
    except (GuidedDraftNotFound, InvalidGuidedDraftPackage) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(accepted.to_text())


@drafts_app.command("caption-history")
def drafts_caption_history(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Show local caption-generation audit history for a post."""
    connection = connect_db(db)
    initialize_db(connection)
    typer.echo(render_caption_generation_history(connection, draft_id))


@draft_destinations_app.command("set")
def drafts_destinations_set(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    destinations: list[str] = typer.Option(
        ...,
        "--destinations",
        help="Comma-separated or repeated destination names.",
    ),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Persist the enabled publish destinations for a draft."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        saved = set_enabled_destinations(connection, draft_id, destinations=normalize_destinations(destinations))
    except DestinationConfigError as error:
        raise typer.BadParameter(str(error), param_hint="--destinations") from error
    except PublishDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(f"Saved destinations for post #{draft_id}: {', '.join(saved)}")


@draft_destinations_app.command("show")
def drafts_destinations_show(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Show enabled publish destinations for a draft."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        enabled = resolve_enabled_destinations(connection, draft_id)
    except PublishDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(f"Enabled destinations for post #{draft_id}: {', '.join(enabled)}")


@drafts_app.command("discord-selection-plan")
def drafts_discord_selection_plan(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    target_count: int = typer.Option(..., "--target-count", help="Number of photos Andrew should select."),
    post_type: Optional[str] = typer.Option(None, "--post-type", help="Optional post type: single_image, carousel, or reel."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Print a local Discord-style X-from-Y photo selection request."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        request = build_discord_selection_request(
            connection,
            draft_id,
            target_count=target_count,
            post_type=post_type,
        )
    except DiscordSelectionDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    except InvalidDiscordSelection as error:
        raise typer.BadParameter(str(error), param_hint="--target-count/--post-type") from error
    typer.echo(request.to_text())


@drafts_app.command("discord-selection-preview")
def drafts_discord_selection_preview(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    target_count: int = typer.Option(..., "--target-count", help="Number of photos Andrew should select."),
    post_type: Optional[str] = typer.Option(None, "--post-type", help="Optional post type: single_image, carousel, or reel."),
    artifact_paths: Optional[list[Path]] = typer.Option(None, "--artifact-path", help="Optional local review artifact path, such as a contact sheet."),
    no_inline: bool = typer.Option(False, "--no-inline", help="Disable inline terminal image previews."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Print a dry-run Discord X-from-Y selection payload without sending messages."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        payload = build_discord_selection_payload(
            connection,
            draft_id,
            target_count=target_count,
            post_type=post_type,
            artifact_paths=artifact_paths or [],
        )
    except DiscordSelectionDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    except InvalidDiscordSelection as error:
        raise typer.BadParameter(str(error), param_hint="--target-count/--post-type") from error
    typer.echo(payload.to_text())
    _echo_inline_preview_notes(artifact_paths or [], no_inline=no_inline)


@drafts_app.command("discord-selection-apply")
def drafts_discord_selection_apply(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    selected: str = typer.Option(..., "--select", help="Comma-separated suggested photo numbers to keep, in Andrew's chosen order."),
    lead: int = typer.Option(..., "--lead", help="Selected suggested photo number to make lead/cover."),
    target_count: int = typer.Option(..., "--target-count", help="Expected selected photo count."),
    post_type: Optional[str] = typer.Option(None, "--post-type", help="Optional post type: single_image, carousel, or reel."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Apply a Discord-style X-from-Y photo selection locally without calling Discord."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        result = apply_discord_photo_selection(
            connection,
            draft_id,
            selected_numbers=_split_ints(selected) or [],
            lead=lead,
            target_count=target_count,
            post_type=post_type,
        )
    except DiscordSelectionDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    except InvalidDiscordSelection as error:
        raise typer.BadParameter(str(error), param_hint="--select/--lead/--target-count") from error
    typer.echo(result.to_text())


@drafts_app.command("discord-preview")
def drafts_discord_preview(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Print a dry-run Discord preview payload with ordered image paths."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        payload = build_discord_preview_payload(connection, draft_id)
    except DiscordPreviewDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(payload.to_text())


@drafts_app.command("r2-stage-plan")
def drafts_r2_stage_plan(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    from_tunnel: bool = typer.Option(False, "--from-tunnel", help="Plan signed tunnel URLs instead of R2 object URLs."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and R2 staging config path."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Print a no-network R2 staging plan for post media and review artifacts."""
    connection = connect_db(db)
    initialize_db(connection)
    if from_tunnel:
        try:
            plan = plan_tunnel_staging_for_draft(connection, draft_id, db_path=db)
        except (TunnelSessionNotFound, PublishDraftNotFound) as error:
            raise typer.BadParameter(str(error), param_hint="--post-id") from error
        typer.echo(plan.to_text())
        return
    config = load_config(config_path)
    try:
        plan = plan_r2_staging_for_draft(
            connection,
            draft_id,
            config.r2_staging,
            review_artifact_root=config.review_artifacts.root,
            publish_export_root=config.publish_exports.root,
        )
    except R2StagingDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    except (R2StagingConfigError, R2PublishExportsRequired) as error:
        raise typer.BadParameter(str(error), param_hint="--config") from error
    typer.echo(plan.to_text())


@drafts_app.command("r2-stage-upload")
def drafts_r2_stage_upload(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and R2 staging config path."),
    execute: bool = typer.Option(False, "--execute", help="Upload staged objects to R2 and record them."),
    include_review_artifacts: bool = typer.Option(False, "--include-review-artifacts", help="Also upload generated review thumbnails and contact sheet."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Upload the R2 staging plan only when --execute is provided."""
    config = load_config(config_path)
    connection = connect_db(db)
    initialize_db(connection)
    try:
        result = upload_r2_staging_for_draft(
            connection,
            draft_id,
            config.r2_staging,
            review_artifact_root=config.review_artifacts.root,
            publish_export_root=config.publish_exports.root,
            include_review_artifacts=include_review_artifacts,
            execute=execute,
        )
    except R2StagingDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    except (R2StagingConfigError, R2PublishExportsRequired, R2StagingUploadError) as error:
        raise typer.BadParameter(str(error), param_hint="--config/--execute") from error
    typer.echo(result.to_text())


@drafts_app.command("r2-cleanup")
def drafts_r2_cleanup(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and R2 staging config path."),
    execute: bool = typer.Option(False, "--execute", help="Delete recorded staged R2 objects and mark them cleaned up."),
    reason: Optional[str] = typer.Option(None, "--reason", help="Cleanup reason stored with deleted records."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Clean up only recorded Post Relay staged R2 objects."""
    config = load_config(config_path)
    connection = connect_db(db)
    initialize_db(connection)
    try:
        result = cleanup_r2_staged_objects_for_draft(
            connection,
            draft_id,
            config.r2_staging,
            execute=execute,
            reason=reason,
        )
    except (R2CleanupSafetyError, R2StagingUploadError) as error:
        raise typer.BadParameter(str(error), param_hint="--config/--execute") from error
    typer.echo(result.to_text())


@drafts_app.command("submit")
def drafts_submit(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Submit a post for content-direction review."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        draft = submit_draft_for_review(connection, draft_id)
    except (ApprovalDraftNotFound, ValueError) as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(f"Submitted post #{draft.id} for content review; status is {draft.status}.")


@drafts_app.command("approve")
def drafts_approve(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    approved_by: Optional[str] = typer.Option(None, "--approved-by", help="Approver name."),
    notes: Optional[str] = typer.Option(None, "--notes", help="Approval notes."),
    source_message_ref: Optional[str] = typer.Option(None, "--source-message-ref", help="Source message reference."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Record explicit content approval for queueing."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        approval = approve_draft_content(
            connection,
            draft_id,
            approved_by=approved_by,
            notes=notes,
            source_message_ref=source_message_ref,
        )
    except ApprovalDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    except DraftNotReadyForApproval as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(f"Approved post #{approval.draft_id} for queue with approval #{approval.id}.")


@drafts_app.command("edit")
def drafts_edit(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    caption: Optional[str] = typer.Option(None, "--caption", help="Post caption text."),
    hashtags: Optional[str] = typer.Option(None, "--hashtags", help="Comma-separated hashtags."),
    location_text: Optional[str] = typer.Option(None, "--location", help="Location text."),
    alt_text: Optional[str] = typer.Option(None, "--alt-text", help="Alt text."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Edit post content placeholders and invalidate prior approvals on material changes."""
    connection = connect_db(db)
    initialize_db(connection)
    active_before = len(list_active_approvals(connection, draft_id))
    try:
        draft = edit_draft_content(
            connection,
            draft_id,
            caption=caption,
            hashtags=_split_hashtags(hashtags),
            location_text=location_text,
            alt_text=alt_text,
        )
    except ApprovalDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    invalidated_count = active_before - len(list_active_approvals(connection, draft_id))
    message = f"Updated post #{draft.id}; status is {draft.status}."
    if invalidated_count:
        message += f" Material edit invalidated active approvals: {invalidated_count}."
    typer.echo(message)


@drafts_app.command("location-candidates")
def drafts_location_candidates(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    query: Optional[str] = typer.Option(None, "--query", help="Confirmed place query to search with Meta Pages."),
    max_candidates: int = typer.Option(5, "--max-candidates", help="Maximum Meta Page candidates to show."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Plan or clarify without calling Meta."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
    env_file: Optional[Path] = typer.Option(Path(".env"), "--env-file", help="Private .env file path for Meta read-only search."),
) -> None:
    """Suggest reviewed Meta location Page candidates without setting a tag."""
    connection = connect_db(db)
    initialize_db(connection)
    client = None
    if not dry_run and query:
        try:
            config = load_meta_graph_config(env_file=env_file)
        except MetaGraphConfigError as error:
            raise typer.BadParameter(str(error), param_hint="--env-file") from error
        client = MetaGraphClient(config)
    try:
        review = build_location_candidate_review(
            connection,
            draft_id,
            query=query,
            client=client,
            max_candidates=max_candidates,
        )
    except LocationTagDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    if not dry_run and query and client is None:
        typer.echo("No Meta network calls were made.")
    typer.echo(review.to_text())


@drafts_app.command("location-tag-set")
def drafts_location_tag_set(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    page_id: str = typer.Option(..., "--page-id", help="Resolved Facebook Page id to send as Meta location_id."),
    name: str = typer.Option(..., "--name", help="Human-readable location Page name."),
    source: str = typer.Option("pages/search", "--source", help="Resolution source/audit note."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Persist a reviewed Meta location Page id separately from freeform location text."""
    connection = connect_db(db)
    initialize_db(connection)
    active_before = len(list_active_approvals(connection, draft_id))
    try:
        tag = set_draft_location_tag(
            connection,
            draft_id,
            page_id=page_id,
            name=name,
            source=source,
        )
    except LocationTagDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    invalidated_count = active_before - len(list_active_approvals(connection, draft_id))
    typer.echo(
        f"Resolved Meta location tag for post #{tag.draft_id}: location_id={tag.page_id} ({tag.name})."
    )
    if invalidated_count:
        typer.echo(
            f"Prior approvals were invalidated: {invalidated_count}. Re-submit/reapprove before publishing with this location tag."
        )
    typer.echo("Freeform location_text remains local/review-only and was not changed.")


@drafts_app.command("location-tag-skip")
def drafts_location_tag_skip(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    reason: str = typer.Option(..., "--reason", help="Why the Meta location tag is being skipped."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Record an explicit choice to publish without a Meta location tag."""
    connection = connect_db(db)
    initialize_db(connection)
    active_before = len(list_active_approvals(connection, draft_id))
    try:
        tag = skip_draft_location_tag(connection, draft_id, reason=reason)
    except LocationTagDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    invalidated_count = active_before - len(list_active_approvals(connection, draft_id))
    typer.echo(f"Skipped Meta location tag for post #{tag.draft_id}.")
    typer.echo(f"Reason: {tag.skip_reason or '<none>'}")
    typer.echo("No location_id will be sent to Meta; the user can add a location manually after publishing.")
    if invalidated_count:
        typer.echo(
            f"Prior approvals were invalidated: {invalidated_count}. Re-submit/reapprove before publishing with this location decision."
        )


@drafts_app.command("schedule")
def drafts_schedule(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    scheduled_for: str = typer.Option(..., "--scheduled-for", help="Scheduled publish time/window."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Schedule a queue-approved post without publishing."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        draft = schedule_draft(connection, draft_id, scheduled_for=scheduled_for)
    except (SchedulingDraftNotFound, DraftNotReadyForScheduling) as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(f"Scheduled post #{draft.id} for {draft.scheduled_for}; status is {draft.status}.")
    feedback = build_scheduled_post_feedback(connection)
    if feedback.items:
        typer.echo(feedback.to_text())


@drafts_app.command("request-publish-approval")
def drafts_request_publish_approval(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Legacy no-op: final publish approval can be recorded directly for scheduled posts."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        draft = request_publish_approval(connection, draft_id)
    except (SchedulingDraftNotFound, DraftNotReadyForPublishApproval) as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(
        f"Post #{draft.id} is scheduled; no separate publish-approval request gate is required. "
        "Use `drafts approve-publish` to record final publish approval."
    )


@drafts_app.command("approve-publish")
def drafts_approve_publish(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    approved_by: Optional[str] = typer.Option(None, "--approved-by", help="Approver name."),
    notes: Optional[str] = typer.Option(None, "--notes", help="Approval notes."),
    source_message_ref: Optional[str] = typer.Option(None, "--source-message-ref", help="Source message reference."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Record final publish approval without calling any publish API."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        approval = approve_draft_for_publishing(
            connection,
            draft_id,
            approved_by=approved_by,
            notes=notes,
            source_message_ref=source_message_ref,
        )
    except (SchedulingDraftNotFound, DraftNotReadyForPublishApproval) as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(f"Approved post #{approval.draft_id} for publishing with approval #{approval.id}.")


@draft_artifacts_app.command("render")
def draft_artifacts_render(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and artifact config path."),
    stage: str = typer.Option("select", "--stage", help="Artifact stage to render: select, crop, or all."),
    no_inline: bool = typer.Option(False, "--no-inline", help="Disable inline terminal image previews."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Render local thumbnails and staged contact sheets for post review."""
    config = load_config(config_path)
    connection = connect_db(db)
    initialize_db(connection)
    try:
        package = render_review_artifacts_for_draft(
            connection,
            draft_id,
            config.review_artifacts,
            protected_source_roots=[source.root for source in config.photo_sources],
            stage=stage,
            ffmpeg_path=config.video.ffmpeg_path,
            thumbnail_offset_seconds=config.video.thumbnail_default_offset_seconds,
        )
    except ArtifactDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    except OversizedReviewArtifactSet as error:
        typer.echo(error.plan.to_text())
        return
    except UnsafeArtifactRoot as error:
        raise typer.BadParameter(str(error), param_hint="--config") from error
    except ValueError as error:
        raise typer.BadParameter(str(error), param_hint="--stage") from error
    typer.echo(package.to_text())
    _echo_inline_preview_notes([package.contact_sheet_path], no_inline=no_inline)


@drafts_app.command("reel-thumbnail")
def drafts_reel_thumbnail(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    config_path: Path = typer.Option(Path("config/photo_sources.yaml"), "--config", help="Photo source and artifact config path."),
    offset_seconds: Optional[float] = typer.Option(None, "--offset-seconds", help="Thumbnail frame offset in seconds."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Extract a local reel thumbnail without any network calls."""
    config = load_config(config_path)
    connection = connect_db(db)
    initialize_db(connection)
    try:
        video_path = _resolve_single_reel_source_path(connection, draft_id)
    except (PublishDraftNotFound, UnsupportedPublishDraft) as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error

    artifact_root = config.review_artifacts.root / f"draft-{draft_id}" / "reel_thumbs"
    artifact_root.mkdir(parents=True, exist_ok=True)
    thumbnail_path = artifact_root / f"01-{video_path.stem}.jpg"
    try:
        result = extract_reel_thumbnail(
            video_path,
            thumbnail_path,
            offset_seconds=offset_seconds if offset_seconds is not None else config.video.thumbnail_default_offset_seconds,
            ffmpeg_path=config.video.ffmpeg_path,
        )
    except (OSError, ValueError, ReelValidationError) as error:
        raise typer.BadParameter(str(error), param_hint="--offset-seconds") from error

    typer.echo("Reel Thumbnail")
    typer.echo(f"Post ID: {draft_id}")
    typer.echo(f"Video: {video_path.as_posix()}")
    typer.echo(f"Thumbnail: {result.thumbnail_path.as_posix()} ({result.width}x{result.height})")


@draft_questions_app.command("generate")
def draft_questions_generate(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """Generate lightweight missing-context questions for a post."""
    connection = connect_db(db)
    initialize_db(connection)
    try:
        questions = generate_context_questions_for_draft(connection, draft_id)
    except ContextDraftNotFound as error:
        raise typer.BadParameter(str(error), param_hint="--post-id") from error
    typer.echo(
        f"Generated {len(questions)} unresolved context questions for post #{draft_id}."
    )


@draft_questions_app.command("list")
def draft_questions_list(
    draft_id: int = typer.Option(..., "--post-id", "--draft-id", help="Post id (legacy --draft-id alias)."),
    db: Path = typer.Option(DEFAULT_DB_PATH, "--db", help="SQLite database path."),
) -> None:
    """List context questions for a post."""
    connection = connect_db(db)
    initialize_db(connection)
    questions = list_context_questions(connection, draft_id)
    if not questions:
        typer.echo("No context questions found.")
        return
    for question in questions:
        typer.echo(f"[{question.field_name}] {question.question_text} — {question.status}")


def _resolve_single_publish_image_url(
    connection,
    draft_id: int,
    *,
    image_url: Optional[str],
    from_tunnel: bool,
    from_staged_r2: bool,
    db_path: Path,
    config_path: Path,
) -> str:
    urls = _resolve_publish_image_urls(
        connection,
        draft_id,
        image_urls=[image_url] if image_url else [],
        from_tunnel=from_tunnel,
        from_staged_r2=from_staged_r2,
        db_path=db_path,
        config_path=config_path,
    )
    if len(urls) != 1:
        raise UnsupportedPublishDraft("Single-image publish validation requires exactly one image URL")
    return urls[0]


def _ensure_ephemeral_tunnel_session(*, from_tunnel: bool, db_path: Path) -> bool:
    if not from_tunnel:
        return False
    try:
        start_tunnel_session(db_path=db_path)
        return True
    except ActiveTunnelSessionError:
        return False


def _cleanup_ephemeral_tunnel_session(*, started: bool, db_path: Path) -> None:
    if not started:
        return
    with suppress(Exception):
        stop_tunnel_session(db_path=db_path)


def _load_config_or_default(config_path: Path) -> PostRelayConfig:
    if config_path.exists():
        return load_config(config_path)
    return PostRelayConfig()


def _resolve_single_reel_source_path(connection, draft_id: int) -> Path:
    draft = get_draft(connection, draft_id)
    if draft is None:
        raise PublishDraftNotFound(f"Post {draft_id} was not found")
    selected_paths = list_candidate_group_photo_paths(connection, draft.candidate_group_id)
    if len(selected_paths) != 1:
        raise UnsupportedPublishDraft("Reel thumbnail generation requires exactly one selected video")
    source_path = Path(selected_paths[0])
    row = connection.execute(
        "select media_type from photos where local_file_path = ?",
        (source_path.as_posix(),),
    ).fetchone()
    if row is None or str(row[0] or "") != "video":
        raise UnsupportedPublishDraft("Reel thumbnail generation requires a selected video file")
    return source_path


def _existing_review_artifact_paths(draft_id: int, config_path: Path) -> list[str]:
    if not config_path.exists():
        return []
    config = load_config(config_path)
    artifact_root = config.review_artifacts.root / f"draft-{draft_id}"
    ordered_paths = [
        artifact_root / "contact-sheet-select.png",
        artifact_root / "contact-sheet-crop.png",
        artifact_root / "final-post-preview.png",
    ]
    return [path.as_posix() for path in ordered_paths if path.is_file()]


def _echo_inline_preview_notes(paths: list[str | Path], *, no_inline: bool) -> None:
    for note in render_inline_file_paths(paths, no_inline=no_inline):
        typer.echo(note)


def _resolve_publish_image_urls(
    connection,
    draft_id: int,
    *,
    image_urls: list[str],
    from_tunnel: bool,
    from_staged_r2: bool,
    db_path: Path,
    config_path: Path,
) -> list[str]:
    if from_tunnel and from_staged_r2:
        raise UnsupportedPublishDraft("Use either --from-tunnel or --from-staged-r2, not both")
    if from_tunnel:
        if image_urls:
            raise UnsupportedPublishDraft("Use either --from-tunnel or explicit --image-url values, not both")
        return resolve_tunnel_publish_image_urls(connection, draft_id, db_path=db_path)
    if from_staged_r2:
        if image_urls:
            raise UnsupportedPublishDraft("Use either --from-staged-r2 or explicit --image-url values, not both")
        config = load_config(config_path)
        return resolve_staged_r2_publish_image_urls(connection, draft_id, config.r2_staging)
    if not image_urls:
        raise UnsupportedPublishDraft("Provide --image-url values or use --from-tunnel/--from-staged-r2")
    return image_urls


def _load_hosted_health_observations_import(input_file: Path) -> list[dict[str, object]]:
    try:
        raw = input_file.read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"Health observation import file could not be read: {error}") from error
    stripped = raw.strip()
    if not stripped:
        raise ValueError("Health observation import file is empty.")
    try:
        parsed = json.loads(stripped)
        items = parsed if isinstance(parsed, list) else [parsed]
    except json.JSONDecodeError:
        items = []
        for line_number, line in enumerate(raw.splitlines(), start=1):
            text = line.strip()
            if not text:
                continue
            try:
                items.append(json.loads(text))
            except json.JSONDecodeError as error:
                raise ValueError(
                    f"Health observation import line {line_number} is not valid JSON: {error}"
                ) from error
    observations: list[dict[str, object]] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Health observation #{index} must be a JSON object.")
        status = str(item.get("status") or "").strip().lower()
        if status not in {"ok", "fail"}:
            raise ValueError(f"Health observation #{index} has invalid status {status!r}; expected 'ok' or 'fail'.")
        detail = str(item.get("detail") or "").strip()
        if not detail:
            raise ValueError(f"Health observation #{index} must include a non-empty detail.")
        try:
            latency_ms = int(item.get("latency_ms"))
        except (TypeError, ValueError) as error:
            raise ValueError(f"Health observation #{index} must include integer latency_ms.") from error
        checked_at_raw = item.get("checked_at")
        checked_at = None if checked_at_raw in (None, "") else str(checked_at_raw)
        observations.append(
            {
                "status": status,
                "detail": detail,
                "latency_ms": latency_ms,
                "checked_at": checked_at,
            }
        )
    return observations


def _record_hosted_health_observations_import(
    connection,
    *,
    observations: list[dict[str, object]],
    source_path: str,
    source_sha256: str,
) -> None:
    for observation in observations:
        record_hosted_service_health_observation(
            connection,
            status=observation["status"],
            detail=observation["detail"],
            latency_ms=observation["latency_ms"],
            checked_at=observation["checked_at"],
        )
    checked_at_values = sorted(
        str(observation["checked_at"])
        for observation in observations
        if observation.get("checked_at") not in (None, "")
    )
    record_hosted_service_health_import(
        connection,
        source_path=source_path,
        source_sha256=source_sha256,
        imported_count=len(observations),
        first_checked_at=checked_at_values[0] if checked_at_values else None,
        last_checked_at=checked_at_values[-1] if checked_at_values else None,
    )


def _split_hashtags(hashtags: Optional[str]) -> Optional[list[str]]:
    if hashtags is None:
        return None
    return [tag.strip() for tag in hashtags.split(",") if tag.strip()]


def _split_ints(value: Optional[str]) -> Optional[list[int]]:
    if value is None:
        return None
    result: list[int] = []
    for raw_item in value.split(","):
        item = raw_item.strip()
        if not item:
            continue
        try:
            result.append(int(item))
        except ValueError as error:
            raise typer.BadParameter(
                f"Expected comma-separated integers, got {value!r}",
                param_hint="--keep/--remove",
            ) from error
    return result


def _build_crop_feedback_edits(
    shifts: list[str],
    centers: list[int],
    tightens: list[int],
    loosens: list[int],
    ratios: list[str],
) -> dict[int, dict]:
    edits: dict[int, dict] = {}
    for number in centers:
        edits.setdefault(number, {})["center"] = True
    for number in tightens:
        edit = edits.setdefault(number, {})
        edit["tightness_delta"] = edit.get("tightness_delta", 0) - 0.15
    for number in loosens:
        edit = edits.setdefault(number, {})
        edit["tightness_delta"] = edit.get("tightness_delta", 0) + 0.15
    for raw_shift in shifts:
        try:
            number_text, anchor = raw_shift.split(":", 1)
            number = int(number_text)
        except ValueError as error:
            raise typer.BadParameter("Expected --shift REVIEW_NUMBER:A1-E5, e.g. 3:B2", param_hint="--shift") from error
        edits.setdefault(number, {})["anchor"] = anchor
    for raw_ratio in ratios:
        parts = raw_ratio.split(":")
        if len(parts) < 2:
            raise typer.BadParameter("Expected --ratio REVIEW_NUMBER:RATIO, e.g. 3:4:5", param_hint="--ratio")
        try:
            number = int(parts[0])
        except ValueError as error:
            raise typer.BadParameter("Expected --ratio REVIEW_NUMBER:RATIO, e.g. 3:4:5", param_hint="--ratio") from error
        edits.setdefault(number, {})["ratio"] = ":".join(parts[1:])
    if not edits:
        raise typer.BadParameter("Provide at least one crop edit: --shift, --center, --tighten, --loosen, or --ratio")
    return edits


if __name__ == "__main__":
    app()

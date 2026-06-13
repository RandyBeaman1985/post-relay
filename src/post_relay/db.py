from __future__ import annotations

from dataclasses import dataclass
import sqlite3
from pathlib import Path
from typing import Any, Callable, Optional, Union
from urllib.parse import unquote, urlparse


SCHEMA_STATEMENTS = [
    """
    create table if not exists photo_sources (
        id integer primary key,
        name text not null unique,
        root text not null,
        source_type text not null,
        reliability_score real not null default 1.0,
        enabled integer not null default 1,
        created_at text not null default current_timestamp
    )
    """,
    """
    create table if not exists lightroom_connections (
        id integer primary key autoincrement,
        catalog_path text not null,
        catalog_schema_version text,
        collection_name text not null,
        collection_id_local integer,
        connected_at text not null default current_timestamp,
        last_sync_at text,
        status text not null default 'active',
        unique(catalog_path, collection_name)
    )
    """,
    """
    create table if not exists lightroom_ingest_sessions (
        id integer primary key autoincrement,
        session_id text not null unique,
        started_at text not null default current_timestamp,
        ended_at text,
        photo_count integer not null default 0,
        status text not null
    )
    """,
    """
    create table if not exists photos (
        id integer primary key,
        source_id integer,
        source_name text not null,
        local_file_path text not null unique,
        source_type text not null,
        media_type text not null default 'image',
        source_confidence real not null default 1.0,
        inferred_year integer,
        date_taken text,
        camera_model text,
        lens_model text,
        width integer,
        height integer,
        duration_ms integer,
        codec text,
        bitrate integer,
        frame_rate real,
        has_audio integer,
        perceptual_hash text,
        thumbnail_path text,
        processed_status text not null default 'processed',
        aspect_ratio text,
        lightroom_connection_id integer references lightroom_connections(id),
        lightroom_image_id_local integer,
        lightroom_last_seen_at text,
        lr_removed integer not null default 0,
        indexed_at text not null default current_timestamp,
        foreign key(source_id) references photo_sources(id)
    )
    """,
    """
    create table if not exists candidate_groups (
        id integer primary key,
        title text not null,
        theme text,
        source_name text,
        source_folder text,
        source_year integer,
        location text,
        post_type_recommendation text,
        confidence real,
        reason text,
        status text not null default 'candidate',
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        unique(source_name, source_folder)
    )
    """,
    """
    create table if not exists candidate_group_items (
        group_id integer not null,
        photo_id integer not null,
        sort_order integer not null,
        role text not null default 'support',
        include_status text not null default 'included',
        reason text,
        primary key(group_id, photo_id),
        foreign key(group_id) references candidate_groups(id),
        foreign key(photo_id) references photos(id)
    )
    """,
    """
    create table if not exists media_crops (
        id integer primary key autoincrement,
        draft_id integer not null references drafts(id),
        photo_id integer not null references photos(id),
        aspect_ratio text not null,
        x real not null,
        y real not null,
        width real not null,
        height real not null,
        updated_at text not null default current_timestamp,
        unique(draft_id, photo_id)
    )
    """,
    """
    create table if not exists drafts (
        id integer primary key,
        candidate_group_id integer unique,
        post_type text not null,
        caption text,
        hashtags_json text,
        location_text text,
        alt_text text,
        status text not null default 'drafting',
        scheduled_for text,
        media_selection_confirmed_at text,
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        foreign key(candidate_group_id) references candidate_groups(id)
    )
    """,
    """
    create table if not exists approvals (
        id integer primary key,
        draft_id integer not null,
        approval_type text not null,
        approved_by text,
        approved_at text not null default current_timestamp,
        source_message_ref text,
        notes text,
        invalidated_at text,
        invalidation_reason text,
        foreign key(draft_id) references drafts(id)
    )
    """,
    """
    create table if not exists context_questions (
        id integer primary key,
        draft_id integer not null,
        field_name text not null,
        question_text text not null,
        status text not null default 'unresolved',
        answer_text text,
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        unique(draft_id, field_name),
        foreign key(draft_id) references drafts(id)
    )
    """,
    """
    create table if not exists publish_attempts (
        id integer primary key,
        draft_id integer not null,
        destination text not null default 'meta',
        post_type text not null,
        image_url text,
        caption text,
        container_id text,
        published_media_id text,
        published_url text,
        status text not null,
        status_code text,
        status_message text,
        image_urls_json text,
        child_container_ids_json text,
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        foreign key(draft_id) references drafts(id)
    )
    """,
    """
    create table if not exists publish_destinations (
        id integer primary key autoincrement,
        draft_id integer not null,
        destination text not null,
        enabled integer not null default 1,
        platform_specific_config_json text,
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        unique(draft_id, destination),
        foreign key(draft_id) references drafts(id)
    )
    """,
    """
    create table if not exists r2_staged_objects (
        id integer primary key,
        draft_id integer not null,
        kind text not null,
        source_path text not null,
        bucket text not null,
        object_key text not null unique,
        public_url text not null,
        status text not null default 'uploaded',
        staged_at text not null default current_timestamp,
        deleted_at text,
        cleanup_reason text,
        foreign key(draft_id) references drafts(id)
    )
    """,
    """
    create table if not exists guided_draft_packages (
        id integer primary key,
        draft_id integer not null,
        post_type_recommendation text not null,
        post_type_rationale text not null,
        caption_options_json text not null,
        hashtag_suggestions_json text not null,
        location_text text,
        alt_text text not null,
        growth_rationale text not null,
        context_questions_json text not null,
        accepted_caption_index integer,
        accepted_at text,
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        foreign key(draft_id) references drafts(id)
    )
    """,
    """
    create table if not exists conversation_threads (
        id integer primary key,
        draft_id integer,
        discord_channel_id text,
        status text not null default 'active',
        last_prompt_summary text not null,
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        foreign key(draft_id) references drafts(id)
    )
    """,
    """
    create table if not exists conversation_context_notes (
        id integer primary key,
        thread_id integer not null,
        draft_id integer,
        summary text not null,
        created_at text not null default current_timestamp,
        foreign key(thread_id) references conversation_threads(id),
        foreign key(draft_id) references drafts(id)
    )
    """,
    """
    create table if not exists post_opportunities (
        id integer primary key,
        trigger_type text not null,
        trigger_key text not null,
        title text not null,
        summary text not null,
        rationale text not null,
        suggested_next_action text not null,
        status text not null default 'new',
        candidate_group_id integer,
        draft_id integer,
        due_at text,
        expires_at text,
        snoozed_until text,
        dismissed_reason text,
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        foreign key(candidate_group_id) references candidate_groups(id),
        foreign key(draft_id) references drafts(id)
    )
    """,
    """
    create table if not exists draft_location_tags (
        id integer primary key,
        draft_id integer not null unique,
        page_id text not null,
        name text not null,
        source text not null,
        status text not null default 'resolved',
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        foreign key(draft_id) references drafts(id)
    )
    """,
    """
    create table if not exists published_post_snapshots (
        id integer primary key,
        draft_id integer not null unique,
        publish_attempt_id integer not null unique,
        published_media_id text not null,
        post_type text not null,
        final_caption text,
        media_urls_json text not null,
        media_dimensions_json text not null,
        scheduled_for text,
        actual_published_at text not null,
        location_page_id text,
        location_name text,
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        foreign key(draft_id) references drafts(id),
        foreign key(publish_attempt_id) references publish_attempts(id)
    )
    """,
    """
    create table if not exists media_insight_snapshots (
        id integer primary key,
        draft_id integer not null,
        published_post_snapshot_id integer not null,
        published_media_id text not null,
        metrics_json text not null,
        raw_payload_json text not null,
        collected_at text not null,
        created_at text not null default current_timestamp,
        foreign key(draft_id) references drafts(id),
        foreign key(published_post_snapshot_id) references published_post_snapshots(id)
    )
    """,
    """
    create table if not exists account_metric_snapshots (
        id integer primary key,
        instagram_account_id text not null,
        username text,
        follower_count integer,
        follows_count integer,
        media_count integer,
        raw_payload_json text not null,
        collected_at text not null,
        created_at text not null default current_timestamp
    )
    """,
    """
    create table if not exists caption_feedback (
        id integer primary key,
        draft_id integer not null,
        sentiment text not null,
        signal text not null,
        note text not null,
        reviewed_by text,
        created_at text not null default current_timestamp,
        foreign key(draft_id) references drafts(id)
    )
    """,
    """
    create table if not exists recommendation_weights (
        id integer primary key autoincrement,
        signal text not null,
        bucket text not null,
        weight real not null,
        confidence real not null,
        sample_size integer not null,
        target_metric text not null,
        computed_at text not null default current_timestamp,
        is_override boolean not null default 0,
        overridden_by text,
        notes text,
        unique(signal, bucket, target_metric)
    )
    """,
    """
    create table if not exists media_embeddings (
        photo_id integer primary key references photos(id),
        model_id text not null,
        embedding blob not null,
        embedding_dim integer not null,
        computed_at text not null default current_timestamp,
        source_mtime text not null,
        source_size integer not null
    )
    """,
    """
    create table if not exists media_quality_scores (
        photo_id integer primary key references photos(id),
        sharpness real not null,
        exposure real not null,
        composition real,
        overall real not null,
        computed_at text not null default current_timestamp
    )
    """,
    """
    create table if not exists near_duplicate_pairs (
        photo_a integer not null references photos(id),
        photo_b integer not null references photos(id),
        similarity real not null,
        detected_at text not null default current_timestamp,
        primary key (photo_a, photo_b),
        check (photo_a < photo_b)
    )
    """,
    """
    create table if not exists caption_generations (
        id integer primary key autoincrement,
        post_id integer not null references drafts(id),
        generated_at datetime not null default current_timestamp,
        benchmark_run_id text,
        model text not null,
        prompt_hash text not null,
        input_tokens integer not null,
        output_tokens integer not null,
        cached_input_tokens integer not null default 0,
        latency_ms integer not null,
        cost_usd real not null,
        status text not null check (status in ('success', 'api_error', 'validation_failed', 'cost_capped')),
        error_message text,
        rationale text,
        option_1 text,
        option_2 text,
        option_3 text,
        selected_option integer,
        acceptance_id integer references guided_draft_packages(id)
    )
    """,
    """
    create index if not exists idx_caption_generations_post on caption_generations(post_id)
    """,
    """
    create index if not exists idx_caption_generations_hash on caption_generations(prompt_hash)
    """,
    """
    create table if not exists user_media_usage (
        id integer primary key,
        user_key text not null default 'default',
        photo_id integer not null,
        usage_status text not null,
        source text not null default 'manual_mark',
        draft_id integer,
        used_at text not null default current_timestamp,
        note text,
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        unique(user_key, photo_id),
        foreign key(photo_id) references photos(id),
        foreign key(draft_id) references drafts(id)
    )
    """,
    """
    create table if not exists user_goals (
        id integer primary key,
        title text not null,
        goal_statement text not null,
        target_audience text,
        content_pillars_json text not null default '[]',
        desired_cadence text,
        success_metrics_json text not null default '[]',
        strategy_notes text,
        constraints_json text not null default '[]',
        reviewed_by text,
        status text not null default 'active',
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp
    )
    """,
    """
    create table if not exists user_goal_versions (
        id integer primary key,
        goal_id integer not null,
        version_number integer not null,
        snapshot_json text not null,
        changed_by text,
        change_note text,
        created_at text not null default current_timestamp,
        unique(goal_id, version_number),
        foreign key(goal_id) references user_goals(id)
    )
    """,
    """
    create table if not exists autonomous_config (
        id integer primary key default 1 check (id = 1),
        trust_mode text not null default 'manual',
        weekly_cap integer not null default 0,
        weekly_llm_cost_usd_cap real,
        escalation_triggers_json text not null default '[]',
        max_concurrent integer not null default 1,
        enabled_at text,
        disabled_at text
    )
    """,
    """
    create table if not exists autonomous_decisions (
        id integer primary key autoincrement,
        post_id integer references drafts(id),
        decision_type text not null,
        rationale text not null,
        confidence real not null,
        escalated integer not null default 0,
        human_overrode integer,
        override_reason text,
        llm_model text,
        input_tokens integer,
        output_tokens integer,
        cost_usd real,
        decided_at text not null default current_timestamp
    )
    """,
    """
    create index if not exists idx_autonomous_decisions_post on autonomous_decisions(post_id)
    """,
    """
    create index if not exists idx_autonomous_decisions_decided_at on autonomous_decisions(decided_at)
    """,
    """
    create table if not exists accounts (
        id text primary key,
        email text not null unique,
        password_hash text not null,
        email_verified_at text,
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        stripe_customer_id text unique,
        tier text not null default 'trial' check (tier in ('trial', 'hobby', 'pro', 'studio', 'churned')),
        trial_ends_at text
    )
    """,
    """
    create table if not exists account_sessions (
        token text primary key,
        account_id text not null,
        created_at text not null default current_timestamp,
        last_used_at text not null default current_timestamp,
        expires_at text,
        revoked_at text,
        foreign key(account_id) references accounts(id)
    )
    """,
    """
    create index if not exists idx_account_sessions_account on account_sessions(account_id)
    """,
    """
    create table if not exists account_email_verification_tokens (
        token text primary key,
        account_id text not null,
        email text not null,
        created_at text not null default current_timestamp,
        expires_at text not null,
        verified_at text,
        superseded_at text,
        foreign key(account_id) references accounts(id)
    )
    """,
    """
    create index if not exists idx_account_email_verification_tokens_account on account_email_verification_tokens(account_id)
    """,
    """
    create table if not exists account_meta_oauth_states (
        state text primary key,
        account_id text not null,
        redirect_uri text not null,
        created_at text not null default current_timestamp,
        expires_at text not null,
        consumed_at text,
        foreign key(account_id) references accounts(id)
    )
    """,
    """
    create index if not exists idx_account_meta_oauth_states_account on account_meta_oauth_states(account_id)
    """,
    """
    create table if not exists hosted_outbound_emails (
        id text primary key,
        account_id text not null,
        template_key text not null,
        provider text not null,
        recipient_email text not null,
        from_address text,
        reply_to text,
        subject text not null,
        text_body text not null,
        html_body text,
        metadata_json text not null default '{}',
        status text not null default 'queued',
        provider_message_id text,
        status_detail text,
        created_at text not null default current_timestamp,
        queued_at text not null default current_timestamp,
        attempted_at text,
        delivered_at text,
        failed_at text,
        foreign key(account_id) references accounts(id)
    )
    """,
    """
    create index if not exists idx_hosted_outbound_emails_account on hosted_outbound_emails(account_id)
    """,
    """
    create table if not exists meta_connections (
        id text primary key,
        account_id text not null,
        encrypted_token blob not null,
        encryption_dek_version integer not null,
        encryption_algorithm text not null default 'pbkdf2_hmac_xor_v1',
        encryption_provider_mode text not null default 'legacy_master_key',
        encryption_key_reference text,
        page_id text not null,
        instagram_account_id text not null,
        connected_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        status text not null,
        unique(account_id, instagram_account_id),
        foreign key(account_id) references accounts(id)
    )
    """,
    """
    create index if not exists idx_meta_connections_account on meta_connections(account_id)
    """,
    """
    create table if not exists hosted_media_assets (
        id text primary key,
        account_id text not null,
        original_filename text not null,
        storage_provider text not null default 'local_filesystem',
        stored_path text not null unique,
        media_type text not null check (media_type in ('image', 'video')),
        content_type text,
        byte_size integer not null,
        sha256 text not null,
        width integer,
        height integer,
        duration_ms integer,
        status text not null default 'active',
        created_at text not null default current_timestamp,
        deleted_at text,
        unique(account_id, sha256, byte_size, original_filename),
        foreign key(account_id) references accounts(id)
    )
    """,
    """
    create index if not exists idx_hosted_media_assets_account on hosted_media_assets(account_id)
    """,
    """
    create table if not exists hosted_drafts (
        id text primary key,
        account_id text not null,
        post_type text not null,
        caption text,
        status text not null default 'drafting',
        scheduled_for text,
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        foreign key(account_id) references accounts(id)
    )
    """,
    """
    create index if not exists idx_hosted_drafts_account on hosted_drafts(account_id)
    """,
    """
    create table if not exists hosted_draft_approvals (
        id integer primary key autoincrement,
        draft_id text not null,
        account_id text not null,
        approval_type text not null,
        approved_by text,
        approved_at text not null default current_timestamp,
        notes text,
        invalidated_at text,
        invalidation_reason text,
        foreign key(draft_id) references hosted_drafts(id),
        foreign key(account_id) references accounts(id)
    )
    """,
    """
    create index if not exists idx_hosted_draft_approvals_draft on hosted_draft_approvals(draft_id)
    """,
    """
    create table if not exists hosted_draft_media (
        draft_id text not null,
        asset_id text not null,
        sort_order integer not null,
        role text not null default 'support',
        primary key(draft_id, asset_id),
        unique(draft_id, sort_order),
        foreign key(draft_id) references hosted_drafts(id),
        foreign key(asset_id) references hosted_media_assets(id)
    )
    """,
    """
    create table if not exists hosted_publish_attempts (
        id text primary key,
        draft_id text not null,
        account_id text not null,
        meta_connection_id text not null,
        instagram_account_id text not null,
        post_type text not null,
        caption text,
        media_urls_json text not null,
        status text not null check (status in ('validated', 'queued', 'published', 'failed')),
        status_message text,
        published_media_id text,
        published_url text,
        claim_worker_id text,
        claimed_at text,
        claim_expires_at text,
        created_at text not null default current_timestamp,
        updated_at text not null default current_timestamp,
        foreign key(draft_id) references hosted_drafts(id),
        foreign key(account_id) references accounts(id),
        foreign key(meta_connection_id) references meta_connections(id)
    )
    """,
    """
    create index if not exists idx_hosted_publish_attempts_account on hosted_publish_attempts(account_id)
    """,
    """
    create index if not exists idx_hosted_publish_attempts_draft on hosted_publish_attempts(draft_id)
    """,
    """
    create index if not exists idx_hosted_publish_attempts_claim_expires on hosted_publish_attempts(claim_expires_at)
    """,
    """
    create table if not exists hosted_publish_worker_runs (
        id integer primary key autoincrement,
        account_id text,
        draft_id text,
        publish_attempt_id text,
        status text not null check (status in ('idle', 'published', 'failed')),
        detail text not null,
        started_at text not null default current_timestamp,
        finished_at text not null default current_timestamp,
        foreign key(account_id) references accounts(id),
        foreign key(draft_id) references hosted_drafts(id),
        foreign key(publish_attempt_id) references hosted_publish_attempts(id)
    )
    """,
    """
    create index if not exists idx_hosted_publish_worker_runs_account on hosted_publish_worker_runs(account_id)
    """,
    """
    create table if not exists hosted_meta_key_versions (
        dek_version integer primary key,
        status text not null check (status in ('active', 'retired')),
        activated_at text not null default current_timestamp,
        retired_at text,
        rotation_note text
    )
    """,
    """
    create table if not exists hosted_meta_key_rotations (
        id integer primary key autoincrement,
        account_id text not null,
        previous_dek_version integer not null,
        target_dek_version integer not null,
        rotated_connection_count integer not null default 0,
        requested_at text not null default current_timestamp,
        note text,
        foreign key(account_id) references accounts(id)
    )
    """,
    """
    create index if not exists idx_hosted_meta_key_rotations_account on hosted_meta_key_rotations(account_id)
    """,
    """
    create table if not exists hosted_service_health_observations (
        id integer primary key autoincrement,
        status text not null check (status in ('ok', 'fail')),
        detail text not null,
        latency_ms integer not null,
        checked_at text not null default current_timestamp
    )
    """,
    """
    create index if not exists idx_hosted_service_health_observations_checked_at on hosted_service_health_observations(checked_at)
    """,
    """
    create table if not exists hosted_service_health_imports (
        id integer primary key autoincrement,
        source_path text not null,
        source_sha256 text not null,
        imported_count integer not null,
        first_checked_at text,
        last_checked_at text,
        imported_at text not null default current_timestamp
    )
    """,
    """
    create index if not exists idx_hosted_service_health_imports_imported_at on hosted_service_health_imports(imported_at)
    """,
    """
    create table if not exists billing_subscriptions (
        account_id text primary key,
        stripe_customer_id text not null,
        stripe_subscription_id text unique,
        tier text not null,
        status text not null,
        current_period_end text,
        cancel_at_period_end integer not null default 0,
        payment_grace_ends_at text,
        last_event_id text,
        updated_at text not null default current_timestamp,
        foreign key(account_id) references accounts(id)
    )
    """,
    """
    create index if not exists idx_billing_subscriptions_customer on billing_subscriptions(stripe_customer_id)
    """,
    """
    create index if not exists idx_billing_subscriptions_subscription on billing_subscriptions(stripe_subscription_id)
    """,
    """
    create table if not exists billing_webhook_events (
        stripe_event_id text primary key,
        event_type text not null,
        account_id text,
        payload_json text not null,
        processed_at text not null default current_timestamp
    )
    """,
    """
    create index if not exists idx_billing_webhook_events_account on billing_webhook_events(account_id)
    """,
    """
    create table if not exists account_deletions (
        account_id text primary key,
        requested_at text not null,
        scheduled_purge_at text not null,
        canceled_at text,
        purged_at text
    )
    """,
    """
    create table if not exists hosted_onboarding_profiles (
        account_id text primary key,
        title text not null,
        goal_statement text not null,
        target_audience text,
        content_pillars_json text not null default '[]',
        desired_cadence text,
        success_metrics_json text not null default '[]',
        strategy_notes text,
        constraints_json text not null default '[]',
        reviewed_by text,
        updated_at text not null default current_timestamp,
        foreign key(account_id) references accounts(id)
    )
    """,
    """
    create table if not exists hosted_onboarding_profile_versions (
        id integer primary key autoincrement,
        account_id text not null,
        version_number integer not null,
        snapshot_json text not null,
        changed_by text,
        change_note text,
        created_at text not null default current_timestamp,
        unique(account_id, version_number),
        foreign key(account_id) references accounts(id)
    )
    """,
]


HOSTED_POSTGRES_SCHEMA_STATEMENTS = [
    """
    create table if not exists accounts (
        id text primary key,
        email text not null unique,
        password_hash text not null,
        email_verified_at timestamptz,
        created_at timestamptz not null default now(),
        updated_at timestamptz not null default now(),
        stripe_customer_id text unique,
        tier text not null default 'trial' check (tier in ('trial', 'hobby', 'pro', 'studio', 'churned')),
        trial_ends_at timestamptz
    )
    """,
    """
    create table if not exists account_sessions (
        token text primary key,
        account_id text not null references accounts(id),
        created_at timestamptz not null default now(),
        last_used_at timestamptz not null default now(),
        expires_at timestamptz,
        revoked_at timestamptz
    )
    """,
    """
    create index if not exists idx_account_sessions_account on account_sessions(account_id)
    """,
    """
    create table if not exists account_email_verification_tokens (
        token text primary key,
        account_id text not null references accounts(id),
        email text not null,
        created_at timestamptz not null default now(),
        expires_at timestamptz not null,
        verified_at timestamptz,
        superseded_at timestamptz
    )
    """,
    """
    create index if not exists idx_account_email_verification_tokens_account on account_email_verification_tokens(account_id)
    """,
    """
    create table if not exists account_meta_oauth_states (
        state text primary key,
        account_id text not null references accounts(id),
        redirect_uri text not null,
        created_at timestamptz not null default now(),
        expires_at timestamptz not null,
        consumed_at timestamptz
    )
    """,
    """
    create index if not exists idx_account_meta_oauth_states_account on account_meta_oauth_states(account_id)
    """,
    """
    create table if not exists hosted_outbound_emails (
        id text primary key,
        account_id text not null references accounts(id),
        template_key text not null,
        provider text not null,
        recipient_email text not null,
        from_address text,
        reply_to text,
        subject text not null,
        text_body text not null,
        html_body text,
        metadata_json text not null default '{}',
        status text not null default 'queued',
        provider_message_id text,
        status_detail text,
        created_at timestamptz not null default now(),
        queued_at timestamptz not null default now(),
        attempted_at timestamptz,
        delivered_at timestamptz,
        failed_at timestamptz
    )
    """,
    """
    create index if not exists idx_hosted_outbound_emails_account on hosted_outbound_emails(account_id)
    """,
    """
    create table if not exists meta_connections (
        id text primary key,
        account_id text not null references accounts(id),
        encrypted_token bytea not null,
        encryption_dek_version integer not null,
        encryption_algorithm text not null default 'pbkdf2_hmac_xor_v1',
        encryption_provider_mode text not null default 'legacy_master_key',
        encryption_key_reference text,
        page_id text not null,
        instagram_account_id text not null,
        connected_at timestamptz not null default now(),
        updated_at timestamptz not null default now(),
        status text not null,
        unique(account_id, instagram_account_id)
    )
    """,
    """
    create index if not exists idx_meta_connections_account on meta_connections(account_id)
    """,
    """
    create table if not exists hosted_media_assets (
        id text primary key,
        account_id text not null references accounts(id),
        original_filename text not null,
        storage_provider text not null default 'local_filesystem',
        stored_path text not null unique,
        media_type text not null check (media_type in ('image', 'video')),
        content_type text,
        byte_size bigint not null,
        sha256 text not null,
        width integer,
        height integer,
        duration_ms integer,
        status text not null default 'active',
        created_at timestamptz not null default now(),
        deleted_at timestamptz,
        unique(account_id, sha256, byte_size, original_filename)
    )
    """,
    """
    create index if not exists idx_hosted_media_assets_account on hosted_media_assets(account_id)
    """,
    """
    create table if not exists hosted_drafts (
        id text primary key,
        account_id text not null references accounts(id),
        post_type text not null,
        caption text,
        status text not null default 'drafting',
        scheduled_for timestamptz,
        created_at timestamptz not null default now(),
        updated_at timestamptz not null default now()
    )
    """,
    """
    create index if not exists idx_hosted_drafts_account on hosted_drafts(account_id)
    """,
    """
    create table if not exists hosted_draft_approvals (
        id bigserial primary key,
        draft_id text not null references hosted_drafts(id),
        account_id text not null references accounts(id),
        approval_type text not null,
        approved_by text,
        approved_at timestamptz not null default now(),
        notes text,
        invalidated_at timestamptz,
        invalidation_reason text
    )
    """,
    """
    create index if not exists idx_hosted_draft_approvals_draft on hosted_draft_approvals(draft_id)
    """,
    """
    create table if not exists hosted_draft_media (
        draft_id text not null references hosted_drafts(id),
        asset_id text not null references hosted_media_assets(id),
        sort_order integer not null,
        role text not null default 'support',
        primary key(draft_id, asset_id),
        unique(draft_id, sort_order)
    )
    """,
    """
    create table if not exists hosted_publish_attempts (
        id text primary key,
        draft_id text not null references hosted_drafts(id),
        account_id text not null references accounts(id),
        meta_connection_id text not null references meta_connections(id),
        instagram_account_id text not null,
        post_type text not null,
        caption text,
        media_urls_json text not null,
        status text not null check (status in ('validated', 'queued', 'published', 'failed')),
        status_message text,
        published_media_id text,
        published_url text,
        claim_worker_id text,
        claimed_at timestamptz,
        claim_expires_at timestamptz,
        created_at timestamptz not null default now(),
        updated_at timestamptz not null default now()
    )
    """,
    """
    create index if not exists idx_hosted_publish_attempts_account on hosted_publish_attempts(account_id)
    """,
    """
    create index if not exists idx_hosted_publish_attempts_draft on hosted_publish_attempts(draft_id)
    """,
    """
    create index if not exists idx_hosted_publish_attempts_claim_expires on hosted_publish_attempts(claim_expires_at)
    """,
    """
    create table if not exists hosted_publish_worker_runs (
        id bigserial primary key,
        account_id text references accounts(id),
        draft_id text references hosted_drafts(id),
        publish_attempt_id text references hosted_publish_attempts(id),
        status text not null check (status in ('idle', 'published', 'failed')),
        detail text not null,
        started_at timestamptz not null default now(),
        finished_at timestamptz not null default now()
    )
    """,
    """
    create index if not exists idx_hosted_publish_worker_runs_account on hosted_publish_worker_runs(account_id)
    """,
    """
    create table if not exists hosted_meta_key_versions (
        dek_version integer primary key,
        status text not null check (status in ('active', 'retired', 'available')),
        activated_at timestamptz not null default now(),
        retired_at timestamptz,
        rotation_note text
    )
    """,
    """
    create table if not exists hosted_meta_key_rotations (
        id bigserial primary key,
        account_id text not null references accounts(id),
        previous_dek_version integer not null,
        target_dek_version integer not null,
        rotated_connection_count integer not null default 0,
        requested_at timestamptz not null default now(),
        note text
    )
    """,
    """
    create index if not exists idx_hosted_meta_key_rotations_account on hosted_meta_key_rotations(account_id)
    """,
    """
    create table if not exists hosted_service_health_observations (
        id bigserial primary key,
        status text not null check (status in ('ok', 'fail')),
        detail text not null,
        latency_ms integer not null,
        checked_at timestamptz not null default now()
    )
    """,
    """
    create index if not exists idx_hosted_service_health_observations_checked_at on hosted_service_health_observations(checked_at)
    """,
    """
    create table if not exists hosted_service_health_imports (
        id bigserial primary key,
        source_path text not null,
        source_sha256 text not null,
        imported_count integer not null,
        first_checked_at timestamptz,
        last_checked_at timestamptz,
        imported_at timestamptz not null default now()
    )
    """,
    """
    create index if not exists idx_hosted_service_health_imports_imported_at on hosted_service_health_imports(imported_at)
    """,
    """
    create table if not exists billing_subscriptions (
        account_id text primary key references accounts(id),
        stripe_customer_id text not null,
        stripe_subscription_id text unique,
        tier text not null,
        status text not null,
        current_period_end timestamptz,
        cancel_at_period_end boolean not null default false,
        payment_grace_ends_at timestamptz,
        last_event_id text,
        updated_at timestamptz not null default now()
    )
    """,
    """
    create index if not exists idx_billing_subscriptions_customer on billing_subscriptions(stripe_customer_id)
    """,
    """
    create index if not exists idx_billing_subscriptions_subscription on billing_subscriptions(stripe_subscription_id)
    """,
    """
    create table if not exists billing_webhook_events (
        stripe_event_id text primary key,
        event_type text not null,
        account_id text references accounts(id),
        payload_json text not null,
        processed_at timestamptz not null default now()
    )
    """,
    """
    create index if not exists idx_billing_webhook_events_account on billing_webhook_events(account_id)
    """,
    """
    create table if not exists account_deletions (
        account_id text primary key references accounts(id),
        requested_at timestamptz not null,
        scheduled_purge_at timestamptz not null,
        canceled_at timestamptz,
        purged_at timestamptz
    )
    """,
    """
    create table if not exists hosted_onboarding_profiles (
        account_id text primary key references accounts(id),
        title text not null,
        goal_statement text not null,
        target_audience text,
        content_pillars_json text not null default '[]',
        desired_cadence text,
        success_metrics_json text not null default '[]',
        strategy_notes text,
        constraints_json text not null default '[]',
        reviewed_by text,
        updated_at timestamptz not null default now()
    )
    """,
    """
    create table if not exists hosted_onboarding_profile_versions (
        id bigserial primary key,
        account_id text not null references accounts(id),
        version_number integer not null,
        snapshot_json text not null,
        changed_by text,
        change_note text,
        created_at timestamptz not null default now(),
        unique(account_id, version_number)
    )
    """,
]


HOSTED_POSTGRES_BOOTSTRAP_STATEMENTS = [
    """
    insert into hosted_meta_key_versions (
        dek_version, status, activated_at, retired_at, rotation_note
    ) values (1, 'active', now(), null, 'bootstrap')
    on conflict (dek_version) do nothing
    """
]


@dataclass(frozen=True)
class DatabaseTarget:
    backend: str
    original: str
    sqlite_connect_value: Optional[str]
    sqlite_path: Optional[Path]
    sqlite_uri: bool = False


class PostgresCompatCursor:
    def __init__(self, raw_cursor):
        self._raw_cursor = raw_cursor

    def execute(self, statement: str, params: Optional[Union[tuple, list]] = None):
        translated = _translate_qmark_sql(statement)
        if params is None:
            self._raw_cursor.execute(translated)
        else:
            self._raw_cursor.execute(translated, params)
        return self

    def executemany(self, statement: str, params_seq):
        translated = _translate_qmark_sql(statement)
        self._raw_cursor.executemany(translated, params_seq)
        return self

    def fetchone(self):
        return self._raw_cursor.fetchone()

    def fetchall(self):
        return self._raw_cursor.fetchall()

    @property
    def rowcount(self):
        return self._raw_cursor.rowcount

    def close(self):
        return self._raw_cursor.close()

    def __getattr__(self, name: str):
        return getattr(self._raw_cursor, name)


class PostgresCompatConnection:
    backend = "postgres"

    def __init__(self, raw_connection):
        self._raw_connection = raw_connection

    def cursor(self):
        return PostgresCompatCursor(self._raw_connection.cursor())

    def execute(self, statement: str, params: Optional[Union[tuple, list]] = None):
        cursor = self.cursor()
        return cursor.execute(statement, params)

    def executemany(self, statement: str, params_seq):
        cursor = self.cursor()
        return cursor.executemany(statement, params_seq)

    def commit(self):
        return self._raw_connection.commit()

    def rollback(self):
        return self._raw_connection.rollback()

    def close(self):
        return self._raw_connection.close()

    def __getattr__(self, name: str):
        return getattr(self._raw_connection, name)


def resolve_database_target(target: Union[Path, str]) -> DatabaseTarget:
    if isinstance(target, Path):
        return DatabaseTarget(
            backend="sqlite",
            original=str(target),
            sqlite_connect_value=str(target),
            sqlite_path=target,
            sqlite_uri=False,
        )
    value = str(target).strip()
    if "://" not in value:
        path = Path(value)
        return DatabaseTarget(
            backend="sqlite",
            original=value,
            sqlite_connect_value=value,
            sqlite_path=path,
            sqlite_uri=False,
        )
    parsed = urlparse(value)
    if parsed.scheme in {"postgres", "postgresql"}:
        return DatabaseTarget(
            backend="postgres",
            original=value,
            sqlite_connect_value=None,
            sqlite_path=None,
            sqlite_uri=False,
        )
    if parsed.scheme != "sqlite":
        raise ValueError(f"Unsupported database URL scheme: {parsed.scheme}")
    if value == "sqlite:///:memory:":
        return DatabaseTarget(
            backend="sqlite",
            original=value,
            sqlite_connect_value=":memory:",
            sqlite_path=None,
            sqlite_uri=False,
        )
    sqlite_path = Path(unquote(parsed.path))
    return DatabaseTarget(
        backend="sqlite",
        original=value,
        sqlite_connect_value=str(sqlite_path),
        sqlite_path=sqlite_path,
        sqlite_uri=False,
    )


def connect_db(target: Union[Path, str]) -> sqlite3.Connection:
    resolved = resolve_database_target(target)
    if resolved.backend != "sqlite":
        raise ValueError(
            "Postgres runtime connections are not wired into Post Relay yet. "
            "Use render_hosted_postgres_schema_sql() as the PRD 11 schema foundation."
        )
    if resolved.sqlite_path is not None and str(resolved.sqlite_path) != ":memory:":
        resolved.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(resolved.sqlite_connect_value or ":memory:", uri=resolved.sqlite_uri)
    connection.execute("pragma foreign_keys = on")
    return connection


def connect_postgres_db(
    database_url: str,
    *,
    connect_fn: Optional[Callable[[str], Any]] = None,
):
    resolved = resolve_database_target(database_url)
    if resolved.backend != "postgres":
        raise ValueError("connect_postgres_db requires a postgres:// or postgresql:// database URL.")
    if connect_fn is not None:
        return PostgresCompatConnection(connect_fn(resolved.original))
    try:
        import psycopg
    except ImportError as error:
        raise RuntimeError(
            "psycopg is required for Postgres runtime helpers. Install psycopg before using hosted Postgres setup."
        ) from error
    return PostgresCompatConnection(psycopg.connect(resolved.original))


def connect_hosted_runtime_db(
    target: Union[Path, str],
    *,
    connect_fn: Optional[Callable[[str], Any]] = None,
):
    resolved = resolve_database_target(target)
    if resolved.backend == "postgres":
        return connect_postgres_db(resolved.original, connect_fn=connect_fn)
    return connect_db(resolved.sqlite_connect_value or resolved.original)


def initialize_db(connection: sqlite3.Connection) -> None:
    for statement in SCHEMA_STATEMENTS:
        connection.execute(statement)
    _ensure_column(connection, "approvals", "invalidated_at", "text")
    _ensure_column(connection, "approvals", "invalidation_reason", "text")
    _ensure_column(connection, "photos", "date_taken", "text")
    _ensure_column(connection, "photos", "camera_model", "text")
    _ensure_column(connection, "photos", "lens_model", "text")
    _ensure_column(connection, "photos", "media_type", "text not null default 'image'")
    _ensure_column(connection, "photos", "width", "integer")
    _ensure_column(connection, "photos", "height", "integer")
    _ensure_column(connection, "photos", "duration_ms", "integer")
    _ensure_column(connection, "photos", "codec", "text")
    _ensure_column(connection, "photos", "bitrate", "integer")
    _ensure_column(connection, "photos", "frame_rate", "real")
    _ensure_column(connection, "photos", "has_audio", "integer")
    _ensure_column(connection, "photos", "perceptual_hash", "text")
    _ensure_column(connection, "photos", "thumbnail_path", "text")
    _ensure_column(connection, "photos", "aspect_ratio", "text")
    _ensure_column(connection, "photos", "lightroom_connection_id", "integer references lightroom_connections(id)")
    _ensure_column(connection, "photos", "lightroom_image_id_local", "integer")
    _ensure_column(connection, "photos", "lightroom_last_seen_at", "text")
    _ensure_column(connection, "photos", "lr_removed", "integer not null default 0")
    _ensure_column(connection, "accounts", "email_verified_at", "text")
    _ensure_column(connection, "hosted_media_assets", "storage_provider", "text not null default 'local_filesystem'")
    _ensure_column(connection, "meta_connections", "encryption_algorithm", "text not null default 'pbkdf2_hmac_xor_v1'")
    _ensure_column(connection, "meta_connections", "encryption_provider_mode", "text not null default 'legacy_master_key'")
    _ensure_column(connection, "meta_connections", "encryption_key_reference", "text")
    _ensure_column(connection, "caption_generations", "benchmark_run_id", "text")
    _ensure_column(connection, "drafts", "media_selection_confirmed_at", "text")
    _ensure_column(connection, "publish_attempts", "destination", "text not null default 'meta'")
    _ensure_column(connection, "publish_attempts", "published_url", "text")
    _ensure_column(connection, "publish_attempts", "image_urls_json", "text")
    _ensure_column(connection, "publish_attempts", "child_container_ids_json", "text")
    _ensure_column(connection, "hosted_publish_attempts", "claim_worker_id", "text")
    _ensure_column(connection, "hosted_publish_attempts", "claimed_at", "text")
    _ensure_column(connection, "hosted_publish_attempts", "claim_expires_at", "text")
    _ensure_column(connection, "candidate_group_items", "role", "text not null default 'support'")
    _ensure_column(connection, "candidate_group_items", "include_status", "text not null default 'included'")
    _ensure_column(connection, "candidate_group_items", "reason", "text")
    _ensure_column(connection, "candidate_group_items", "crop_ratio", "real")
    _ensure_column(connection, "candidate_group_items", "crop_anchor_x", "real")
    _ensure_column(connection, "candidate_group_items", "crop_anchor_y", "real")
    _ensure_column(connection, "candidate_group_items", "crop_tightness", "real")
    _ensure_column(connection, "r2_staged_objects", "deleted_at", "text")
    _ensure_column(connection, "r2_staged_objects", "cleanup_reason", "text")
    _ensure_column(connection, "draft_location_tags", "skip_reason", "text")
    _ensure_column(connection, "hosted_drafts", "scheduled_for", "text")
    connection.execute(
        """
        insert or ignore into hosted_meta_key_versions (
            dek_version, status, activated_at, retired_at, rotation_note
        ) values (1, 'active', current_timestamp, null, 'bootstrap')
        """
    )
    connection.commit()


def initialize_hosted_postgres_db(connection) -> None:
    for statement in hosted_postgres_schema_statements():
        connection.execute(statement)
    connection.commit()


def initialize_hosted_runtime_db(connection) -> None:
    if isinstance(connection, sqlite3.Connection):
        initialize_db(connection)
        return
    if isinstance(connection, PostgresCompatConnection):
        initialize_hosted_postgres_db(connection)
        return
    raise TypeError(f"Unsupported hosted runtime connection type: {type(connection)!r}")


def _ensure_column(
    connection: sqlite3.Connection,
    table_name: str,
    column_name: str,
    column_definition: str,
) -> None:
    existing_columns = {
        row[1] for row in connection.execute(f"pragma table_info({table_name})").fetchall()
    }
    if column_name not in existing_columns:
        connection.execute(f"alter table {table_name} add column {column_name} {column_definition}")


def _translate_qmark_sql(statement: str) -> str:
    parts: list[str] = []
    in_single_quote = False
    in_double_quote = False
    previous = ""
    for char in statement:
        if char == "'" and not in_double_quote and previous != "\\":
            in_single_quote = not in_single_quote
            parts.append(char)
        elif char == '"' and not in_single_quote and previous != "\\":
            in_double_quote = not in_double_quote
            parts.append(char)
        elif char == "?" and not in_single_quote and not in_double_quote:
            parts.append("%s")
        else:
            parts.append(char)
        previous = char
    return "".join(parts)


def hosted_postgres_schema_statements() -> list[str]:
    return [statement.strip() for statement in HOSTED_POSTGRES_SCHEMA_STATEMENTS + HOSTED_POSTGRES_BOOTSTRAP_STATEMENTS]


def render_hosted_postgres_schema_sql() -> str:
    return ";\n\n".join(hosted_postgres_schema_statements()) + ";"


def apply_hosted_postgres_schema(
    database_url: str,
    *,
    connect_fn: Optional[Callable[[str], Any]] = None,
) -> None:
    connection = connect_postgres_db(database_url, connect_fn=connect_fn)
    try:
        cursor = connection.cursor()
        try:
            for statement in hosted_postgres_schema_statements():
                cursor.execute(statement)
        finally:
            close = getattr(cursor, "close", None)
            if callable(close):
                close()
        connection.commit()
    except Exception:
        rollback = getattr(connection, "rollback", None)
        if callable(rollback):
            rollback()
        raise
    finally:
        close = getattr(connection, "close", None)
        if callable(close):
            close()

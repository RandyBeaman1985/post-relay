from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from typing import Any, Optional

from PIL import Image

from post_relay.config import PhotoSource
from post_relay.db import connect_db, initialize_db
from post_relay.drafts import create_draft_from_candidate
from post_relay.lightroom_plugin import (
    PLUGIN_BUNDLE_NAME,
    default_lightroom_modules_dir,
    detect_lightroom_application,
    detect_lightroom_classic_entitlement,
    infer_lightroom_product_variant,
)
from post_relay.media.scanner import ScannedMedia
from post_relay.repository import (
    create_candidate_group,
    update_draft_content,
    update_draft_status,
    upsert_photo_source,
    upsert_scanned_photo,
)
from post_relay.state import DraftState


NO_MUTATION_STATEMENT = "Read-only evidence audit. No posts, approvals, schedules, or external services were changed."


@dataclass(frozen=True)
class EvidenceCheck:
    key: str
    requirement: str
    status: str
    artifact_path: Path
    summary: str


@dataclass(frozen=True)
class AcceptanceEvidenceReport:
    root: Path
    checks: list[EvidenceCheck]
    mutation_statement: str = NO_MUTATION_STATEMENT

    @property
    def passed_count(self) -> int:
        return sum(1 for check in self.checks if check.status == "PASS")

    @property
    def total_count(self) -> int:
        return len(self.checks)


@dataclass(frozen=True)
class ReadinessCheck:
    key: str
    status: str
    summary: str


@dataclass(frozen=True)
class AcceptanceReadinessReport:
    project_root: Path
    checks: list[ReadinessCheck]
    mutation_statement: str = NO_MUTATION_STATEMENT

    @property
    def ready_count(self) -> int:
        return sum(1 for check in self.checks if check.status == "READY")

    @property
    def total_count(self) -> int:
        return len(self.checks)


@dataclass(frozen=True)
class BootstrapAction:
    key: str
    status: str
    summary: str


@dataclass(frozen=True)
class AcceptanceBootstrapReport:
    project_root: Path
    actions: list[BootstrapAction]
    mutation_statement: str = (
        "Bootstrap may create local placeholder/template files, local directories, and an initialized SQLite DB. "
        "No posts, approvals, schedules, or external services were changed."
    )


@dataclass(frozen=True)
class NextStep:
    key: str
    priority: int
    summary: str
    command: Optional[str] = None


@dataclass(frozen=True)
class AcceptanceNextStepsReport:
    project_root: Path
    artifact_root: Path
    readiness: AcceptanceReadinessReport
    evidence: AcceptanceEvidenceReport
    steps: list[NextStep]


@dataclass(frozen=True)
class SeedAction:
    key: str
    status: str
    summary: str


@dataclass(frozen=True)
class AcceptanceSeedReport:
    project_root: Path
    fixture_root: Path
    actions: list[SeedAction]
    mutation_statement: str = (
        "Seed command creates deterministic local fixture media, SQLite photo rows, candidate groups, and drafts. "
        "No Discord, R2, Meta, hosted runtime, or remote Lightroom services were called."
    )


def build_acceptance_evidence_report(root: Path) -> AcceptanceEvidenceReport:
    resolved_root = root.expanduser()
    checks = [
        _check_json_status(
            key="PRD1.AC1_AC2",
            requirement="PRD 1 real-provider latency/cache evidence",
            artifact_path=resolved_root / "llm-benchmark.json",
            predicates={
                "ac1_status": "PASS",
                "ac2_status": "PASS",
            },
            validator=_validate_prd1_benchmark_artifact,
        ),
        _check_json_status(
            key="PRD5.AC5_2",
            requirement="PRD 5 1,000-photo benchmark evidence",
            artifact_path=resolved_root / "vision-benchmark.json",
            predicates={
                "ac5_2_status": "PASS",
            },
            validator=_validate_prd5_benchmark_artifact,
        ),
        _check_json_status(
            key="PRD6.AC6_1",
            requirement="PRD 6 tunnel smoke evidence",
            artifact_path=resolved_root / "tunnel-smoke.json",
            predicates={
                "ac6_1_status": "PASS",
            },
            validator=_validate_prd6_tunnel_artifact,
        ),
        _check_json_status(
            key="PRD8.AC8_3",
            requirement="PRD 8 live reel publish evidence",
            artifact_path=resolved_root / "reel-validation.json",
            predicates={
                "status": "published",
                "meta_called": True,
            },
            validator=_validate_prd8_reel_artifact,
        ),
        _check_json_status(
            key="PRD11.AC11_2",
            requirement="PRD 11 production KMS/rotation evidence",
            artifact_path=resolved_root / "hosted-kms-audit.json",
            predicates={
                "ac11_2_status": "PASS",
            },
            validator=_validate_prd11_kms_artifact,
        ),
        _check_json_status(
            key="PRD11.AC11_3",
            requirement="PRD 11 tenant-isolation pen-test evidence",
            artifact_path=resolved_root / "hosted-pen-test.json",
            predicates={
                "ac11_3_status": "PASS",
            },
            validator=_validate_prd11_tenant_artifact,
        ),
        _check_json_status(
            key="PRD11.AC11_5",
            requirement="PRD 11 30-day uptime SLO evidence",
            artifact_path=resolved_root / "hosted-uptime-summary.json",
            predicates={
                "ac11_5_status": "PASS",
            },
            validator=_validate_prd11_slo_artifact,
        ),
        _check_json_status(
            key="PRD12.AC12_1_AC12_4",
            requirement="PRD 12 Lightroom runtime validation on macOS",
            artifact_path=resolved_root / "lightroom-validation-macos.json",
            predicates={
                "publish_service_visible": True,
                "publish_five_photos_ok": True,
            },
            validator=_validate_prd12_runtime_artifact,
        ),
        _check_json_status(
            key="PRD12.AC12_1_AC12_4_WIN",
            requirement="PRD 12 Lightroom runtime validation on Windows",
            artifact_path=resolved_root / "lightroom-validation-windows.json",
            predicates={
                "publish_service_visible": True,
                "publish_five_photos_ok": True,
            },
            validator=_validate_prd12_runtime_artifact,
        ),
        _check_json_status(
            key="PRD12.AC12_5",
            requirement="PRD 12 Adobe plugin validation evidence",
            artifact_path=resolved_root / "adobe-plugin-validation.json",
            predicates={
                "basic_validation_passed": True,
            },
            validator=_validate_prd12_plugin_artifact,
        ),
    ]
    return AcceptanceEvidenceReport(root=resolved_root, checks=checks)


def render_acceptance_evidence_report(report: AcceptanceEvidenceReport) -> str:
    lines = [
        "Acceptance evidence status",
        f"Artifact root: {report.root.as_posix()}",
        f"Passing checks: {report.passed_count}/{report.total_count}",
    ]
    for check in report.checks:
        lines.append(
            f"{check.key}: {check.status} — {check.requirement} ({check.artifact_path.as_posix()})"
        )
        lines.append(f"  {check.summary}")
    lines.append(report.mutation_statement)
    return "\n".join(lines)


def build_acceptance_readiness_report(project_root: Path) -> AcceptanceReadinessReport:
    resolved_root = project_root.expanduser()
    env_path = resolved_root / ".env"
    config_path = resolved_root / "config" / "photo_sources.yaml"
    db_path = resolved_root / "data" / "post_relay.sqlite"
    artifact_root = resolved_root / "artifacts"
    checks = [
        _path_readiness("env_file", env_path, "Private .env file for live provider/tunnel/hosted credentials"),
        _path_readiness("photo_config", config_path, "Private photo_sources.yaml for local roots and vision/tunnel config"),
        _path_readiness("sqlite_db", db_path, "Initialized local SQLite database for drafts and audit rows"),
        _dir_readiness("artifact_root", artifact_root, "Artifact directory for captured JSON evidence"),
        _binary_readiness("ffmpeg", "ffmpeg", "Required for reel/video thumbnail and validation flows"),
        _binary_readiness("ffprobe", "ffprobe", "Required for reel/video metadata validation"),
        _binary_readiness("cloudflared", "cloudflared", "Required for PRD 6 cloudflared tunnel evidence"),
        _anthropic_api_key_readiness(env_path),
        _ngrok_authtoken_readiness(env_path),
        _meta_env_readiness(env_path),
        _photo_count_readiness(db_path),
        _draft_count_readiness(db_path),
        _draft_count_readiness(db_path, post_type="reel"),
        _lightroom_classic_host_readiness(),
        _lightroom_plugin_install_readiness(),
        _hosted_master_key_readiness(env_path),
        _hosted_meta_kms_env_readiness(env_path),
        _hosted_monitor_source_readiness(artifact_root),
    ]
    return AcceptanceReadinessReport(project_root=resolved_root, checks=checks)


def render_acceptance_readiness_report(report: AcceptanceReadinessReport) -> str:
    lines = [
        "Acceptance readiness status",
        f"Project root: {report.project_root.as_posix()}",
        f"Ready checks: {report.ready_count}/{report.total_count}",
    ]
    for check in report.checks:
        lines.append(f"{check.key}: {check.status} — {check.summary}")
    lines.append(report.mutation_statement)
    return "\n".join(lines)


def seed_acceptance_local_evidence(
    project_root: Path,
    *,
    photo_count: int = 1000,
    image_size_px: int = 96,
    reel_duration_seconds: int = 4,
    ffmpeg_path: str = "ffmpeg",
) -> AcceptanceSeedReport:
    if photo_count < 1:
        raise ValueError("photo_count must be at least 1")
    if image_size_px < 32:
        raise ValueError("image_size_px must be at least 32")
    if reel_duration_seconds < 3:
        raise ValueError("reel_duration_seconds must be at least 3")
    resolved_root = project_root.expanduser()
    fixture_root = resolved_root / "data" / "acceptance_seed"
    image_root = fixture_root / "images"
    reel_root = fixture_root / "reel"
    db_path = resolved_root / "data" / "post_relay.sqlite"
    actions: list[SeedAction] = []

    image_root.mkdir(parents=True, exist_ok=True)
    reel_root.mkdir(parents=True, exist_ok=True)
    actions.append(SeedAction("fixture_dirs", "READY", f"Ensured fixture dirs under {fixture_root.as_posix()}"))

    connection = connect_db(db_path)
    initialize_db(connection)

    image_source_id = upsert_photo_source(
        connection,
        PhotoSource(name="acceptance_seed_images", root=image_root, source_type="manual"),
    )
    reel_source_id = upsert_photo_source(
        connection,
        PhotoSource(name="acceptance_seed_reel", root=reel_root, source_type="manual"),
    )

    created_images = 0
    for index in range(1, photo_count + 1):
        photo_path = image_root / f"seed-{index:04d}.jpg"
        if not photo_path.exists():
            _write_seed_image(photo_path, index=index, size=image_size_px)
            created_images += 1
        upsert_scanned_photo(
            connection,
            ScannedMedia(
                path=photo_path,
                source_name="acceptance_seed_images",
                source_type="manual",
                source_confidence=1.0,
                inferred_year=2026,
                media_type="image",
                width=image_size_px,
                height=image_size_px,
                orientation="square",
                aspect_ratio="1:1",
            ),
            image_source_id,
        )
    actions.append(
        SeedAction(
            "image_library",
            "CREATED" if created_images else "READY",
            f"Ensured {photo_count} seeded images in {image_root.as_posix()} ({created_images} newly created)",
        )
    )

    reel_path = reel_root / "seed-reel.mp4"
    if reel_path.exists():
        reel_status = "READY"
    else:
        _write_seed_reel_video(
            reel_path,
            duration_seconds=reel_duration_seconds,
            ffmpeg_path=ffmpeg_path,
        )
        reel_status = "CREATED"
    upsert_scanned_photo(
        connection,
        ScannedMedia(
            path=reel_path,
            source_name="acceptance_seed_reel",
            source_type="manual",
            source_confidence=1.0,
            inferred_year=2026,
            media_type="video",
            width=720,
            height=1280,
            orientation="portrait",
            aspect_ratio="9:16",
            duration_ms=reel_duration_seconds * 1000,
            codec="h264",
            bitrate=1_500_000,
            frame_rate=30.0,
            has_audio=False,
        ),
        reel_source_id,
    )
    actions.append(
        SeedAction(
            "reel_fixture",
            reel_status,
            f"Ensured seeded reel video at {reel_path.as_posix()}",
        )
    )

    carousel_photo_ids = _photo_ids_for_prefix(connection, image_root, limit=min(photo_count, 4))
    if not carousel_photo_ids:
        raise ValueError("Seeded image photo ids could not be resolved from the local SQLite DB.")
    carousel_group_id = _ensure_candidate_group(
        connection,
        title="Acceptance Seed Carousel",
        source_name="acceptance_seed_images",
        source_folder="acceptance-seed-carousel",
        post_type_recommendation="carousel",
        photo_ids=carousel_photo_ids,
    )
    carousel_draft = create_draft_from_candidate(connection, carousel_group_id)
    actions.append(
        SeedAction(
            "carousel_draft",
            "READY",
            f"Ensured seeded carousel draft #{carousel_draft.id} from candidate group #{carousel_group_id}",
        )
    )

    reel_photo_ids = _photo_ids_for_prefix(connection, reel_root, limit=1)
    if len(reel_photo_ids) != 1:
        raise ValueError("Seeded reel photo id could not be resolved from the local SQLite DB.")
    reel_group_id = _ensure_candidate_group(
        connection,
        title="Acceptance Seed Reel",
        source_name="acceptance_seed_reel",
        source_folder="acceptance-seed-reel",
        post_type_recommendation="reel",
        photo_ids=reel_photo_ids,
    )
    reel_draft = create_draft_from_candidate(connection, reel_group_id)
    update_draft_content(
        connection,
        reel_draft.id,
        caption="Acceptance seed reel caption for local PRD 8 audit setup.",
        alt_text="Acceptance seed reel preview.",
    )
    update_draft_status(connection, reel_draft.id, DraftState.READY_TO_PUBLISH.value)
    actions.append(
        SeedAction(
            "reel_draft",
            "READY",
            f"Ensured seeded reel draft #{reel_draft.id} from candidate group #{reel_group_id} in ready_to_publish state",
        )
    )

    connection.commit()
    connection.close()
    return AcceptanceSeedReport(
        project_root=resolved_root,
        fixture_root=fixture_root,
        actions=actions,
    )


def render_acceptance_seed_report(report: AcceptanceSeedReport) -> str:
    lines = [
        "Acceptance local evidence seed",
        f"Project root: {report.project_root.as_posix()}",
        f"Fixture root: {report.fixture_root.as_posix()}",
    ]
    for action in report.actions:
        lines.append(f"{action.key}: {action.status} — {action.summary}")
    lines.append(report.mutation_statement)
    return "\n".join(lines)


def bootstrap_acceptance_local_prerequisites(project_root: Path) -> AcceptanceBootstrapReport:
    resolved_root = project_root.expanduser()
    actions: list[BootstrapAction] = []
    env_example = resolved_root / ".env.example"
    env_path = resolved_root / ".env"
    config_example = resolved_root / "config" / "photo_sources.example.yaml"
    config_path = resolved_root / "config" / "photo_sources.yaml"
    data_dir = resolved_root / "data"
    db_path = data_dir / "post_relay.sqlite"
    artifacts_dir = resolved_root / "artifacts"

    actions.append(_copy_if_missing("env_file", env_example, env_path))
    actions.append(_copy_if_missing("photo_config", config_example, config_path))

    data_dir.mkdir(parents=True, exist_ok=True)
    actions.append(BootstrapAction("data_dir", "READY", f"Ensured local data dir exists ({data_dir.as_posix()})"))

    connection = connect_db(db_path)
    initialize_db(connection)
    actions.append(BootstrapAction("sqlite_db", "READY", f"Initialized local SQLite DB ({db_path.as_posix()})"))

    artifacts_dir.mkdir(parents=True, exist_ok=True)
    actions.append(BootstrapAction("artifact_root", "READY", f"Ensured artifact dir exists ({artifacts_dir.as_posix()})"))

    return AcceptanceBootstrapReport(project_root=resolved_root, actions=actions)


def render_acceptance_bootstrap_report(report: AcceptanceBootstrapReport) -> str:
    lines = [
        "Acceptance bootstrap status",
        f"Project root: {report.project_root.as_posix()}",
    ]
    for action in report.actions:
        lines.append(f"{action.key}: {action.status} — {action.summary}")
    lines.append(report.mutation_statement)
    return "\n".join(lines)


def build_acceptance_next_steps_report(project_root: Path, artifact_root: Path) -> AcceptanceNextStepsReport:
    readiness = build_acceptance_readiness_report(project_root)
    evidence = build_acceptance_evidence_report(artifact_root)
    steps: list[NextStep] = []

    readiness_by_key = {check.key: check for check in readiness.checks}
    evidence_by_key = {check.key: check for check in evidence.checks}

    bootstrap_keys = {"env_file", "photo_config", "sqlite_db", "artifact_root"}
    if any(readiness_by_key[key].status != "READY" for key in bootstrap_keys):
        steps.append(
            NextStep(
                key="bootstrap_local",
                priority=1,
                summary="Create missing non-secret local files, directories, and SQLite state.",
                command=".venv/bin/post-relay acceptance bootstrap-local --project-root .",
            )
        )

    if (
        readiness_by_key["anthropic_api_key"].status != "READY"
        and evidence_by_key["PRD1.AC1_AC2"].status != "PASS"
    ):
        steps.append(
            NextStep(
                key="anthropic_api_key",
                priority=2,
                summary="Populate POST_RELAY_ANTHROPIC_API_KEY, ANTHROPIC_API_KEY, POST_RELAY_ANTHROPIC_AUTH_TOKEN, or ANTHROPIC_AUTH_TOKEN in .env for PRD 1 live-provider benchmark evidence.",
            )
        )
    if (
        readiness_by_key["meta_publish_env"].status != "READY"
        and (
            evidence_by_key["PRD6.AC6_1"].status != "PASS"
            or evidence_by_key["PRD8.AC8_3"].status != "PASS"
        )
    ):
        steps.append(
            NextStep(
                key="meta_publish_env",
                priority=2,
                summary="Populate POST_RELAY_USER_ACCESS_TOKEN or META_ACCESS_TOKEN, plus POST_RELAY_INSTAGRAM_ACCOUNT_ID or INSTAGRAM_ACCOUNT_ID, for PRD 6/8 live Meta evidence.",
            )
        )
    local_seed_keys = ("photos_available", "drafts_available", "reel_drafts_available")
    if any(readiness_by_key[key].status != "READY" for key in local_seed_keys):
        steps.append(
            NextStep(
                key="seed_local_evidence",
                priority=2,
                summary="Seed deterministic local media, candidate groups, and runnable drafts for PRD 1/5/6/8 evidence capture.",
                command=".venv/bin/post-relay acceptance seed-local-evidence --project-root .",
            )
        )
    if readiness_by_key["cloudflared"].status != "READY":
        steps.append(
            NextStep(
                key="cloudflared",
                priority=2,
                summary="Install cloudflared on PATH for PRD 6 tunnel evidence.",
            )
        )
    if readiness_by_key["lightroom_classic_host"].status != "READY":
        lightroom_entitlement = detect_lightroom_classic_entitlement()
        if lightroom_entitlement is not None:
            entitlement_version = (
                f" (Creative Cloud LTRM {lightroom_entitlement.detected_version})"
                if lightroom_entitlement.detected_version
                else ""
            )
            lightroom_host_summary = (
                "Install Lightroom Classic from Creative Cloud on this machine before PRD 12 runtime validation; "
                f"the entitlement is present{entitlement_version}, but no compatible local Lightroom Classic app is installed."
            )
        else:
            lightroom_host_summary = (
                "Install or switch to a local Lightroom Classic host before PRD 12 runtime validation; "
                "the current machine does not have a compatible Lightroom Classic app."
            )
        steps.append(
            NextStep(
                key="lightroom_classic_host",
                priority=2,
                summary=lightroom_host_summary,
            )
        )
    if readiness_by_key["lightroom_plugin_installed"].status != "READY":
        steps.append(
            NextStep(
                key="lightroom_plugin_installed",
                priority=2,
                summary="Install the Lightroom plugin bundle into the default Modules directory before PRD 12 runtime validation.",
                command=".venv/bin/post-relay lightroom install-plugin",
            )
        )
    if readiness_by_key["ngrok_authtoken"].status != "READY":
        steps.append(
            NextStep(
                key="ngrok_authtoken",
                priority=4,
                summary="Optionally populate POST_RELAY_NGROK_AUTHTOKEN or NGROK_AUTHTOKEN in .env if you want ngrok as a PRD 6 fallback provider.",
            )
        )
    if readiness_by_key["hosted_master_key"].status != "READY":
        steps.append(
            NextStep(
                key="hosted_master_key",
                priority=2,
                summary="Populate POST_RELAY_HOSTED_MASTER_KEY in .env for PRD 11 hosted runtime and KMS audit evidence.",
            )
        )
    if readiness_by_key["hosted_meta_kms_env"].status != "READY":
        steps.append(
            NextStep(
                key="hosted_meta_kms_env",
                priority=2,
                summary="Populate POST_RELAY_HOSTED_META_KMS_PROVIDER, POST_RELAY_HOSTED_META_KEY_PROVIDER_REFERENCE, and POST_RELAY_HOSTED_META_KEY_REFERENCES_JSON in .env with reachable non-placeholder KMS key references for PRD 11 external KMS evidence.",
            )
        )
    if readiness_by_key["hosted_monitor_source"].status != "READY":
        discovery_artifact = project_root.expanduser() / "artifacts" / "cloudwatch-health-discovery.json"
        template_command = ".venv/bin/post-relay hosted monitor-source-template --output artifacts/hosted-monitor-source.json"
        if discovery_artifact.is_file():
            discovery_payload = _load_optional_json_artifact(discovery_artifact)
            discovery_scope = _cloudwatch_discovery_scope_suffix(discovery_payload)
            template_command = (
                ".venv/bin/post-relay hosted monitor-source-template --discovery-file "
                "artifacts/cloudwatch-health-discovery.json --output artifacts/hosted-monitor-source.json"
            )
            if _cloudwatch_discovery_has_named_resource_matches(discovery_payload):
                if _cloudwatch_discovery_only_kms_named_matches(discovery_payload):
                    if _cloudwatch_discovery_kms_provenance_is_local_root_management_only(discovery_payload):
                        if _cloudwatch_discovery_has_kms_usage_provenance(discovery_payload):
                            if _cloudwatch_discovery_kms_usage_is_local_root_only(discovery_payload):
                                if _cloudwatch_discovery_kms_bindings_are_root_only(discovery_payload):
                                    summary = (
                                        "Complete a hosted monitor-source attestation before PRD 11 uptime evidence; discovery candidates exist, "
                                        "but the only current Post Relay ownership clue in the named/tag scan is local root-performed KMS management activity, the observed KMS usage is also root-scoped, and the key itself has only a root principal with no grants."
                                    )
                                else:
                                    summary = (
                                        "Complete a hosted monitor-source attestation before PRD 11 uptime evidence; discovery candidates exist, "
                                        "but the only current Post Relay ownership clue in the named/tag scan is local root-performed KMS management activity plus root-scoped KMS usage, and no hosted-service identity has been observed yet."
                                    )
                            else:
                                summary = (
                                    "Complete a hosted monitor-source attestation before PRD 11 uptime evidence; discovery candidates exist, "
                                    "and the only current Post Relay ownership clue in the named/tag scan is local root-performed KMS management activity plus observed KMS usage provenance, but the real hosted uptime source is still not yet confirmed."
                                )
                        else:
                            summary = (
                                "Complete a hosted monitor-source attestation before PRD 11 uptime evidence; discovery candidates exist, "
                                "but the only current Post Relay ownership clue in the named/tag scan is KMS management activity that appears to have been performed locally by root, and no KMS usage provenance has identified the real hosted uptime source yet."
                            )
                    else:
                        summary = (
                            "Complete a hosted monitor-source attestation before PRD 11 uptime evidence; discovery candidates exist, "
                            "but the only current Post Relay ownership clue in the named/tag scan is KMS metadata and the real hosted uptime source is not yet confirmed."
                        )
                else:
                    summary = (
                        "Complete a hosted monitor-source attestation before PRD 11 uptime evidence; discovery candidates exist, "
                        "but the real Post Relay service source is not yet confirmed."
                    )
            elif _cloudwatch_discovery_has_viable_candidates(discovery_payload):
                summary = (
                    "Complete a hosted monitor-source attestation before PRD 11 uptime evidence; discovery candidates exist, "
                    f"but {discovery_scope} show no obvious Post Relay-named deployment resources."
                )
            else:
                summary = (
                    "Complete a hosted monitor-source attestation before PRD 11 uptime evidence; discovery candidates exist, "
                    f"but every current candidate shows an ownership conflict and {discovery_scope} show no obvious Post Relay-named deployment resources."
                )
        else:
            summary = (
                "Generate and complete a hosted monitor-source attestation before PRD 11 uptime evidence; "
                "the real Post Relay CloudWatch source is not yet confirmed."
            )
        steps.append(
            NextStep(
                key="hosted_monitor_source",
                priority=2,
                summary=summary,
                command=template_command,
            )
        )

    first_draft_id = _discover_draft_id(project_root.expanduser() / "data" / "post_relay.sqlite")
    first_reel_draft_id = _discover_draft_id(project_root.expanduser() / "data" / "post_relay.sqlite", post_type="reel")
    generic_draft_arg = str(first_draft_id) if first_draft_id is not None else "<draft-id>"
    reel_draft_arg = str(first_reel_draft_id) if first_reel_draft_id is not None else "<reel-draft-id>"

    evidence_commands = {
        "PRD1.AC1_AC2": f".venv/bin/post-relay analytics llm-benchmark-audit --post-id {generic_draft_arg} --env-file .env --json-out artifacts/llm-benchmark.json --db data/post_relay.sqlite",
        "PRD5.AC5_2": ".venv/bin/post-relay vision benchmark-audit --model vit_b_32 --sample-size 1000 --config config/photo_sources.yaml --json-out artifacts/vision-benchmark.json --db data/post_relay.sqlite",
        "PRD6.AC6_1": f".venv/bin/post-relay tunnel smoke-audit --post-id {generic_draft_arg} --provider cloudflared --json-out artifacts/tunnel-smoke.json --db data/post_relay.sqlite",
        "PRD8.AC8_3": f".venv/bin/post-relay meta reel-publish-audit --post-id {reel_draft_arg} --from-tunnel --env-file .env --json-out artifacts/reel-validation.json --db data/post_relay.sqlite",
        "PRD11.AC11_2": ".venv/bin/post-relay hosted meta-kms-audit --env-file .env --json-out artifacts/hosted-kms-audit.json",
        "PRD12.AC12_5": ".venv/bin/post-relay lightroom validate-plugin",
    }
    for key, check in evidence_by_key.items():
        if check.status == "PASS":
            continue
        summary, command = _build_evidence_next_step(
            key=key,
            requirement=check.requirement,
            default_command=evidence_commands.get(key),
            project_root=project_root.expanduser(),
            artifact_root=artifact_root.expanduser(),
            readiness_by_key=readiness_by_key,
        )
        steps.append(
            NextStep(
                key=key,
                priority=3,
                summary=summary,
                command=command,
            )
        )

    steps.sort(key=lambda step: (step.priority, step.key))
    return AcceptanceNextStepsReport(
        project_root=project_root.expanduser(),
        artifact_root=artifact_root.expanduser(),
        readiness=readiness,
        evidence=evidence,
        steps=steps,
    )


def render_acceptance_next_steps_report(report: AcceptanceNextStepsReport) -> str:
    lines = [
        "Acceptance next steps",
        f"Project root: {report.project_root.as_posix()}",
        f"Artifact root: {report.artifact_root.as_posix()}",
        f"Readiness: {report.readiness.ready_count}/{report.readiness.total_count} ready",
        f"Evidence: {report.evidence.passed_count}/{report.evidence.total_count} passing",
    ]
    if not report.steps:
        lines.append("No outstanding next steps. Readiness and evidence are both complete.")
        return "\n".join(lines)
    for index, step in enumerate(report.steps, start=1):
        lines.append(f"{index}. [{step.key}] {step.summary}")
        if step.command:
            lines.append(f"   Command: {step.command}")
    lines.append("Use docs/plans/external-evidence-runbook.md for the full live-proof capture workflow.")
    lines.append(NO_MUTATION_STATEMENT)
    return "\n".join(lines)


def _build_evidence_next_step(
    *,
    key: str,
    requirement: str,
    default_command: Optional[str],
    project_root: Path,
    artifact_root: Path,
    readiness_by_key: dict[str, ReadinessCheck],
) -> tuple[str, Optional[str]]:
    summary = f"Capture or fix the evidence artifact for {key}: {requirement}."
    command = default_command
    if key == "PRD1.AC1_AC2":
        artifact_payload = _load_optional_json_artifact(artifact_root / "llm-benchmark.json") or {}
        failure_kinds = {str(item) for item in (artifact_payload.get("failure_kinds") or [])}
        if "oauth_not_allowed" in failure_kinds or artifact_payload.get("oauth_not_allowed") is True:
            return (
                "PRD 1 live benchmark evidence is currently using an Anthropic OAuth token that this organization cannot use for API calls. "
                "Provide a real Anthropic API key instead, then rerun the benchmark audit.",
                None,
            )
        if readiness_by_key["anthropic_api_key"].status != "READY":
            return (
                "PRD 1 live benchmark evidence is blocked on a real Anthropic API credential; "
                "populate POST_RELAY_ANTHROPIC_API_KEY, ANTHROPIC_API_KEY, POST_RELAY_ANTHROPIC_AUTH_TOKEN, or ANTHROPIC_AUTH_TOKEN first, then rerun the benchmark audit.",
                None,
            )
    elif key == "PRD6.AC6_1":
        artifact_path = artifact_root / "tunnel-smoke.json"
        artifact_payload = _load_optional_json_artifact(artifact_path)
        failures = [str(item) for item in (artifact_payload or {}).get("failures") or []]
        provider = str((artifact_payload or {}).get("provider") or "cloudflared")
        public_url_prefix = str((artifact_payload or {}).get("public_url_prefix") or "").strip()
        resolution_failure = bool((artifact_payload or {}).get("hostname_resolution_failed")) or (
            (artifact_payload or {}).get("failure_kind") == "dns_resolution"
        ) or any(
            phrase in failure.lower()
            for failure in failures
            for phrase in ("nodename nor servname", "name or service not known", "could not resolve", "temporary failure in name resolution")
        )
        if resolution_failure and provider == "cloudflared":
            if readiness_by_key["ngrok_authtoken"].status == "READY":
                return (
                    f"PRD 6 tunnel smoke already launched a Cloudflare quick tunnel at `{public_url_prefix}`, but the hostname did not resolve from this environment. "
                    "Retry with ngrok as the fallback provider to capture the public-fetch evidence.",
                    default_command.replace("--provider cloudflared", "--provider ngrok") if default_command else None,
                )
            return (
                f"PRD 6 tunnel smoke already launched a Cloudflare quick tunnel at `{public_url_prefix}`, but the hostname did not resolve from this environment. "
                "Retry from a network where `*.trycloudflare.com` resolves, or populate POST_RELAY_NGROK_AUTHTOKEN / NGROK_AUTHTOKEN and rerun the smoke audit with ngrok.",
                None,
            )
    elif key == "PRD11.AC11_3":
        artifact_payload = _load_optional_json_artifact(artifact_root / "hosted-pen-test.json") or {}
        failure_kinds = set(str(item) for item in (artifact_payload.get("failure_kinds") or []))
        attestation_path = artifact_root / "tenant-pen-test-template.md"
        audit_command = ".venv/bin/post-relay hosted tenant-isolation-audit --env-file .env --attestation-file artifacts/tenant-pen-test-template.md --json-out artifacts/hosted-pen-test.json"
        if attestation_path.is_file():
            if "local_checks_failed" in failure_kinds:
                summary = (
                    "Current PRD 11 tenant-isolation artifact shows a failed local isolation check. Inspect "
                    "`artifacts/hosted-pen-test.json`, fix the hosted isolation failure, then rerun the audit."
                )
            elif (
                artifact_payload.get("missing_external_attestation") is True
                or "missing_external_attestation" in failure_kinds
                or artifact_payload.get("incomplete_external_attestation") is True
                or "incomplete_external_attestation" in failure_kinds
            ):
                summary = (
                    "Current PRD 11 tenant-isolation artifact shows incomplete external attestation data. Complete "
                    "`artifacts/tenant-pen-test-template.md` with real assessor/date/scope/findings/evidence fields, "
                    "then rerun the tenant-isolation audit."
                )
            else:
                summary = (
                    "Complete `artifacts/tenant-pen-test-template.md` with real external tenant-isolation assessment notes, "
                    "then rerun the PRD 11 tenant-isolation audit."
                )
            command = audit_command
        else:
            summary = (
                "Generate `artifacts/tenant-pen-test-template.md`, complete it with real external tenant-isolation "
                "assessment notes, then rerun the PRD 11 tenant-isolation audit."
            )
            command = ".venv/bin/post-relay hosted tenant-attestation-template --env-file .env --output artifacts/tenant-pen-test-template.md"
    elif key == "PRD11.AC11_5":
        if readiness_by_key["hosted_monitor_source"].status != "READY":
            discovery_artifact_path = artifact_root / "cloudwatch-health-discovery.json"
            if discovery_artifact_path.is_file():
                discovery_payload = _load_optional_json_artifact(discovery_artifact_path)
                discovery_scope = _cloudwatch_discovery_scope_suffix(discovery_payload)
                if not _cloudwatch_discovery_has_viable_candidates(discovery_payload):
                    if _cloudwatch_discovery_only_kms_named_matches(discovery_payload):
                        if _cloudwatch_discovery_kms_provenance_is_local_root_management_only(discovery_payload):
                            if _cloudwatch_discovery_has_kms_usage_provenance(discovery_payload):
                                if _cloudwatch_discovery_kms_usage_is_local_root_only(discovery_payload):
                                    if _cloudwatch_discovery_kms_bindings_are_root_only(discovery_payload):
                                        return (
                                            f"PRD 11 SLO evidence is blocked because every discovered CloudWatch candidate currently shows an ownership conflict, and the only current Post Relay ownership clue across {discovery_scope} and the named/tag scan is local root-performed KMS management activity; the observed KMS usage is also root-scoped, and the key itself has only a root principal with no grants. "
                                            "Locate the real hosted service or record external ownership evidence in `artifacts/hosted-monitor-source.json` first.",
                                            ".venv/bin/post-relay hosted monitor-source-template --discovery-file artifacts/cloudwatch-health-discovery.json --output artifacts/hosted-monitor-source.json",
                                        )
                                    return (
                                        f"PRD 11 SLO evidence is blocked because every discovered CloudWatch candidate currently shows an ownership conflict, and the only current Post Relay ownership clue across {discovery_scope} and the named/tag scan is local root-performed KMS management activity plus root-scoped KMS usage rather than a hosted-service identity. "
                                        "Locate the real hosted service or record external ownership evidence in `artifacts/hosted-monitor-source.json` first.",
                                        ".venv/bin/post-relay hosted monitor-source-template --discovery-file artifacts/cloudwatch-health-discovery.json --output artifacts/hosted-monitor-source.json",
                                    )
                                return (
                                    f"PRD 11 SLO evidence is blocked because every discovered CloudWatch candidate currently shows an ownership conflict, and the only current Post Relay ownership clue across {discovery_scope} and the named/tag scan is local root-performed KMS management activity plus observed KMS usage provenance rather than a confirmed hosted uptime source. "
                                    "Locate the real hosted service or record external ownership evidence in `artifacts/hosted-monitor-source.json` first.",
                                    ".venv/bin/post-relay hosted monitor-source-template --discovery-file artifacts/cloudwatch-health-discovery.json --output artifacts/hosted-monitor-source.json",
                                )
                            return (
                                f"PRD 11 SLO evidence is blocked because every discovered CloudWatch candidate currently shows an ownership conflict, and the only current Post Relay ownership clue across {discovery_scope} and the named/tag scan is KMS management activity that appears to have been performed locally by root with no observed KMS usage provenance identifying a hosted service. "
                                "Locate the real hosted service or record external ownership evidence in `artifacts/hosted-monitor-source.json` first.",
                                ".venv/bin/post-relay hosted monitor-source-template --discovery-file artifacts/cloudwatch-health-discovery.json --output artifacts/hosted-monitor-source.json",
                            )
                        return (
                            f"PRD 11 SLO evidence is blocked because every discovered CloudWatch candidate currently shows an ownership conflict, and the only current Post Relay ownership clue across {discovery_scope} and the named/tag scan is KMS metadata rather than a confirmed uptime source. "
                            "Locate the real hosted service or record external ownership evidence in `artifacts/hosted-monitor-source.json` first.",
                            ".venv/bin/post-relay hosted monitor-source-template --discovery-file artifacts/cloudwatch-health-discovery.json --output artifacts/hosted-monitor-source.json",
                        )
                    return (
                        f"PRD 11 SLO evidence is blocked because every discovered CloudWatch candidate currently shows an ownership conflict and no obvious Post Relay-named deployment resources were found across {discovery_scope}. "
                        "Locate the real hosted service or record external ownership evidence in `artifacts/hosted-monitor-source.json` first.",
                        ".venv/bin/post-relay hosted monitor-source-template --discovery-file artifacts/cloudwatch-health-discovery.json --output artifacts/hosted-monitor-source.json",
                    )
                return (
                    "PRD 11 SLO evidence is blocked on confirming which discovered CloudWatch candidate is the real Post Relay service. "
                    "Complete `artifacts/hosted-monitor-source.json` with ownership evidence first.",
                    ".venv/bin/post-relay hosted monitor-source-template --discovery-file artifacts/cloudwatch-health-discovery.json --output artifacts/hosted-monitor-source.json",
                )
            return (
                "PRD 11 SLO evidence is blocked on identifying and attesting the real Post Relay CloudWatch source. "
                "Discover candidates, then complete `artifacts/hosted-monitor-source.json` first.",
                ".venv/bin/post-relay hosted discover-cloudwatch-health --all-enabled-regions",
            )
        artifact_payload = _load_optional_json_artifact(artifact_root / "hosted-uptime-summary.json") or {}
        failure_kinds = set(str(item) for item in (artifact_payload.get("failure_kinds") or []))
        monitor_export_path = project_root / "monitor-export.json"
        monitor_template_path = artifact_root / "monitor-export.template.json"
        audit_command = _build_hosted_monitor_source_slo_command(artifact_root) or ".venv/bin/post-relay hosted import-health-observations --input-file monitor-export.json --db data/hosted.sqlite && .venv/bin/post-relay hosted slo-audit --db data/hosted.sqlite --window-days 30 --json-out artifacts/hosted-uptime-summary.json"
        discovery_command = ".venv/bin/post-relay hosted discover-cloudwatch-health --all-enabled-regions"
        if monitor_export_path.is_file():
            if (
                artifact_payload.get("missing_health_observations") is True
                or "missing_health_observations" in failure_kinds
                or artifact_payload.get("missing_latest_import") is True
                or "missing_latest_import" in failure_kinds
            ):
                summary = (
                    "Current PRD 11 SLO artifact still has no imported 30-day monitor observations/provenance. "
                    "Import real monitor-export.json data, then rerun the SLO audit."
                )
            elif (
                artifact_payload.get("insufficient_coverage_span") is True
                or "insufficient_coverage_span" in failure_kinds
            ):
                coverage_span_days = float(artifact_payload.get("coverage_span_days") or 0.0)
                summary = (
                    f"Current PRD 11 SLO artifact covers only {coverage_span_days:.2f} days. Import a full 30-day "
                    "monitor export, then rerun the SLO audit."
                )
            else:
                summary = "Import real 30-day monitor-export.json data, then rerun the PRD 11 SLO audit."
            command = audit_command
        elif monitor_template_path.is_file():
            if (
                artifact_payload.get("missing_health_observations") is True
                or "missing_health_observations" in failure_kinds
                or artifact_payload.get("missing_latest_import") is True
                or "missing_latest_import" in failure_kinds
            ):
                summary = (
                    "Current PRD 11 SLO artifact shows no imported 30-day monitor observations yet. Use the confirmed "
                    "hosted monitor source to export/import real 30-day data, then rerun the SLO audit."
                )
                command = audit_command
            else:
                summary = (
                    "Copy `artifacts/monitor-export.template.json` to `monitor-export.json`, replace the placeholder rows "
                    "with real 30-day monitor data (for example via `hosted export-cloudwatch-health`), then rerun the PRD 11 SLO audit."
                )
                command = "cp artifacts/monitor-export.template.json monitor-export.json"
        else:
            summary = (
                "Prepare the monitor export template, fill it with real 30-day monitor data, then rerun the PRD 11 SLO audit."
            )
            command = ".venv/bin/post-relay acceptance prepare-external-evidence --project-root . --artifact-root artifacts --env-file .env"
    elif key == "PRD12.AC12_1_AC12_4":
        if readiness_by_key["lightroom_classic_host"].status != "READY":
            return (
                "PRD 12 macOS runtime evidence is blocked on a compatible local Lightroom Classic host; "
                "install or switch to Lightroom Classic first, then rerun readiness-status and the macOS runtime audit.",
                None,
            )
        attestation_path = artifact_root / "lightroom-attestation-macos.json"
        audit_command = ".venv/bin/post-relay lightroom runtime-audit --platform macos --attestation-file artifacts/lightroom-attestation-macos.json --json-out artifacts/lightroom-validation-macos.json"
        if attestation_path.is_file():
            summary = (
                "Complete `artifacts/lightroom-attestation-macos.json` with real Lightroom UI/runtime evidence "
                "(`attested_by`, `tested_photo_count>=5`, `evidence_reference`), then rerun the macOS runtime audit."
            )
            command = audit_command
        else:
            summary = (
                "Generate `artifacts/lightroom-attestation-macos.json`, complete it with real Lightroom UI/runtime "
                "evidence, then rerun the macOS runtime audit."
            )
            command = ".venv/bin/post-relay lightroom runtime-attestation-template --platform macos --output artifacts/lightroom-attestation-macos.json"
    elif key == "PRD12.AC12_1_AC12_4_WIN":
        if os.name != "nt":
            return (
                "PRD 12 Windows runtime evidence must be captured on a Windows machine with Lightroom Classic installed; "
                "complete the Windows attestation and runtime audit there.",
                None,
            )
        attestation_path = artifact_root / "lightroom-attestation-windows.json"
        audit_command = ".venv/bin/post-relay lightroom runtime-audit --platform windows --attestation-file artifacts/lightroom-attestation-windows.json --json-out artifacts/lightroom-validation-windows.json"
        if attestation_path.is_file():
            summary = (
                "Complete `artifacts/lightroom-attestation-windows.json` with real Lightroom UI/runtime evidence "
                "(`attested_by`, `tested_photo_count>=5`, `evidence_reference`), then rerun the Windows runtime audit."
            )
            command = audit_command
        else:
            summary = (
                "Generate `artifacts/lightroom-attestation-windows.json`, complete it with real Lightroom UI/runtime "
                "evidence, then rerun the Windows runtime audit."
            )
            command = ".venv/bin/post-relay lightroom runtime-attestation-template --platform windows --output artifacts/lightroom-attestation-windows.json"
    elif key == "PRD8.AC8_3":
        if readiness_by_key["meta_publish_env"].status != "READY":
            return (
                "PRD 8 live reel publish evidence is blocked on real Meta publish credentials; "
                "populate POST_RELAY_USER_ACCESS_TOKEN or META_ACCESS_TOKEN plus POST_RELAY_INSTAGRAM_ACCOUNT_ID or INSTAGRAM_ACCOUNT_ID first, then rerun the reel publish audit.",
                None,
            )
    return summary, command


def _load_optional_json_artifact(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _hosted_monitor_source_failures(payload: dict[str, Any], *, source_path: Path) -> list[str]:
    failures: list[str] = []
    for field_name in (
        "service_name",
        "confirmed_by",
        "checked_at",
        "selection_reason",
        "source_type",
        "region_name",
        "namespace",
        "metric_name",
        "statistic",
        "selected_candidate_instance_id",
        "evidence_reference",
    ):
        value = payload.get(field_name)
        if not isinstance(value, str) or not value.strip():
            failures.append(f"{field_name} is missing")
    dimensions = payload.get("dimensions")
    if not isinstance(dimensions, list) or not dimensions:
        failures.append("dimensions are missing")
    template_instructions = payload.get("template_instructions")
    if template_instructions:
        failures.append("template_instructions are still present")
    evidence_reference = payload.get("evidence_reference")
    if isinstance(evidence_reference, str) and evidence_reference.strip():
        reference_path = Path(evidence_reference)
        if not reference_path.is_absolute():
            reference_path = source_path.parent / reference_path
        if not reference_path.is_file():
            failures.append("evidence_reference does not point to an existing local file")
    return failures


def _build_hosted_monitor_source_slo_command(artifact_root: Path) -> str | None:
    payload = _load_optional_json_artifact(artifact_root / "hosted-monitor-source.json")
    if payload is None:
        return None
    failures = _hosted_monitor_source_failures(payload, source_path=artifact_root / "hosted-monitor-source.json")
    if failures:
        return None
    dimensions = payload.get("dimensions") or []
    dimension_args: list[str] = []
    for item in dimensions:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name") or "").strip()
        value = str(item.get("Value") or "").strip()
        if not name or not value:
            continue
        dimension_args.extend(["--dimension", f"{name}={value}"])
    if not dimension_args:
        return None
    namespace = str(payload.get("namespace") or "AWS/EC2").strip()
    metric_name = str(payload.get("metric_name") or "StatusCheckFailed").strip()
    region_name = str(payload.get("region_name") or "").strip()
    statistic = str(payload.get("statistic") or "Maximum").strip()
    period_seconds = int(payload.get("period_seconds") or 1800)
    fail_when_above = payload.get("fail_when_above")
    fail_when_above_value = "0" if fail_when_above in (None, "") else str(fail_when_above)
    command = [
        ".venv/bin/post-relay",
        "hosted",
        "cloudwatch-slo-audit",
        "--namespace",
        namespace,
        "--metric-name",
        metric_name,
        *dimension_args,
        "--region",
        region_name,
        "--window-days",
        "30",
        "--period-seconds",
        str(period_seconds),
        "--statistic",
        statistic,
        "--fail-when-above",
        fail_when_above_value,
        "--output-file",
        "monitor-export.json",
        "--db",
        "data/hosted.sqlite",
        "--json-out",
        "artifacts/hosted-uptime-summary.json",
    ]
    return " ".join(command)


def _check_json_status(
    *,
    key: str,
    requirement: str,
    artifact_path: Path,
    predicates: dict[str, Any],
    validator=None,
) -> EvidenceCheck:
    if not artifact_path.is_file():
        return EvidenceCheck(
            key=key,
            requirement=requirement,
            status="MISSING",
            artifact_path=artifact_path,
            summary="Artifact file is missing.",
        )
    try:
        payload = json.loads(artifact_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return EvidenceCheck(
            key=key,
            requirement=requirement,
            status="INVALID",
            artifact_path=artifact_path,
            summary=f"Artifact could not be parsed as JSON: {error}",
        )
    failures: list[str] = []
    for field_name, expected in predicates.items():
        actual = payload.get(field_name)
        if actual != expected:
            failures.append(f"{field_name}={actual!r} (expected {expected!r})")
    if validator is not None:
        failures.extend(validator(payload))
    if failures:
        return EvidenceCheck(
            key=key,
            requirement=requirement,
            status="FAIL",
            artifact_path=artifact_path,
            summary="; ".join(failures),
        )
    return EvidenceCheck(
        key=key,
        requirement=requirement,
        status="PASS",
        artifact_path=artifact_path,
        summary="Artifact satisfies the expected structured evidence fields.",
    )


def _validate_prd1_benchmark_artifact(payload: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    failure_kinds = payload.get("failure_kinds") or []
    if payload.get("missing_api_key") is True:
        failures.append("missing_api_key is true")
    if "missing_api_key" in failure_kinds:
        failures.append("failure_kinds includes 'missing_api_key'")
    if payload.get("invalid_api_key") is True:
        failures.append("invalid_api_key is true")
    if "invalid_api_key" in failure_kinds:
        failures.append("failure_kinds includes 'invalid_api_key'")
    if payload.get("oauth_not_allowed") is True:
        failures.append("oauth_not_allowed is true")
    if "oauth_not_allowed" in failure_kinds:
        failures.append("failure_kinds includes 'oauth_not_allowed'")
    if not payload.get("benchmark_run_id"):
        failures.append("benchmark_run_id is missing")
    generation_ids = payload.get("generation_ids") or []
    if len(generation_ids) < 3:
        failures.append("generation_ids has fewer than 3 items")
    if not payload.get("model"):
        failures.append("model is missing")
    prompt_hashes = payload.get("prompt_hashes") or []
    if len(prompt_hashes) < 3:
        failures.append("prompt_hashes has fewer than 3 items")
    if int(payload.get("successful_generation_count") or 0) < 3:
        failures.append("successful_generation_count is below 3")
    if int(payload.get("repeated_prompt_generation_count") or 0) < 2:
        failures.append("repeated_prompt_generation_count is below 2")
    if payload.get("repeated_prompt_cache_hit_rate") is None:
        failures.append("repeated_prompt_cache_hit_rate is missing")
    if payload.get("latency_p95_ms") is None:
        failures.append("latency_p95_ms is missing")
    if payload.get("latency_p95_ms") is not None and int(payload["latency_p95_ms"]) >= 8000:
        failures.append("latency_p95_ms is not below 8000")
    if payload.get("repeated_prompt_cache_hit_rate") is not None and float(payload["repeated_prompt_cache_hit_rate"]) <= 0.70:
        failures.append("repeated_prompt_cache_hit_rate is not above 0.70")
    if payload.get("failures"):
        failures.append("failures is not empty")
    return failures


def _validate_prd5_benchmark_artifact(payload: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    if not payload.get("benchmark_run_id"):
        failures.append("benchmark_run_id is missing")
    if int(payload.get("requested_sample_size") or 0) < 1000:
        failures.append("requested_sample_size is below 1000")
    if int(payload.get("benchmarked_photo_count") or 0) < 1000:
        failures.append("benchmarked_photo_count is below 1000")
    if payload.get("photos_per_second") is None:
        failures.append("photos_per_second is missing")
    if payload.get("meets_prd_target") is not True:
        failures.append("meets_prd_target is not true")
    if payload.get("failures"):
        failures.append("failures is not empty")
    return failures


def _validate_prd6_tunnel_artifact(payload: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    if payload.get("hostname_resolution_failed") is True:
        failures.append("hostname_resolution_failed is true")
    if payload.get("failure_kind") == "dns_resolution":
        failures.append("failure_kind is 'dns_resolution'")
    if not payload.get("smoke_run_id"):
        failures.append("smoke_run_id is missing")
    if not payload.get("provider"):
        failures.append("provider is missing")
    if not payload.get("public_url_prefix"):
        failures.append("public_url_prefix is missing")
    if not payload.get("media_url"):
        failures.append("media_url is missing")
    if payload.get("http_status") != 200:
        failures.append(f"http_status={payload.get('http_status')!r} (expected 200)")
    if not payload.get("content_type"):
        failures.append("content_type is missing")
    if int(payload.get("content_length") or 0) <= 0:
        failures.append("content_length is not positive")
    if not payload.get("content_sha256"):
        failures.append("content_sha256 is missing")
    if payload.get("launch_within_target") is not True:
        failures.append("launch_within_target is not true")
    if payload.get("failures"):
        failures.append("failures is not empty")
    return failures


def _validate_prd8_reel_artifact(payload: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    failure_kinds = payload.get("failure_kinds") or []
    if payload.get("missing_access_token") is True:
        failures.append("missing_access_token is true")
    if "missing_access_token" in failure_kinds:
        failures.append("failure_kinds includes 'missing_access_token'")
    if payload.get("missing_instagram_account_id") is True:
        failures.append("missing_instagram_account_id is true")
    if "missing_instagram_account_id" in failure_kinds:
        failures.append("failure_kinds includes 'missing_instagram_account_id'")
    if payload.get("missing_meta_credentials") is True:
        failures.append("missing_meta_credentials is true")
    if "missing_meta_credentials" in failure_kinds:
        failures.append("failure_kinds includes 'missing_meta_credentials'")
    if not payload.get("validation_run_id"):
        failures.append("validation_run_id is missing")
    if not payload.get("source_mode"):
        failures.append("source_mode is missing")
    if payload.get("meta_called") is not True:
        failures.append("meta_called is not true")
    if not payload.get("container_id"):
        failures.append("container_id is missing")
    if not payload.get("status_code"):
        failures.append("status_code is missing")
    if not payload.get("published_media_id"):
        failures.append("published_media_id is missing")
    if int(payload.get("poll_attempts") or 0) < 1:
        failures.append("poll_attempts is below 1")
    if int(payload.get("elapsed_seconds") or 0) < 1:
        failures.append("elapsed_seconds is below 1")
    if not payload.get("video_url_sha256"):
        failures.append("video_url_sha256 is missing")
    if not payload.get("caption_sha256"):
        failures.append("caption_sha256 is missing")
    if payload.get("source_mode") not in {"tunnel", "staged_r2", "explicit_url"}:
        failures.append("source_mode is invalid")
    if payload.get("failures"):
        failures.append("failures is not empty")
    return failures


def _validate_prd11_kms_artifact(payload: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    if payload.get("kms_backed") is not True:
        failures.append("kms_backed is not true")
    if payload.get("kms_round_trip_verified") is not True:
        failures.append("kms_round_trip_verified is not true")
    if not payload.get("provider_reference"):
        failures.append("provider_reference is missing")
    if not bool((payload.get("rotation_compliance") or {}).get("compliant")):
        failures.append("rotation_compliance.compliant is not true")
    if not payload.get("available_provider_versions"):
        failures.append("available_provider_versions is empty")
    verified_provider_versions = payload.get("verified_provider_versions") or []
    if not verified_provider_versions:
        failures.append("verified_provider_versions is empty")
    provider_references = payload.get("available_provider_references") or {}
    if any("123456789012" in str(value) for value in provider_references.values()):
        failures.append("available_provider_references still contain placeholder AWS account id 123456789012")
    if payload.get("failures"):
        failures.append("failures is not empty")
    return failures


def _validate_prd11_tenant_artifact(payload: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    failure_kinds = payload.get("failure_kinds") or []
    if payload.get("missing_external_attestation") is True:
        failures.append("missing_external_attestation is true")
    if "missing_external_attestation" in failure_kinds:
        failures.append("failure_kinds includes 'missing_external_attestation'")
    if payload.get("incomplete_external_attestation") is True:
        failures.append("incomplete_external_attestation is true")
    if "incomplete_external_attestation" in failure_kinds:
        failures.append("failure_kinds includes 'incomplete_external_attestation'")
    if "local_checks_failed" in failure_kinds:
        failures.append("failure_kinds includes 'local_checks_failed'")
    if payload.get("local_checks_passed") is not True:
        failures.append("local_checks_passed is not true")
    if payload.get("external_attestation_present") is not True:
        failures.append("external_attestation_present is not true")
    if not payload.get("external_attestation_sha256"):
        failures.append("external_attestation_sha256 is missing")
    attestation_fields = payload.get("external_attestation_fields") or {}
    if not attestation_fields.get("assessor_firm"):
        failures.append("external_attestation_fields.assessor_firm is missing")
    if not attestation_fields.get("assessment_date"):
        failures.append("external_attestation_fields.assessment_date is missing")
    if not attestation_fields.get("evidence_reference"):
        failures.append("external_attestation_fields.evidence_reference is missing")
    if not attestation_fields.get("conclusion"):
        failures.append("external_attestation_fields.conclusion is missing")
    if not payload.get("external_attestation_evidence_sha256"):
        failures.append("external_attestation_evidence_sha256 is missing")
    if payload.get("external_attestation_failures"):
        failures.append("external_attestation_failures is not empty")
    if payload.get("failures"):
        failures.append("failures is not empty")
    return failures


def _validate_prd11_slo_artifact(payload: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    failure_kinds = payload.get("failure_kinds") or []
    if payload.get("missing_health_observations") is True:
        failures.append("missing_health_observations is true")
    if "missing_health_observations" in failure_kinds:
        failures.append("failure_kinds includes 'missing_health_observations'")
    if payload.get("insufficient_coverage_span") is True:
        failures.append("insufficient_coverage_span is true")
    if "insufficient_coverage_span" in failure_kinds:
        failures.append("failure_kinds includes 'insufficient_coverage_span'")
    if payload.get("missing_latest_import") is True:
        failures.append("missing_latest_import is true")
    if "missing_latest_import" in failure_kinds:
        failures.append("failure_kinds includes 'missing_latest_import'")
    if "incomplete_latest_import" in failure_kinds:
        failures.append("failure_kinds includes 'incomplete_latest_import'")
    if "availability_below_target" in failure_kinds:
        failures.append("failure_kinds includes 'availability_below_target'")
    if int(payload.get("total_checks") or 0) <= 0:
        failures.append("total_checks is not positive")
    if float(payload.get("coverage_span_days") or 0.0) < 29.0:
        failures.append("coverage_span_days is below 29.0")
    if payload.get("latest_observation") is None:
        failures.append("latest_observation is missing")
    if float(payload.get("observed_availability") or 0.0) < 0.995:
        failures.append("observed_availability is below 0.995")
    latest_import = payload.get("latest_import") or {}
    if not latest_import.get("source_path"):
        failures.append("latest_import.source_path is missing")
    if not latest_import.get("source_sha256"):
        failures.append("latest_import.source_sha256 is missing")
    if int(latest_import.get("imported_count") or 0) <= 0:
        failures.append("latest_import.imported_count is not positive")
    if not latest_import.get("imported_at"):
        failures.append("latest_import.imported_at is missing")
    if payload.get("failures"):
        failures.append("failures is not empty")
    return failures


def _validate_prd12_runtime_artifact(payload: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    if not payload.get("detected_runtime_host_platform"):
        failures.append("detected_runtime_host_platform is missing")
    if payload.get("detected_runtime_host_matches_requested_platform") is not True:
        failures.append("detected_runtime_host_matches_requested_platform is not true")
    if payload.get("detected_runtime_host_matches_requested_platform") is False:
        failures.append(
            f"requested runtime platform does not match current host platform {payload.get('detected_runtime_host_platform')!r}"
        )
    if payload.get("detected_lightroom_supported_for_plugin_sdk") is False:
        failures.append("detected_lightroom_supported_for_plugin_sdk is false")
        product_variant = payload.get("detected_lightroom_product_variant")
        if product_variant:
            failures.append(f"detected_lightroom_product_variant is {product_variant!r}")
    if payload.get("installed_bundle_present") is not True:
        failures.append("installed_bundle_present is not true")
    if payload.get("plugin_bundle_valid") is not True:
        failures.append("plugin_bundle_valid is not true")
    if payload.get("attestation_present") is not True:
        failures.append("attestation_present is not true")
    if not payload.get("attestation_sha256"):
        failures.append("attestation_sha256 is missing")
    if not payload.get("attestation_checked_at"):
        failures.append("attestation_checked_at is missing")
    if not payload.get("attestation_attested_by"):
        failures.append("attestation_attested_by is missing")
    if not payload.get("attestation_lightroom_version"):
        failures.append("attestation_lightroom_version is missing")
    if int(payload.get("attestation_tested_photo_count") or 0) < 5:
        failures.append("attestation_tested_photo_count is below 5")
    if not payload.get("attestation_evidence_reference"):
        failures.append("attestation_evidence_reference is missing")
    if not payload.get("attestation_evidence_sha256"):
        failures.append("attestation_evidence_sha256 is missing")
    if payload.get("attestation_failures"):
        failures.append("attestation_failures is not empty")
    if payload.get("errors"):
        failures.append("errors is not empty")
    return failures


def _validate_prd12_plugin_artifact(payload: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    if not payload.get("plugin_root"):
        failures.append("plugin_root is missing")
    if payload.get("errors"):
        failures.append("errors is not empty")
    return failures


def _path_readiness(key: str, path: Path, summary: str) -> ReadinessCheck:
    return ReadinessCheck(
        key=key,
        status="READY" if path.is_file() else "MISSING",
        summary=f"{summary} ({path.as_posix()})",
    )


def _dir_readiness(key: str, path: Path, summary: str) -> ReadinessCheck:
    return ReadinessCheck(
        key=key,
        status="READY" if path.is_dir() else "MISSING",
        summary=f"{summary} ({path.as_posix()})",
    )


def _binary_readiness(key: str, binary_name: str, summary: str) -> ReadinessCheck:
    resolved = shutil.which(binary_name)
    status = "READY" if resolved else "MISSING"
    suffix = resolved or f"{binary_name} not found on PATH"
    return ReadinessCheck(key=key, status=status, summary=f"{summary} ({suffix})")


def _env_key_readiness(key: str, env_path: Path, env_name: str, summary: str) -> ReadinessCheck:
    values = {**_read_env_file(env_path), **os.environ}
    status = "READY" if values.get(env_name) else "MISSING"
    return ReadinessCheck(key=key, status=status, summary=f"{summary} ({env_name})")


def _ngrok_authtoken_readiness(env_path: Path) -> ReadinessCheck:
    values = {**_read_env_file(env_path), **os.environ}
    token = str(values.get("POST_RELAY_NGROK_AUTHTOKEN") or values.get("NGROK_AUTHTOKEN") or "").strip()
    status = "READY" if token else "MISSING"
    summary = "Optional fallback for PRD 6 ngrok tunnel runs (POST_RELAY_NGROK_AUTHTOKEN or NGROK_AUTHTOKEN)"
    return ReadinessCheck(key="ngrok_authtoken", status=status, summary=summary)


def _env_keys_readiness(key: str, env_path: Path, env_names: tuple[str, ...], summary: str) -> ReadinessCheck:
    values = {**_read_env_file(env_path), **os.environ}
    missing = [name for name in env_names if not values.get(name)]
    if missing:
        return ReadinessCheck(
            key=key,
            status="MISSING",
            summary=f"{summary} (missing: {', '.join(missing)})",
        )
    return ReadinessCheck(
        key=key,
        status="READY",
        summary=f"{summary} ({', '.join(env_names)})",
    )


def _hosted_master_key_readiness(env_path: Path) -> ReadinessCheck:
    values = {**_read_env_file(env_path), **os.environ}
    value = str(values.get("POST_RELAY_HOSTED_MASTER_KEY") or "").strip()
    if not value:
        return ReadinessCheck(
            key="hosted_master_key",
            status="MISSING",
            summary="Required for PRD 11 hosted runtime and KMS evidence (POST_RELAY_HOSTED_MASTER_KEY)",
        )
    if value.lower() in {"local-hosted-master-key", "file-master-key", "test-master-key", "changeme"}:
        return ReadinessCheck(
            key="hosted_master_key",
            status="MISSING",
            summary="Required for PRD 11 hosted runtime and KMS evidence (POST_RELAY_HOSTED_MASTER_KEY is still a placeholder value)",
        )
    return ReadinessCheck(
        key="hosted_master_key",
        status="READY",
        summary="Required for PRD 11 hosted runtime and KMS evidence (POST_RELAY_HOSTED_MASTER_KEY)",
    )


def _hosted_meta_kms_env_readiness(env_path: Path) -> ReadinessCheck:
    values = {**_read_env_file(env_path), **os.environ}
    required = (
        "POST_RELAY_HOSTED_META_KMS_PROVIDER",
        "POST_RELAY_HOSTED_META_KEY_PROVIDER_REFERENCE",
        "POST_RELAY_HOSTED_META_KEY_REFERENCES_JSON",
    )
    missing = [name for name in required if not values.get(name)]
    if missing:
        return ReadinessCheck(
            key="hosted_meta_kms_env",
            status="MISSING",
            summary="Required for PRD 11 external KMS audit evidence (missing: " + ", ".join(missing) + ")",
        )
    refs_json = str(values.get("POST_RELAY_HOSTED_META_KEY_REFERENCES_JSON") or "")
    placeholder_failures: list[str] = []
    if str(values.get("POST_RELAY_HOSTED_META_KMS_PROVIDER") or "").strip() != "aws_kms":
        placeholder_failures.append("POST_RELAY_HOSTED_META_KMS_PROVIDER must be aws_kms")
    if "123456789012" in refs_json:
        placeholder_failures.append("POST_RELAY_HOSTED_META_KEY_REFERENCES_JSON still uses placeholder AWS account id 123456789012")
    if placeholder_failures:
        return ReadinessCheck(
            key="hosted_meta_kms_env",
            status="MISSING",
            summary="Required for PRD 11 external KMS audit evidence (" + "; ".join(placeholder_failures) + ")",
        )
    return ReadinessCheck(
        key="hosted_meta_kms_env",
        status="READY",
        summary=(
            "Required for PRD 11 external KMS audit evidence "
            f"({', '.join(required)} present; real audit still requires reachable non-placeholder KMS key references)"
        ),
    )


def _meta_env_readiness(env_path: Path) -> ReadinessCheck:
    file_values = _read_env_file(env_path)
    values = {**file_values, **os.environ}
    access_token = str(values.get("POST_RELAY_USER_ACCESS_TOKEN") or values.get("META_ACCESS_TOKEN") or "").strip()
    instagram_account_id = str(
        values.get("POST_RELAY_INSTAGRAM_ACCOUNT_ID") or values.get("INSTAGRAM_ACCOUNT_ID") or ""
    ).strip()
    missing: list[str] = []
    blank: list[str] = []
    if not access_token:
        if _has_blank_value(file_values, os.environ, "POST_RELAY_USER_ACCESS_TOKEN", "META_ACCESS_TOKEN"):
            blank.append("POST_RELAY_USER_ACCESS_TOKEN or META_ACCESS_TOKEN")
        else:
            missing.append("POST_RELAY_USER_ACCESS_TOKEN or META_ACCESS_TOKEN")
    if not instagram_account_id:
        if _has_blank_value(file_values, os.environ, "POST_RELAY_INSTAGRAM_ACCOUNT_ID", "INSTAGRAM_ACCOUNT_ID"):
            blank.append("POST_RELAY_INSTAGRAM_ACCOUNT_ID or INSTAGRAM_ACCOUNT_ID")
        else:
            missing.append("POST_RELAY_INSTAGRAM_ACCOUNT_ID or INSTAGRAM_ACCOUNT_ID")
    if missing or blank:
        details = [*missing, *(f"{label} is configured but blank" for label in blank)]
        return ReadinessCheck(
            key="meta_publish_env",
            status="MISSING",
            summary="Required for PRD 6/8 live Meta publish evidence (" + "; ".join(details) + ")",
        )
    placeholder_failures: list[str] = []
    if access_token.lower() in {"test-token", "secret-token", "your-token-here", "changeme"}:
        placeholder_failures.append("POST_RELAY_USER_ACCESS_TOKEN / META_ACCESS_TOKEN is still a placeholder value")
    if not instagram_account_id.isdigit():
        placeholder_failures.append(
            "POST_RELAY_INSTAGRAM_ACCOUNT_ID / INSTAGRAM_ACCOUNT_ID must be a numeric Instagram account id"
        )
    if placeholder_failures:
        return ReadinessCheck(
            key="meta_publish_env",
            status="MISSING",
            summary="Required for PRD 6/8 live Meta publish evidence (" + "; ".join(placeholder_failures) + ")",
        )
    return ReadinessCheck(
        key="meta_publish_env",
        status="READY",
        summary="Required for PRD 6/8 live Meta publish evidence (Meta token + IG account id present)",
    )


def _anthropic_api_key_readiness(env_path: Path) -> ReadinessCheck:
    file_values = _read_env_file(env_path)
    values = {**file_values, **os.environ}
    api_key = str(values.get("POST_RELAY_ANTHROPIC_API_KEY") or values.get("ANTHROPIC_API_KEY") or "").strip()
    auth_token = str(values.get("POST_RELAY_ANTHROPIC_AUTH_TOKEN") or values.get("ANTHROPIC_AUTH_TOKEN") or "").strip()
    if not api_key and not auth_token:
        if _has_blank_value(
            file_values,
            os.environ,
            "POST_RELAY_ANTHROPIC_API_KEY",
            "ANTHROPIC_API_KEY",
            "POST_RELAY_ANTHROPIC_AUTH_TOKEN",
            "ANTHROPIC_AUTH_TOKEN",
        ):
            summary = (
                "Required for PRD 1 real-provider benchmark "
                "(POST_RELAY_ANTHROPIC_API_KEY, ANTHROPIC_API_KEY, POST_RELAY_ANTHROPIC_AUTH_TOKEN, or ANTHROPIC_AUTH_TOKEN is configured but blank)"
            )
        else:
            summary = (
                "Required for PRD 1 real-provider benchmark "
                "(POST_RELAY_ANTHROPIC_API_KEY, ANTHROPIC_API_KEY, POST_RELAY_ANTHROPIC_AUTH_TOKEN, or ANTHROPIC_AUTH_TOKEN)"
            )
        return ReadinessCheck(
            key="anthropic_api_key",
            status="MISSING",
            summary=summary,
        )
    if api_key and api_key.lower() in {"sk-ant-test", "test-key", "your-key-here", "changeme"}:
        return ReadinessCheck(
            key="anthropic_api_key",
            status="MISSING",
            summary="Required for PRD 1 real-provider benchmark (POST_RELAY_ANTHROPIC_API_KEY / ANTHROPIC_API_KEY is still a placeholder value)",
        )
    if auth_token and auth_token.lower() in {"sk-ant-oat-test", "test-token", "your-token-here", "changeme"}:
        return ReadinessCheck(
            key="anthropic_api_key",
            status="MISSING",
            summary="Required for PRD 1 real-provider benchmark (POST_RELAY_ANTHROPIC_AUTH_TOKEN / ANTHROPIC_AUTH_TOKEN is still a placeholder value)",
        )
    return ReadinessCheck(
        key="anthropic_api_key",
        status="READY",
        summary="Required for PRD 1 real-provider benchmark (Anthropic API key or auth token present)",
    )


def _lightroom_plugin_install_readiness() -> ReadinessCheck:
    modules_dir = default_lightroom_modules_dir().expanduser()
    installed_root = modules_dir / PLUGIN_BUNDLE_NAME
    return ReadinessCheck(
        key="lightroom_plugin_installed",
        status="READY" if installed_root.is_dir() else "MISSING",
        summary=(
            "Required for PRD 12 local runtime validation "
            f"({installed_root.as_posix()})"
        ),
    )


def _lightroom_classic_host_readiness() -> ReadinessCheck:
    if sys.platform == "darwin":
        platform = "macos"
    elif os.name == "nt":
        platform = "windows"
    else:
        return ReadinessCheck(
            key="lightroom_classic_host",
            status="MISSING",
            summary="Required for PRD 12 local runtime validation (current OS is not a supported Lightroom Classic host)",
        )
    detected_app_path, detected_version = detect_lightroom_application(platform)
    variant = infer_lightroom_product_variant(detected_app_path)
    if not detected_app_path:
        entitlement = detect_lightroom_classic_entitlement()
        if entitlement is not None:
            version_suffix = (
                f" (Creative Cloud LTRM {entitlement.detected_version})"
                if entitlement.detected_version
                else ""
            )
            return ReadinessCheck(
                key="lightroom_classic_host",
                status="MISSING",
                summary=(
                    "Required for PRD 12 local runtime validation "
                    f"(Lightroom Classic entitlement is present{version_suffix}, but no local Lightroom Classic install is detected on this machine; source: {entitlement.source_path})"
                ),
            )
        return ReadinessCheck(
            key="lightroom_classic_host",
            status="MISSING",
            summary="Required for PRD 12 local runtime validation (no local Lightroom Classic install detected on this machine)",
        )
    if variant != "lightroom_classic":
        entitlement = detect_lightroom_classic_entitlement()
        if entitlement is not None:
            version_suffix = (
                f" (Creative Cloud LTRM {entitlement.detected_version})"
                if entitlement.detected_version
                else ""
            )
            return ReadinessCheck(
                key="lightroom_classic_host",
                status="MISSING",
                summary=(
                    "Required for PRD 12 local runtime validation "
                    f"(detected unsupported local host {detected_app_path}; Lightroom Classic entitlement is present{version_suffix}, so install/use Lightroom Classic instead; source: {entitlement.source_path})"
                ),
            )
        return ReadinessCheck(
            key="lightroom_classic_host",
            status="MISSING",
            summary=(
                "Required for PRD 12 local runtime validation "
                f"(detected unsupported local host {detected_app_path}; install/use Lightroom Classic instead)"
            ),
        )
    version_suffix = f", version {detected_version}" if detected_version else ""
    return ReadinessCheck(
        key="lightroom_classic_host",
        status="READY",
        summary=(
            "Required for PRD 12 local runtime validation "
            f"(detected Lightroom Classic host at {detected_app_path}{version_suffix})"
        ),
    )


def _hosted_monitor_source_readiness(artifact_root: Path) -> ReadinessCheck:
    source_artifact = artifact_root / "hosted-monitor-source.json"
    discovery_artifact = artifact_root / "cloudwatch-health-discovery.json"
    payload = _load_optional_json_artifact(source_artifact)
    discovery_payload = _load_optional_json_artifact(discovery_artifact)
    if payload is None:
        if discovery_artifact.is_file():
            discovery_scope = _cloudwatch_discovery_scope_suffix(discovery_payload)
            if _cloudwatch_discovery_has_named_resource_matches(discovery_payload):
                if _cloudwatch_discovery_only_kms_named_matches(discovery_payload):
                    if _cloudwatch_discovery_kms_provenance_is_local_root_management_only(discovery_payload):
                        if _cloudwatch_discovery_has_kms_usage_provenance(discovery_payload):
                            if _cloudwatch_discovery_kms_usage_is_local_root_only(discovery_payload):
                                if _cloudwatch_discovery_kms_bindings_are_root_only(discovery_payload):
                                    summary = (
                                        "Required for PRD 11 uptime evidence (CloudWatch candidates were discovered and the only current "
                                        "Post Relay ownership clue in the named/tag scan is local root-performed KMS management activity; the observed KMS usage is root-scoped, and the key itself has only a root principal with no grants)"
                                    )
                                else:
                                    summary = (
                                        "Required for PRD 11 uptime evidence (CloudWatch candidates were discovered and the only current "
                                        "Post Relay ownership clue in the named/tag scan is local root-performed KMS management activity plus root-scoped KMS usage, but no completed "
                                        "hosted-monitor-source attestation confirms a real hosted-service uptime source)"
                                    )
                            else:
                                summary = (
                                    "Required for PRD 11 uptime evidence (CloudWatch candidates were discovered and the only current "
                                    "Post Relay ownership clue in the named/tag scan is local root-performed KMS management activity plus observed KMS usage provenance, but no completed "
                                    "hosted-monitor-source attestation confirms the real hosted uptime source)"
                                )
                        else:
                            summary = (
                                "Required for PRD 11 uptime evidence (CloudWatch candidates were discovered and the only current "
                                "Post Relay ownership clue in the named/tag scan is KMS management activity that appears to have been performed locally by root, but no KMS usage provenance or completed "
                                "hosted-monitor-source attestation confirms the real hosted uptime source)"
                            )
                    else:
                        summary = (
                            "Required for PRD 11 uptime evidence (CloudWatch candidates were discovered and the only current "
                            "Post Relay ownership clue in the named/tag scan is KMS metadata, but no completed "
                            "hosted-monitor-source attestation confirms the real hosted uptime source)"
                        )
                else:
                    summary = (
                        "Required for PRD 11 uptime evidence (CloudWatch candidates were discovered, but no completed "
                        "hosted-monitor-source attestation confirms which one is the real Post Relay service)"
                    )
            elif _cloudwatch_discovery_has_viable_candidates(discovery_payload):
                summary = (
                    "Required for PRD 11 uptime evidence (CloudWatch candidates were discovered, but none are yet "
                    f"attested as the real Post Relay service and {discovery_scope} show no obvious Post Relay-named deployment resources)"
                )
            else:
                summary = (
                    "Required for PRD 11 uptime evidence (CloudWatch candidates were discovered, but every current "
                    f"candidate shows an ownership conflict or {discovery_scope} show no obvious Post Relay-named deployment resources)"
                )
            return ReadinessCheck(
                key="hosted_monitor_source",
                status="MISSING",
                summary=summary,
            )
        return ReadinessCheck(
            key="hosted_monitor_source",
            status="MISSING",
            summary=(
                "Required for PRD 11 uptime evidence (discover and attest the real hosted monitor source before running the final 30-day SLO artifact)"
            ),
        )
    failures = _hosted_monitor_source_failures(payload, source_path=source_artifact)
    if failures:
        suffix = ""
        if _cloudwatch_discovery_only_kms_named_matches(discovery_payload):
            if _cloudwatch_discovery_kms_provenance_is_local_root_management_only(discovery_payload):
                if _cloudwatch_discovery_has_kms_usage_provenance(discovery_payload):
                    if _cloudwatch_discovery_kms_usage_is_local_root_only(discovery_payload):
                        if _cloudwatch_discovery_kms_bindings_are_root_only(discovery_payload):
                            suffix = (
                                "; the only current Post Relay ownership clue in the named/tag scan is local root-performed KMS management activity, "
                                "the observed KMS usage is root-scoped, and the key itself has only a root principal with no grants"
                            )
                        else:
                            suffix = (
                                "; the only current Post Relay ownership clue in the named/tag scan is local root-performed KMS management activity plus root-scoped KMS usage, "
                                "and no hosted-service identity has been confirmed"
                            )
                    else:
                        suffix = (
                            "; the only current Post Relay ownership clue in the named/tag scan is local root-performed KMS management activity plus observed KMS usage provenance, "
                            "and the hosted uptime source is still unconfirmed"
                        )
                else:
                    suffix = (
                        "; the only current Post Relay ownership clue in the named/tag scan is KMS management activity that appears to have been performed locally by root, "
                        "and no KMS usage provenance has confirmed the hosted uptime source"
                    )
            else:
                suffix = (
                    "; the only current Post Relay ownership clue in the named/tag scan is KMS metadata, "
                    "and the hosted uptime source is still unconfirmed"
                )
        elif not _cloudwatch_discovery_has_named_resource_matches(discovery_payload):
            discovery_scope = _cloudwatch_discovery_scope_suffix(discovery_payload)
            if _cloudwatch_discovery_has_viable_candidates(discovery_payload):
                suffix = f"; AWS discovery across {discovery_scope} currently shows no obvious Post Relay-named deployment resources"
            else:
                suffix = f"; AWS discovery across {discovery_scope} currently shows no obvious Post Relay-named deployment resources and every current candidate has an ownership conflict"
        return ReadinessCheck(
            key="hosted_monitor_source",
            status="MISSING",
            summary=(
                "Required for PRD 11 uptime evidence "
                f"(hosted monitor-source attestation is incomplete: {failures[0]}{suffix})"
            ),
        )
    return ReadinessCheck(
        key="hosted_monitor_source",
        status="READY",
        summary="Required for PRD 11 uptime evidence (completed hosted-monitor-source attestation is present)",
    )


def _cloudwatch_discovery_has_named_resource_matches(payload: dict[str, Any] | None) -> bool:
    if payload is None:
        return False
    matches = payload.get("named_resource_matches")
    if not isinstance(matches, dict):
        return False
    return any(bool(values) for values in matches.values())


def _cloudwatch_discovery_only_kms_named_matches(payload: dict[str, Any] | None) -> bool:
    if payload is None:
        return False
    matches = payload.get("named_resource_matches")
    if not isinstance(matches, dict):
        return False
    kms_values = matches.get("kms")
    if not kms_values:
        return False
    for key, values in matches.items():
        if key == "kms":
            continue
        if values:
            return False
    return True


def _cloudwatch_discovery_kms_provenance_is_local_root_management_only(payload: dict[str, Any] | None) -> bool:
    if payload is None:
        return False
    provenance = payload.get("named_resource_provenance")
    if not isinstance(provenance, dict):
        return False
    kms_values = provenance.get("kms")
    if not isinstance(kms_values, list) or not kms_values:
        return False
    return all(
        isinstance(value, str)
        and " by root " in value
        and " at " in value
        for value in kms_values
    )


def _cloudwatch_discovery_has_kms_usage_provenance(payload: dict[str, Any] | None) -> bool:
    if payload is None:
        return False
    provenance = payload.get("named_resource_provenance")
    if not isinstance(provenance, dict):
        return False
    kms_usage = provenance.get("kms_usage")
    return isinstance(kms_usage, list) and any(isinstance(value, str) and value.strip() for value in kms_usage)


def _cloudwatch_discovery_kms_usage_is_local_root_only(payload: dict[str, Any] | None) -> bool:
    if payload is None:
        return False
    provenance = payload.get("named_resource_provenance")
    if not isinstance(provenance, dict):
        return False
    kms_usage = provenance.get("kms_usage")
    if not isinstance(kms_usage, list) or not kms_usage:
        return False
    return all(
        isinstance(value, str)
        and (
            " by root " in value
            or " by arn:aws:iam::" in value and ":root at " in value
        )
        for value in kms_usage
    )


def _cloudwatch_discovery_kms_bindings_are_root_only(payload: dict[str, Any] | None) -> bool:
    if payload is None:
        return False
    provenance = payload.get("named_resource_provenance")
    if not isinstance(provenance, dict):
        return False
    bindings = provenance.get("kms_bindings")
    if not isinstance(bindings, list) or not bindings:
        return False
    has_root_only_policy = False
    has_no_grants = False
    for value in bindings:
        if not isinstance(value, str):
            continue
        if "key policy principals =" in value and ":root" in value and "," not in value:
            has_root_only_policy = True
        if "no grants" in value:
            has_no_grants = True
    return has_root_only_policy and has_no_grants


def _cloudwatch_discovery_scope_suffix(payload: dict[str, Any] | None) -> str:
    if payload is None:
        return "the scanned AWS regions"
    region_names = payload.get("region_names")
    if isinstance(region_names, list) and region_names:
        return f"{len(region_names)} scanned AWS regions"
    return "the scanned AWS regions"


def _cloudwatch_discovery_has_viable_candidates(payload: dict[str, Any] | None) -> bool:
    if payload is None:
        return False
    candidates = payload.get("candidates")
    if not isinstance(candidates, list):
        return False
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        if candidate.get("ownership_conflict_detected") is not True:
            return True
    return False


def _write_seed_image(path: Path, *, index: int, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    red = (index * 37) % 255
    green = (index * 67) % 255
    blue = (index * 97) % 255
    image = Image.new("RGB", (size, size), color=(red, green, blue))
    image.save(path, format="JPEG", quality=85)


def _write_seed_reel_video(path: Path, *, duration_seconds: int, ffmpeg_path: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            ffmpeg_path,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x3366cc:s=720x1280:r=30",
            "-t",
            str(duration_seconds),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            path.as_posix(),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _photo_ids_for_prefix(connection, root: Path, *, limit: int) -> list[int]:
    rows = connection.execute(
        """
        select id
        from photos
        where local_file_path like ?
        order by id asc
        limit ?
        """,
        (f"{root.as_posix()}%", limit),
    ).fetchall()
    return [int(row[0]) for row in rows]


def _ensure_candidate_group(
    connection,
    *,
    title: str,
    source_name: str,
    source_folder: str,
    post_type_recommendation: str,
    photo_ids: list[int],
) -> int:
    created = create_candidate_group(
        connection,
        title=title,
        source_name=source_name,
        source_folder=source_folder,
        source_year=2026,
        post_type_recommendation=post_type_recommendation,
        confidence=1.0,
        reason="Deterministic local acceptance evidence seed.",
        photo_ids=photo_ids,
    )
    if created is not None:
        return created
    row = connection.execute(
        """
        select id
        from candidate_groups
        where source_name = ? and source_folder = ?
        """,
        (source_name, source_folder),
    ).fetchone()
    if row is None:
        raise ValueError(
            f"Candidate group {source_name}/{source_folder} could not be resolved after seeding."
        )
    return int(row[0])


def _photo_count_readiness(db_path: Path) -> ReadinessCheck:
    count = _query_scalar_int(db_path, "select count(*) from photos")
    if count is None:
        return ReadinessCheck(
            key="photos_available",
            status="MISSING",
            summary=f"Required for PRD 5 benchmark evidence (photo count unavailable from {db_path.as_posix()})",
        )
    status = "READY" if count > 0 else "MISSING"
    return ReadinessCheck(
        key="photos_available",
        status=status,
        summary=f"Required for PRD 5 benchmark evidence ({count} indexed photos in {db_path.as_posix()})",
    )


def _draft_count_readiness(db_path: Path, post_type: Optional[str] = None) -> ReadinessCheck:
    if post_type is None:
        key = "drafts_available"
        requirement = "Required for PRD 1 and PRD 6 audit commands"
        query = "select count(*) from drafts"
        params: tuple[Any, ...] = ()
    else:
        key = f"{post_type}_drafts_available"
        requirement = f"Required for PRD 8 {post_type} audit commands"
        query = "select count(*) from drafts where post_type = ?"
        params = (post_type,)
    count = _query_scalar_int(db_path, query, params)
    if count is None:
        return ReadinessCheck(
            key=key,
            status="MISSING",
            summary=f"{requirement} (draft count unavailable from {db_path.as_posix()})",
        )
    discovered = _discover_draft_id(db_path, post_type=post_type)
    status = "READY" if count > 0 else "MISSING"
    count_summary = f"{count} matching drafts"
    if discovered is not None:
        count_summary += f"; first id {discovered}"
    return ReadinessCheck(
        key=key,
        status=status,
        summary=f"{requirement} ({count_summary} in {db_path.as_posix()})",
    )


def _discover_draft_id(db_path: Path, post_type: Optional[str] = None) -> Optional[int]:
    if post_type is None:
        query = "select id from drafts order by id limit 1"
        params: tuple[Any, ...] = ()
    else:
        query = "select id from drafts where post_type = ? order by id limit 1"
        params = (post_type,)
    return _query_scalar_int(db_path, query, params)


def _query_scalar_int(db_path: Path, query: str, params: tuple[Any, ...] = ()) -> Optional[int]:
    if not db_path.is_file():
        return None
    try:
        connection = sqlite3.connect(db_path)
    except sqlite3.Error:
        return None
    try:
        row = connection.execute(query, params).fetchone()
    except sqlite3.Error:
        return None
    finally:
        connection.close()
    if row is None or row[0] is None:
        return None
    try:
        return int(row[0])
    except (TypeError, ValueError):
        return None


def _copy_if_missing(key: str, source: Path, destination: Path) -> BootstrapAction:
    if destination.exists():
        return BootstrapAction(key, "READY", f"Already present ({destination.as_posix()})")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not source.is_file():
        return BootstrapAction(key, "MISSING", f"Template source missing ({source.as_posix()})")
    destination.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    return BootstrapAction(key, "CREATED", f"Copied template to {destination.as_posix()}")


def _read_env_file(env_path: Path) -> dict[str, str]:
    if not env_path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def _has_blank_value(file_values: dict[str, str], env_values: dict[str, str], *keys: str) -> bool:
    for key in keys:
        if key in file_values and not str(file_values.get(key, "")).strip():
            return True
        if key in env_values and not str(env_values.get(key, "")).strip():
            return True
    return False

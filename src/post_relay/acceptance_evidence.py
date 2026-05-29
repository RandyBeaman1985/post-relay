from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
from typing import Any, Optional

from post_relay.db import connect_db, initialize_db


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
        ),
        _check_json_status(
            key="PRD5.AC5_2",
            requirement="PRD 5 1,000-photo benchmark evidence",
            artifact_path=resolved_root / "vision-benchmark.json",
            predicates={
                "ac5_2_status": "PASS",
            },
        ),
        _check_json_status(
            key="PRD6.AC6_1",
            requirement="PRD 6 tunnel smoke evidence",
            artifact_path=resolved_root / "tunnel-smoke.json",
            predicates={
                "ac6_1_status": "PASS",
            },
        ),
        _check_json_status(
            key="PRD8.AC8_3",
            requirement="PRD 8 live reel publish evidence",
            artifact_path=resolved_root / "reel-validation.json",
            predicates={
                "status": "published",
                "meta_called": True,
            },
        ),
        _check_json_status(
            key="PRD11.AC11_2",
            requirement="PRD 11 production KMS/rotation evidence",
            artifact_path=resolved_root / "hosted-kms-audit.json",
            predicates={
                "ac11_2_status": "PASS",
            },
        ),
        _check_json_status(
            key="PRD11.AC11_3",
            requirement="PRD 11 tenant-isolation pen-test evidence",
            artifact_path=resolved_root / "hosted-pen-test.json",
            predicates={
                "ac11_3_status": "PASS",
            },
        ),
        _check_json_status(
            key="PRD11.AC11_5",
            requirement="PRD 11 30-day uptime SLO evidence",
            artifact_path=resolved_root / "hosted-uptime-summary.json",
            predicates={
                "ac11_5_status": "PASS",
            },
        ),
        _check_json_status(
            key="PRD12.AC12_1_AC12_4",
            requirement="PRD 12 Lightroom runtime validation on macOS",
            artifact_path=resolved_root / "lightroom-validation-macos.json",
            predicates={
                "publish_service_visible": True,
                "publish_five_photos_ok": True,
            },
        ),
        _check_json_status(
            key="PRD12.AC12_1_AC12_4_WIN",
            requirement="PRD 12 Lightroom runtime validation on Windows",
            artifact_path=resolved_root / "lightroom-validation-windows.json",
            predicates={
                "publish_service_visible": True,
                "publish_five_photos_ok": True,
            },
        ),
        _check_json_status(
            key="PRD12.AC12_5",
            requirement="PRD 12 Adobe plugin validation evidence",
            artifact_path=resolved_root / "adobe-plugin-validation.json",
            predicates={
                "basic_validation_passed": True,
            },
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
        _env_key_readiness("anthropic_api_key", env_path, "POST_RELAY_ANTHROPIC_API_KEY", "Required for PRD 1 real-provider benchmark"),
        _env_key_readiness("ngrok_authtoken", env_path, "POST_RELAY_NGROK_AUTHTOKEN", "Optional fallback for PRD 6 ngrok tunnel runs"),
        _meta_env_readiness(env_path),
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

    if readiness_by_key["anthropic_api_key"].status != "READY":
        steps.append(
            NextStep(
                key="anthropic_api_key",
                priority=2,
                summary="Populate POST_RELAY_ANTHROPIC_API_KEY in .env for PRD 1 live-provider benchmark evidence.",
            )
        )
    if readiness_by_key["meta_publish_env"].status != "READY":
        steps.append(
            NextStep(
                key="meta_publish_env",
                priority=2,
                summary="Populate POST_RELAY_META_ACCESS_TOKEN and POST_RELAY_INSTAGRAM_ACCOUNT_ID in .env for PRD 6/8 live Meta evidence.",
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
    if readiness_by_key["ngrok_authtoken"].status != "READY":
        steps.append(
            NextStep(
                key="ngrok_authtoken",
                priority=4,
                summary="Optionally populate POST_RELAY_NGROK_AUTHTOKEN in .env if you want ngrok as a PRD 6 fallback provider.",
            )
        )

    evidence_commands = {
        "PRD1.AC1_AC2": ".venv/bin/post-relay analytics llm-benchmark-run --help",
        "PRD5.AC5_2": ".venv/bin/post-relay vision benchmark --help",
        "PRD6.AC6_1": ".venv/bin/post-relay tunnel smoke --help",
        "PRD8.AC8_3": ".venv/bin/post-relay meta validate-reel-publish --help",
        "PRD11.AC11_2": "See docs/plans/external-evidence-runbook.md for hosted KMS audit artifact capture.",
        "PRD11.AC11_3": "See docs/plans/external-evidence-runbook.md for hosted pen-test artifact capture.",
        "PRD11.AC11_5": "See docs/plans/external-evidence-runbook.md for hosted uptime/SLO artifact capture.",
        "PRD12.AC12_1_AC12_4": "See docs/plans/external-evidence-runbook.md for macOS Lightroom validation capture.",
        "PRD12.AC12_1_AC12_4_WIN": "See docs/plans/external-evidence-runbook.md for Windows Lightroom validation capture.",
        "PRD12.AC12_5": ".venv/bin/post-relay lightroom validate-plugin",
    }
    for key, check in evidence_by_key.items():
        if check.status == "PASS":
            continue
        summary = f"Capture or fix the evidence artifact for {key}: {check.requirement}."
        steps.append(
            NextStep(
                key=key,
                priority=3,
                summary=summary,
                command=evidence_commands.get(key),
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


def _check_json_status(
    *,
    key: str,
    requirement: str,
    artifact_path: Path,
    predicates: dict[str, Any],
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
    values = _read_env_file(env_path)
    status = "READY" if values.get(env_name) else "MISSING"
    return ReadinessCheck(key=key, status=status, summary=f"{summary} ({env_name})")


def _meta_env_readiness(env_path: Path) -> ReadinessCheck:
    values = _read_env_file(env_path)
    required = [
        "POST_RELAY_META_ACCESS_TOKEN",
        "POST_RELAY_INSTAGRAM_ACCOUNT_ID",
    ]
    missing = [name for name in required if not values.get(name)]
    if missing:
        return ReadinessCheck(
            key="meta_publish_env",
            status="MISSING",
            summary="Required for PRD 6/8 live Meta publish evidence (" + ", ".join(missing) + ")",
        )
    return ReadinessCheck(
        key="meta_publish_env",
        status="READY",
        summary="Required for PRD 6/8 live Meta publish evidence (Meta token + IG account id present)",
    )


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

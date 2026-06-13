from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from post_relay.acceptance_evidence import (
    _validate_prd8_reel_artifact,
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
from post_relay.cli import app
from post_relay.db import connect_db, initialize_db


runner = CliRunner()


@pytest.fixture(autouse=True)
def _stub_lightroom_classic_entitlement(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_classic_entitlement",
        lambda: None,
    )


def test_acceptance_evidence_report_marks_missing_artifacts(tmp_path: Path):
    report = build_acceptance_evidence_report(tmp_path / "artifacts")
    rendered = render_acceptance_evidence_report(report)

    assert report.passed_count == 0
    assert report.total_count == 10
    assert all(check.status == "MISSING" for check in report.checks)
    assert "Acceptance evidence status" in rendered
    assert "Passing checks: 0/10" in rendered


def test_acceptance_evidence_report_marks_structured_artifacts_pass(tmp_path: Path):
    root = tmp_path / "artifacts"
    root.mkdir()
    _write_json(
        root / "llm-benchmark.json",
        {
            "benchmark_run_id": "llm-benchmark-1-abc123",
            "generation_ids": [101, 102, 103],
            "model": "claude-sonnet-4-5",
            "prompt_hashes": ["p1", "p1", "p1"],
            "successful_generation_count": 3,
            "latency_p95_ms": 4200,
            "repeated_prompt_generation_count": 2,
            "repeated_prompt_cache_hit_count": 2,
            "repeated_prompt_cache_hit_rate": 1.0,
            "ac1_status": "PASS",
            "ac2_status": "PASS",
            "failure_kinds": [],
            "missing_api_key": False,
            "invalid_api_key": False,
            "oauth_not_allowed": False,
            "failures": [],
        },
    )
    _write_json(
        root / "vision-benchmark.json",
        {
            "benchmark_run_id": "vision-benchmark-vit_b_32-abc123",
            "requested_sample_size": 1000,
            "benchmarked_photo_count": 1000,
            "photos_per_second": 120.5,
            "meets_prd_target": True,
            "ac5_2_status": "PASS",
            "failures": [],
        },
    )
    _write_json(
        root / "tunnel-smoke.json",
        {
            "smoke_run_id": "tunnel-smoke-1-abc123",
            "provider": "cloudflared",
            "public_url_prefix": "https://example.trycloudflare.com",
            "media_url": "https://example.trycloudflare.com/media/1/token.jpg",
            "http_status": 200,
            "content_type": "image/jpeg",
            "content_length": 128,
            "content_sha256": "abc123",
            "launch_within_target": True,
            "failure_kind": None,
            "hostname_resolution_failed": False,
            "ac6_1_status": "PASS",
            "failures": [],
        },
    )
    _write_json(
        root / "reel-validation.json",
        {
            "status": "published",
            "validation_run_id": "reel-validate-2-abc123",
            "source_mode": "tunnel",
            "meta_called": True,
            "container_id": "container-123",
            "status_code": "FINISHED",
            "published_media_id": "media-123",
            "poll_attempts": 2,
            "elapsed_seconds": 10,
            "video_url_sha256": "abc123",
            "caption_sha256": "def456",
            "failure_kinds": [],
            "missing_access_token": False,
            "missing_instagram_account_id": False,
            "missing_meta_credentials": False,
            "ac8_3_status": "PASS",
            "failures": [],
        },
    )
    _write_json(
        root / "hosted-kms-audit.json",
        {
            "ac11_2_status": "PASS",
            "kms_backed": True,
            "kms_round_trip_verified": True,
            "provider_reference": "aws-kms://us-west-2/keyring/post-relay-meta",
            "rotation_compliance": {"compliant": True},
            "available_provider_versions": [1],
            "verified_provider_versions": [1],
            "available_provider_references": {"1": "arn:aws:kms:us-west-2:555555555555:key/current"},
            "failures": [],
        },
    )
    _write_json(
        root / "hosted-pen-test.json",
        {
            "ac11_3_status": "PASS",
            "local_checks_passed": True,
            "external_attestation_present": True,
            "external_attestation_sha256": "abc123",
            "external_attestation_fields": {
                "assessor_firm": "Example Security LLC",
                "assessment_date": "2026-05-29",
                "evidence_reference": "/tmp/tenant-pen-test-report.pdf",
                "conclusion": "PASS with no cross-tenant exposure observed.",
            },
            "external_attestation_evidence_sha256": "def456",
            "external_attestation_failures": [],
            "failures": [],
        },
    )
    _write_json(
        root / "hosted-uptime-summary.json",
        {
            "ac11_5_status": "PASS",
            "total_checks": 100,
            "coverage_span_days": 29.5,
            "observed_availability": 0.999,
            "latest_observation": {"checked_at": "2026-05-29T00:00:00Z"},
            "latest_import": {
                "source_path": "/tmp/monitor-export.json",
                "source_sha256": "abc123",
                "imported_count": 100,
                "imported_at": "2026-05-29T00:05:00Z",
            },
            "failures": [],
        },
    )
    _write_json(
        root / "lightroom-validation-macos.json",
        {
            "detected_runtime_host_platform": "macos",
            "detected_runtime_host_matches_requested_platform": True,
            "detected_lightroom_supported_for_plugin_sdk": True,
            "installed_bundle_present": True,
            "plugin_bundle_valid": True,
            "publish_service_visible": True,
            "publish_five_photos_ok": True,
            "attestation_present": True,
            "attestation_sha256": "abc123",
            "attestation_checked_at": "2026-05-29T06:15:00Z",
            "attestation_attested_by": "davey",
            "attestation_lightroom_version": "14.3",
            "attestation_tested_photo_count": 5,
            "attestation_evidence_reference": "lightroom://catalog/validation-run-2026-05-29",
            "attestation_evidence_sha256": "def456",
            "attestation_failures": [],
            "errors": [],
        },
    )
    _write_json(
        root / "lightroom-validation-windows.json",
        {
            "detected_runtime_host_platform": "windows",
            "detected_runtime_host_matches_requested_platform": True,
            "detected_lightroom_supported_for_plugin_sdk": True,
            "installed_bundle_present": True,
            "plugin_bundle_valid": True,
            "publish_service_visible": True,
            "publish_five_photos_ok": True,
            "attestation_present": True,
            "attestation_sha256": "abc123",
            "attestation_checked_at": "2026-05-29T06:15:00Z",
            "attestation_attested_by": "davey",
            "attestation_lightroom_version": "14.3",
            "attestation_tested_photo_count": 5,
            "attestation_evidence_reference": "lightroom://catalog/validation-run-2026-05-29",
            "attestation_evidence_sha256": "def456",
            "attestation_failures": [],
            "errors": [],
        },
    )
    _write_json(
        root / "adobe-plugin-validation.json",
        {"basic_validation_passed": True, "plugin_root": "/tmp/plugin", "errors": []},
    )

    report = build_acceptance_evidence_report(root)

    assert report.passed_count == 10
    assert all(check.status == "PASS" for check in report.checks)


def test_cli_acceptance_evidence_status_renders_failures_and_passes(tmp_path: Path):
    root = tmp_path / "artifacts"
    root.mkdir()
    _write_json(root / "llm-benchmark.json", {"ac1_status": "PASS", "ac2_status": "FAIL"})
    _write_json(
        root / "vision-benchmark.json",
        {
            "benchmark_run_id": "vision-benchmark-vit_b_32-abc123",
            "requested_sample_size": 1000,
            "benchmarked_photo_count": 1000,
            "photos_per_second": 120.5,
            "meets_prd_target": True,
            "ac5_2_status": "PASS",
            "failures": [],
        },
    )

    result = runner.invoke(
        app,
        ["acceptance", "evidence-status", "--artifact-root", str(root)],
    )

    assert result.exit_code == 0
    assert "Acceptance evidence status" in result.output
    assert "PRD1.AC1_AC2: FAIL" in result.output
    assert "PRD5.AC5_2: PASS" in result.output
    assert "ac2_status='FAIL' (expected 'PASS')" in result.output


def test_acceptance_readiness_report_marks_missing_prerequisites(
    tmp_path: Path, monkeypatch
):
    original_which = __import__("shutil").which
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.shutil.which",
        lambda name: None if name == "cloudflared" else original_which(name),
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    report = build_acceptance_readiness_report(tmp_path)
    rendered = render_acceptance_readiness_report(report)

    assert report.ready_count == 2
    assert report.total_count == 18
    assert "Acceptance readiness status" in rendered
    assert "env_file: MISSING" in rendered
    assert "ffmpeg: READY" in rendered
    assert "ffprobe: READY" in rendered
    assert "photos_available: MISSING" in rendered
    assert "drafts_available: MISSING" in rendered
    assert "reel_drafts_available: MISSING" in rendered
    assert "lightroom_classic_host: MISSING" in rendered
    assert "lightroom_plugin_installed: MISSING" in rendered
    assert "hosted_master_key: MISSING" in rendered
    assert "hosted_monitor_source: MISSING" in rendered


def test_cli_acceptance_readiness_status_reads_present_project_files(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "POST_RELAY_ANTHROPIC_API_KEY=sk-ant-live-123",
                "POST_RELAY_USER_ACCESS_TOKEN=EAAB-real-token",
                "POST_RELAY_INSTAGRAM_ACCOUNT_ID=17841400498120050",
                "POST_RELAY_NGROK_AUTHTOKEN=ngrok-token",
                "POST_RELAY_HOSTED_MASTER_KEY=hosted-master-key-prodlike",
                "POST_RELAY_HOSTED_META_KMS_PROVIDER=aws_kms",
                "POST_RELAY_HOSTED_META_KEY_PROVIDER_REFERENCE=aws-kms://us-west-2/keyring/post-relay-meta",
                'POST_RELAY_HOSTED_META_KEY_REFERENCES_JSON={"1":"arn:aws:kms:us-west-2:555555555555:key/current"}',
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")

    result = runner.invoke(
        app,
        ["acceptance", "readiness-status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "Acceptance readiness status" in result.output
    assert "env_file: READY" in result.output
    assert "photo_config: READY" in result.output
    assert "sqlite_db: READY" in result.output
    assert "anthropic_api_key: READY" in result.output
    assert "meta_publish_env: READY" in result.output
    assert "photos_available: MISSING" in result.output
    assert "drafts_available: MISSING" in result.output
    assert "reel_drafts_available: MISSING" in result.output
    assert "lightroom_classic_host: MISSING" in result.output
    assert "lightroom_plugin_installed: MISSING" in result.output
    assert "hosted_master_key: READY" in result.output
    assert "hosted_meta_kms_env: READY" in result.output
    assert "hosted_monitor_source: MISSING" in result.output


def test_cli_acceptance_readiness_status_accepts_standard_ngrok_env_name(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    monkeypatch.setenv("NGROK_AUTHTOKEN", "ngrok-token")
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")

    result = runner.invoke(
        app,
        ["acceptance", "readiness-status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "ngrok_authtoken: READY" in result.output


def test_cli_acceptance_readiness_status_rejects_placeholder_hosted_kms_values(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=local-hosted-master-key",
                "POST_RELAY_HOSTED_META_KMS_PROVIDER=aws_kms",
                "POST_RELAY_HOSTED_META_KEY_PROVIDER_REFERENCE=aws-kms://us-west-2/keyring/post-relay-meta",
                'POST_RELAY_HOSTED_META_KEY_REFERENCES_JSON={"1":"arn:aws:kms:us-west-2:123456789012:key/current"}',
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")

    result = runner.invoke(
        app,
        ["acceptance", "readiness-status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "hosted_master_key: MISSING" in result.output
    assert "placeholder value" in result.output
    assert "hosted_meta_kms_env: MISSING" in result.output
    assert "placeholder AWS account id 123456789012" in result.output


def test_cli_acceptance_readiness_status_rejects_placeholder_provider_values(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "POST_RELAY_ANTHROPIC_API_KEY=sk-ant-test",
                "POST_RELAY_USER_ACCESS_TOKEN=test-token",
                "POST_RELAY_INSTAGRAM_ACCOUNT_ID=ig-account",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")

    result = runner.invoke(
        app,
        ["acceptance", "readiness-status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "anthropic_api_key: MISSING" in result.output
    assert "placeholder value" in result.output
    assert "meta_publish_env: MISSING" in result.output
    assert "POST_RELAY_USER_ACCESS_TOKEN / META_ACCESS_TOKEN is still a placeholder value" in result.output
    assert "POST_RELAY_INSTAGRAM_ACCOUNT_ID / INSTAGRAM_ACCOUNT_ID must be a numeric Instagram account id" in result.output


def test_cli_acceptance_readiness_status_reports_blank_provider_values(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "POST_RELAY_ANTHROPIC_API_KEY=",
                "POST_RELAY_USER_ACCESS_TOKEN=",
                "POST_RELAY_INSTAGRAM_ACCOUNT_ID=",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")

    result = runner.invoke(
        app,
        ["acceptance", "readiness-status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "anthropic_api_key: MISSING" in result.output
    assert (
        "POST_RELAY_ANTHROPIC_API_KEY, ANTHROPIC_API_KEY, POST_RELAY_ANTHROPIC_AUTH_TOKEN, or ANTHROPIC_AUTH_TOKEN is configured but blank"
        in result.output
    )
    assert "meta_publish_env: MISSING" in result.output
    assert "POST_RELAY_USER_ACCESS_TOKEN or META_ACCESS_TOKEN is configured but blank" in result.output
    assert "POST_RELAY_INSTAGRAM_ACCOUNT_ID or INSTAGRAM_ACCOUNT_ID is configured but blank" in result.output


def test_cli_acceptance_readiness_status_accepts_standard_anthropic_env_name(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=sk-ant-live-123\n", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")

    result = runner.invoke(
        app,
        ["acceptance", "readiness-status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "anthropic_api_key: READY" in result.output


def test_cli_acceptance_readiness_status_accepts_standard_meta_env_names_from_environment(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    monkeypatch.setenv("META_ACCESS_TOKEN", "EAAB-real-token")
    monkeypatch.setenv("INSTAGRAM_ACCOUNT_ID", "17841400498120050")
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")

    result = runner.invoke(
        app,
        ["acceptance", "readiness-status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "meta_publish_env: READY" in result.output


def test_cli_acceptance_readiness_status_accepts_anthropic_key_from_environment(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-live-123")
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")

    result = runner.invoke(
        app,
        ["acceptance", "readiness-status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "anthropic_api_key: READY" in result.output


def test_cli_acceptance_readiness_status_accepts_anthropic_auth_token_from_environment(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "sk-ant-oat-live-123")
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")

    result = runner.invoke(
        app,
        ["acceptance", "readiness-status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "anthropic_api_key: READY" in result.output


def test_cli_acceptance_readiness_status_accepts_hosted_kms_from_environment(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    monkeypatch.setenv("POST_RELAY_HOSTED_MASTER_KEY", "hosted-master-key-prodlike")
    monkeypatch.setenv("POST_RELAY_HOSTED_META_KMS_PROVIDER", "aws_kms")
    monkeypatch.setenv("POST_RELAY_HOSTED_META_KEY_PROVIDER_REFERENCE", "aws-kms://us-west-2/keyring/post-relay-meta")
    monkeypatch.setenv(
        "POST_RELAY_HOSTED_META_KEY_REFERENCES_JSON",
        '{"1":"arn:aws:kms:us-west-2:555555555555:key/current"}',
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")

    result = runner.invoke(
        app,
        ["acceptance", "readiness-status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "hosted_master_key: READY" in result.output
    assert "hosted_meta_kms_env: READY" in result.output


def test_cli_acceptance_readiness_status_reports_lightroom_classic_host_ready(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: ("/Applications/Adobe Lightroom Classic.app", "14.3"),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")

    result = runner.invoke(
        app,
        ["acceptance", "readiness-status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "lightroom_classic_host: READY" in result.output


def test_cli_acceptance_readiness_status_reports_cloud_lightroom_host_as_missing(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: ("/Applications/Adobe Lightroom.app", "9.1"),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")

    result = runner.invoke(
        app,
        ["acceptance", "readiness-status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "lightroom_classic_host: MISSING" in result.output
    assert "install/use Lightroom Classic instead" in result.output


def test_cli_acceptance_readiness_status_reports_lightroom_classic_entitlement_without_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from post_relay.lightroom_plugin import LightroomClassicEntitlementSignal

    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_classic_entitlement",
        lambda: LightroomClassicEntitlementSignal(
            source_path="/Users/test/Library/Logs/CreativeCloud/ACC/ACC.log",
            detected_version="15.3",
        ),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")

    result = runner.invoke(
        app,
        ["acceptance", "readiness-status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "lightroom_classic_host: MISSING" in result.output
    assert "Lightroom Classic entitlement is present (Creative Cloud LTRM 15.3)" in result.output


def test_cli_acceptance_readiness_status_reports_cloud_lightroom_host_with_classic_entitlement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from post_relay.lightroom_plugin import LightroomClassicEntitlementSignal

    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: ("/Applications/Adobe Lightroom.app", "9.1"),
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_classic_entitlement",
        lambda: LightroomClassicEntitlementSignal(
            source_path="/Users/test/Library/Logs/CreativeCloud/ACC/ACC.log",
            detected_version="15.3",
        ),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")

    result = runner.invoke(
        app,
        ["acceptance", "readiness-status", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "lightroom_classic_host: MISSING" in result.output
    assert "detected unsupported local host /Applications/Adobe Lightroom.app" in result.output
    assert "Lightroom Classic entitlement is present (Creative Cloud LTRM 15.3)" in result.output


def test_acceptance_bootstrap_local_prerequisites_creates_templates_dirs_and_db(tmp_path: Path):
    (tmp_path / ".env.example").write_text("POST_RELAY_ANTHROPIC_API_KEY=\n", encoding="utf-8")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "photo_sources.example.yaml").write_text("photo_sources: []\n", encoding="utf-8")

    report = bootstrap_acceptance_local_prerequisites(tmp_path)
    rendered = render_acceptance_bootstrap_report(report)
    readiness = build_acceptance_readiness_report(tmp_path)

    assert (tmp_path / ".env").is_file()
    assert (tmp_path / "config" / "photo_sources.yaml").is_file()
    assert (tmp_path / "data" / "post_relay.sqlite").is_file()
    assert (tmp_path / "artifacts").is_dir()
    assert "Acceptance bootstrap status" in rendered
    assert readiness.ready_count >= 6


def test_cli_acceptance_bootstrap_local_creates_files(tmp_path: Path):
    (tmp_path / ".env.example").write_text("POST_RELAY_ANTHROPIC_API_KEY=\n", encoding="utf-8")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "photo_sources.example.yaml").write_text("photo_sources: []\n", encoding="utf-8")

    result = runner.invoke(
        app,
        ["acceptance", "bootstrap-local", "--project-root", str(tmp_path)],
    )

    assert result.exit_code == 0
    assert "Acceptance bootstrap status" in result.output
    assert (tmp_path / ".env").exists()
    assert (tmp_path / "config" / "photo_sources.yaml").exists()
    assert (tmp_path / "data" / "post_relay.sqlite").exists()


def test_acceptance_next_steps_report_prioritizes_bootstrap_and_live_gaps(
    tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    report = build_acceptance_next_steps_report(tmp_path, tmp_path / "artifacts")
    rendered = render_acceptance_next_steps_report(report)

    assert report.steps[0].key == "bootstrap_local"
    assert "Acceptance next steps" in rendered
    assert "[seed_local_evidence]" in rendered
    assert "Install or switch to a local Lightroom Classic host" in rendered
    assert "lightroom install-plugin" in rendered
    assert "hosted monitor-source attestation" in rendered
    assert "Generate `artifacts/tenant-pen-test-template.md`" in rendered
    assert "PRD 12 macOS runtime evidence is blocked on a compatible local Lightroom Classic host" in rendered
    assert "PRD 12 Windows runtime evidence must be captured on a Windows machine with Lightroom Classic installed" in rendered
    assert "Generate `artifacts/lightroom-attestation-macos.json`" not in rendered
    assert "PRD 1 live benchmark evidence is blocked on a real Anthropic API credential" in rendered
    assert "analytics llm-benchmark-audit --post-id <draft-id>" not in rendered
    assert "vision benchmark-audit --model vit_b_32" in rendered
    assert "PRD 8 live reel publish evidence is blocked on real Meta publish credentials" in rendered
    assert "meta reel-publish-audit --post-id <reel-draft-id>" not in rendered


def test_acceptance_next_steps_report_prefers_creative_cloud_install_wording_when_entitled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from post_relay.lightroom_plugin import LightroomClassicEntitlementSignal

    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_classic_entitlement",
        lambda: LightroomClassicEntitlementSignal(
            source_path="/Users/test/Library/Logs/CreativeCloud/ACC/ACC.log",
            detected_version="15.3",
        ),
    )

    report = build_acceptance_next_steps_report(tmp_path, tmp_path / "artifacts")
    rendered = render_acceptance_next_steps_report(report)

    assert "Install Lightroom Classic from Creative Cloud on this machine before PRD 12 runtime validation" in rendered
    assert "the entitlement is present (Creative Cloud LTRM 15.3)" in rendered


def test_seed_acceptance_local_evidence_creates_media_and_runnable_drafts(tmp_path: Path):
    report = seed_acceptance_local_evidence(tmp_path, photo_count=5, image_size_px=64, reel_duration_seconds=3)
    rendered = render_acceptance_seed_report(report)
    readiness = build_acceptance_readiness_report(tmp_path)

    assert "Acceptance local evidence seed" in rendered
    assert (tmp_path / "data" / "acceptance_seed" / "images" / "seed-0001.jpg").is_file()
    assert (tmp_path / "data" / "acceptance_seed" / "reel" / "seed-reel.mp4").is_file()
    readiness_by_key = {check.key: check for check in readiness.checks}
    assert readiness_by_key["photos_available"].status == "READY"
    assert readiness_by_key["drafts_available"].status == "READY"
    assert readiness_by_key["reel_drafts_available"].status == "READY"


def test_acceptance_next_steps_report_uses_discovered_draft_ids(tmp_path: Path):
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "POST_RELAY_ANTHROPIC_API_KEY=sk-ant-live-123",
                "POST_RELAY_USER_ACCESS_TOKEN=EAAB-real-token",
                "POST_RELAY_INSTAGRAM_ACCOUNT_ID=17841400498120050",
                "POST_RELAY_HOSTED_MASTER_KEY=hosted-master-key-prodlike",
                "POST_RELAY_HOSTED_META_KMS_PROVIDER=aws_kms",
                "POST_RELAY_HOSTED_META_KEY_PROVIDER_REFERENCE=aws-kms://us-west-2/keyring/post-relay-meta",
                'POST_RELAY_HOSTED_META_KEY_REFERENCES_JSON={"1":"arn:aws:kms:us-west-2:555555555555:key/current"}',
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    db_path = tmp_path / "data" / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    connection.execute(
        "insert into photos (id, source_name, local_file_path, source_type) values (?, ?, ?, ?)",
        (3, "library", "/tmp/photo-3.jpg", "filesystem"),
    )
    connection.execute(
        "insert into drafts (id, post_type, status) values (?, ?, ?)",
        (7, "carousel", "drafting"),
    )
    connection.execute(
        "insert into drafts (id, post_type, status) values (?, ?, ?)",
        (11, "reel", "drafting"),
    )
    connection.commit()
    connection.close()

    from unittest.mock import patch

    with patch("post_relay.acceptance_evidence.detect_lightroom_application", return_value=(None, None)):
        report = build_acceptance_next_steps_report(tmp_path, tmp_path / "artifacts")
        rendered = render_acceptance_next_steps_report(report)

    assert "analytics llm-benchmark-audit --post-id 7" in rendered
    assert "tunnel smoke-audit --post-id 7" in rendered
    assert "meta reel-publish-audit --post-id 11" in rendered


def test_acceptance_next_steps_report_uses_existing_templates_for_manual_proof_steps(tmp_path: Path):
    (tmp_path / "artifacts").mkdir(parents=True)
    (tmp_path / "artifacts" / "tenant-pen-test-template.md").write_text("placeholder\n", encoding="utf-8")
    (tmp_path / "artifacts" / "lightroom-attestation-macos.json").write_text("{}", encoding="utf-8")
    (tmp_path / "artifacts" / "lightroom-attestation-windows.json").write_text("{}", encoding="utf-8")
    (tmp_path / "artifacts" / "monitor-export.template.json").write_text("[]", encoding="utf-8")
    (tmp_path / "artifacts" / "cloudwatch-health-discovery.json").write_text('{"candidates":[{"instance_id":"i-123"}]}\n', encoding="utf-8")

    from unittest.mock import patch

    with patch("post_relay.acceptance_evidence.detect_lightroom_application", return_value=(None, None)):
        report = build_acceptance_next_steps_report(tmp_path, tmp_path / "artifacts")
        rendered = render_acceptance_next_steps_report(report)

    assert "Complete `artifacts/tenant-pen-test-template.md`" in rendered
    assert "hosted tenant-isolation-audit --env-file .env --attestation-file artifacts/tenant-pen-test-template.md" in rendered
    assert "Complete a hosted monitor-source attestation" in rendered
    assert "hosted monitor-source-template --discovery-file artifacts/cloudwatch-health-discovery.json --output artifacts/hosted-monitor-source.json" in rendered
    assert "PRD 12 macOS runtime evidence is blocked on a compatible local Lightroom Classic host" in rendered
    assert "Complete `artifacts/lightroom-attestation-macos.json`" not in rendered
    assert "lightroom runtime-audit --platform macos --attestation-file artifacts/lightroom-attestation-macos.json" not in rendered
    assert "PRD 1 live benchmark evidence is blocked on a real Anthropic API credential" in rendered
    assert "PRD 8 live reel publish evidence is blocked on real Meta publish credentials" in rendered


def test_acceptance_next_steps_report_marks_prd1_oauth_token_org_denial_explicitly(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    (tmp_path / "data" / "post_relay.sqlite").write_bytes(b"sqlite")
    _write_json(
        tmp_path / "artifacts" / "llm-benchmark.json",
        {
            "ac1_status": "FAIL",
            "ac2_status": "FAIL",
            "failure_kinds": ["oauth_not_allowed"],
            "missing_api_key": False,
            "invalid_api_key": False,
            "oauth_not_allowed": True,
            "failures": ["OAuth authentication is currently not allowed for this organization."],
        },
    )

    report = build_acceptance_next_steps_report(tmp_path, tmp_path / "artifacts")
    rendered = render_acceptance_next_steps_report(report)

    assert "PRD 1 live benchmark evidence is currently using an Anthropic OAuth token" in rendered
    assert "Provide a real Anthropic API key instead" in rendered


def test_validate_prd8_reel_artifact_surfaces_specific_missing_credential_fields():
    failures = _validate_prd8_reel_artifact(
        {
            "status": "execution_failed",
            "validation_run_id": "reel-validate-2-abc123",
            "source_mode": "tunnel",
            "meta_called": True,
            "container_id": None,
            "status_code": None,
            "published_media_id": None,
            "poll_attempts": 0,
            "elapsed_seconds": 0,
            "video_url_sha256": None,
            "caption_sha256": None,
            "failure_kinds": ["missing_access_token", "missing_meta_credentials"],
            "missing_access_token": True,
            "missing_instagram_account_id": False,
            "missing_meta_credentials": True,
            "failures": ["POST_RELAY_USER_ACCESS_TOKEN or META_ACCESS_TOKEN is required in the environment or private .env file"],
        }
    )

    assert "missing_access_token is true" in failures
    assert "failure_kinds includes 'missing_access_token'" in failures
    assert "missing_meta_credentials is true" in failures
    assert "failure_kinds includes 'missing_meta_credentials'" in failures


def test_cli_acceptance_seed_local_evidence_creates_fixture_state(tmp_path: Path):
    result = runner.invoke(
        app,
        [
            "acceptance",
            "seed-local-evidence",
            "--project-root",
            str(tmp_path),
            "--photo-count",
            "4",
            "--image-size-px",
            "64",
            "--reel-duration-seconds",
            "3",
        ],
    )

    assert result.exit_code == 0
    assert "Acceptance local evidence seed" in result.output
    assert (tmp_path / "data" / "acceptance_seed" / "images" / "seed-0001.jpg").exists()
    assert (tmp_path / "data" / "acceptance_seed" / "reel" / "seed-reel.mp4").exists()


def test_cli_acceptance_next_steps_renders_prioritized_checklist(tmp_path: Path):
    result = runner.invoke(
        app,
        [
            "acceptance",
            "next-steps",
            "--project-root",
            str(tmp_path),
            "--artifact-root",
            str(tmp_path / "artifacts"),
        ],
    )

    assert result.exit_code == 0
    assert "Acceptance next steps" in result.output
    assert "[bootstrap_local]" in result.output
    assert "docs/plans/external-evidence-runbook.md" in result.output


def test_acceptance_next_steps_report_marks_prd6_cloudflare_dns_failure_explicitly(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    db_path = tmp_path / "data" / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    connection.execute(
        "insert into drafts (id, post_type, status) values (?, ?, ?)",
        (7, "carousel", "drafting"),
    )
    connection.commit()
    connection.close()
    _write_json(
        tmp_path / "artifacts" / "tunnel-smoke.json",
        {
            "provider": "cloudflared",
            "public_url_prefix": "https://demo.trycloudflare.com",
            "failure_kind": "dns_resolution",
            "hostname_resolution_failed": True,
            "failures": ["<urlopen error [Errno 8] nodename nor servname provided, or not known>"],
        },
    )

    report = build_acceptance_next_steps_report(tmp_path, tmp_path / "artifacts")
    prd6_step = next(step for step in report.steps if step.key == "PRD6.AC6_1")

    assert "hostname did not resolve from this environment" in prd6_step.summary
    assert "POST_RELAY_NGROK_AUTHTOKEN" in prd6_step.summary
    assert prd6_step.command is None


def test_acceptance_next_steps_report_suggests_prd6_ngrok_fallback_when_token_ready(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("NGROK_AUTHTOKEN=ngrok-token\n", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    db_path = tmp_path / "data" / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    connection.execute(
        "insert into drafts (id, post_type, status) values (?, ?, ?)",
        (7, "carousel", "drafting"),
    )
    connection.commit()
    connection.close()
    _write_json(
        tmp_path / "artifacts" / "tunnel-smoke.json",
        {
            "provider": "cloudflared",
            "public_url_prefix": "https://demo.trycloudflare.com",
            "failure_kind": "dns_resolution",
            "hostname_resolution_failed": True,
            "failures": ["<urlopen error [Errno 8] nodename nor servname provided, or not known>"],
        },
    )

    report = build_acceptance_next_steps_report(tmp_path, tmp_path / "artifacts")
    prd6_step = next(step for step in report.steps if step.key == "PRD6.AC6_1")

    assert "Retry with ngrok as the fallback provider" in prd6_step.summary
    assert prd6_step.command is not None
    assert "--provider ngrok" in prd6_step.command
    assert "--post-id 7" in prd6_step.command


def test_acceptance_next_steps_report_marks_prd11_slo_missing_import_explicitly(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    _write_json(
        tmp_path / "artifacts" / "hosted-uptime-summary.json",
        {
            "ac11_5_status": "FAIL",
            "coverage_span_days": 0.0,
            "failure_kinds": ["missing_health_observations", "missing_latest_import"],
            "missing_health_observations": True,
            "missing_latest_import": True,
            "failures": ["Hosted service health observations are missing for the requested SLO window."],
        },
    )
    (tmp_path / "artifacts" / "monitor-export.template.json").write_text("[]", encoding="utf-8")
    _write_json(
        tmp_path / "artifacts" / "cloudwatch-health-discovery.json",
        {
            "candidates": [
                {"instance_id": "i-123", "instance_name": "post-relay-api"},
            ]
        },
    )

    report = build_acceptance_next_steps_report(tmp_path, tmp_path / "artifacts")
    prd11_step = next(step for step in report.steps if step.key == "PRD11.AC11_5")

    assert "blocked on confirming which discovered CloudWatch candidate is the real Post Relay service" in prd11_step.summary
    assert prd11_step.command == ".venv/bin/post-relay hosted monitor-source-template --discovery-file artifacts/cloudwatch-health-discovery.json --output artifacts/hosted-monitor-source.json"


def test_acceptance_next_steps_report_marks_prd11_slo_ownership_conflicts_explicitly(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    _write_json(
        tmp_path / "artifacts" / "hosted-uptime-summary.json",
        {
            "ac11_5_status": "FAIL",
            "coverage_span_days": 0.0,
            "failure_kinds": ["missing_health_observations", "missing_latest_import"],
            "missing_health_observations": True,
            "missing_latest_import": True,
            "failures": ["Hosted service health observations are missing for the requested SLO window."],
        },
    )
    _write_json(
        tmp_path / "artifacts" / "cloudwatch-health-discovery.json",
        {
            "named_resource_matches": {
                "cloudformation": [],
                "load_balancers": [],
                "target_groups": [],
                "ecr": [],
                "logs": [],
                "ssm": [],
                "secretsmanager": [],
                "kms": ["alias/post-relay-meta-v1"],
            },
            "named_resource_provenance": {
                "kms": [
                    "alias/post-relay-meta-v1 (us-west-2): CreateAlias by root at 2026-05-29T11:51:18+00:00",
                    "alias/post-relay-meta-v1 (us-west-2): DescribeKey by root at 2026-05-29T12:00:00+00:00",
                ],
                "kms_bindings": [
                    "alias/post-relay-meta-v1 (us-west-2): key policy principals = arn:aws:iam::273759452171:root",
                    "alias/post-relay-meta-v1 (us-west-2): no grants",
                    "alias/post-relay-meta-v1 (us-west-2): no resource tags",
                ],
                "kms_usage": [
                    "alias/post-relay-meta-v1 (us-west-2): Decrypt by arn:aws:iam::273759452171:role/post-relay-task-role at 2026-05-29T12:05:00+00:00"
                ],
            },
            "candidates": [
                {
                    "instance_id": "i-123",
                    "instance_name": "clawdbot-gateway",
                    "ownership_conflict_detected": True,
                    "ownership_conflict_reason": "candidate metadata references another app keyword: clawdbot",
                },
            ],
        },
    )

    report = build_acceptance_next_steps_report(tmp_path, tmp_path / "artifacts")
    readiness_check = next(check for check in report.readiness.checks if check.key == "hosted_monitor_source")
    prd11_step = next(step for step in report.steps if step.key == "PRD11.AC11_5")

    assert "local root-performed KMS management activity plus observed KMS usage provenance" in readiness_check.summary
    assert "local root-performed KMS management activity plus observed KMS usage provenance" in prd11_step.summary
    assert prd11_step.command == ".venv/bin/post-relay hosted monitor-source-template --discovery-file artifacts/cloudwatch-health-discovery.json --output artifacts/hosted-monitor-source.json"


def test_acceptance_next_steps_report_treats_root_only_kms_usage_as_unconfirmed_hosted_identity(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    _write_json(
        tmp_path / "artifacts" / "hosted-uptime-summary.json",
        {
            "ac11_5_status": "FAIL",
            "coverage_span_days": 0.0,
            "failure_kinds": ["missing_health_observations", "missing_latest_import"],
            "missing_health_observations": True,
            "missing_latest_import": True,
            "failures": ["Hosted service health observations are missing for the requested SLO window."],
        },
    )
    _write_json(
        tmp_path / "artifacts" / "cloudwatch-health-discovery.json",
        {
            "named_resource_matches": {
                "cloudformation": [],
                "load_balancers": [],
                "target_groups": [],
                "ecr": [],
                "logs": [],
                "ssm": [],
                "secretsmanager": [],
                "kms": ["alias/post-relay-meta-v1"],
            },
            "named_resource_provenance": {
                "kms": [
                    "alias/post-relay-meta-v1 (us-west-2): CreateAlias by root at 2026-05-29T11:51:18+00:00",
                    "alias/post-relay-meta-v1 (us-west-2): DescribeKey by root at 2026-05-29T12:00:00+00:00",
                ],
                "kms_bindings": [
                    "alias/post-relay-meta-v1 (us-west-2): key policy principals = arn:aws:iam::273759452171:root",
                    "alias/post-relay-meta-v1 (us-west-2): no grants",
                    "alias/post-relay-meta-v1 (us-west-2): no resource tags",
                ],
                "kms_usage": [
                    "alias/post-relay-meta-v1 (us-west-2): GenerateDataKey by arn:aws:iam::273759452171:root at 2026-05-29T12:05:00+00:00",
                    "alias/post-relay-meta-v1 (us-west-2): Decrypt by arn:aws:iam::273759452171:root at 2026-05-29T12:05:01+00:00",
                ],
            },
            "candidates": [
                {
                    "instance_id": "i-123",
                    "instance_name": "clawdbot-gateway",
                    "ownership_conflict_detected": True,
                    "ownership_conflict_reason": "candidate metadata references another app keyword: clawdbot",
                },
            ],
        },
    )

    report = build_acceptance_next_steps_report(tmp_path, tmp_path / "artifacts")
    readiness_check = next(check for check in report.readiness.checks if check.key == "hosted_monitor_source")
    prd11_step = next(step for step in report.steps if step.key == "PRD11.AC11_5")

    assert "the key itself has only a root principal with no grants" in readiness_check.summary
    assert "the key itself has only a root principal with no grants" in prd11_step.summary


def test_acceptance_next_steps_report_returns_prd11_import_step_after_monitor_source_is_ready(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    _write_json(
        tmp_path / "artifacts" / "hosted-uptime-summary.json",
        {
            "ac11_5_status": "FAIL",
            "coverage_span_days": 0.0,
            "failure_kinds": ["missing_health_observations", "missing_latest_import"],
            "missing_health_observations": True,
            "missing_latest_import": True,
            "failures": ["Hosted service health observations are missing for the requested SLO window."],
        },
    )
    (tmp_path / "artifacts" / "monitor-export.template.json").write_text("[]", encoding="utf-8")
    (tmp_path / "artifacts" / "source-proof.txt").write_text("ops note", encoding="utf-8")
    _write_json(
        tmp_path / "artifacts" / "hosted-monitor-source.json",
        {
            "service_name": "Post Relay hosted production",
            "confirmed_by": "andrew",
            "checked_at": "2026-05-29T19:30:00+00:00",
            "selection_reason": "Confirmed against deployment notes.",
            "source_type": "cloudwatch_ec2",
            "region_name": "us-east-1",
            "namespace": "AWS/EC2",
            "metric_name": "StatusCheckFailed",
            "statistic": "Maximum",
            "selected_candidate_instance_id": "i-123",
            "dimensions": [{"Name": "InstanceId", "Value": "i-123"}],
            "evidence_reference": "source-proof.txt",
        },
    )

    report = build_acceptance_next_steps_report(tmp_path, tmp_path / "artifacts")
    prd11_step = next(step for step in report.steps if step.key == "PRD11.AC11_5")

    assert "no imported 30-day monitor observations yet" in prd11_step.summary
    assert "confirmed hosted monitor source" in prd11_step.summary
    assert prd11_step.command == ".venv/bin/post-relay hosted cloudwatch-slo-audit --namespace AWS/EC2 --metric-name StatusCheckFailed --dimension InstanceId=i-123 --region us-east-1 --window-days 30 --period-seconds 1800 --statistic Maximum --fail-when-above 0 --output-file monitor-export.json --db data/hosted.sqlite --json-out artifacts/hosted-uptime-summary.json"


def test_acceptance_next_steps_report_marks_prd11_tenant_attestation_incomplete_explicitly(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.default_lightroom_modules_dir",
        lambda: tmp_path / "MissingLightroomModules",
    )
    monkeypatch.setattr(
        "post_relay.acceptance_evidence.detect_lightroom_application",
        lambda platform: (None, None),
    )
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config" / "photo_sources.yaml").write_text("photo_sources: []\n", encoding="utf-8")
    _write_json(
        tmp_path / "artifacts" / "hosted-pen-test.json",
        {
            "ac11_3_status": "FAIL",
            "failure_kinds": ["incomplete_external_attestation"],
            "missing_external_attestation": False,
            "incomplete_external_attestation": True,
            "failures": ["External pen-test attestation is incomplete."],
        },
    )
    (tmp_path / "artifacts" / "tenant-pen-test-template.md").write_text("placeholder\n", encoding="utf-8")

    report = build_acceptance_next_steps_report(tmp_path, tmp_path / "artifacts")
    prd11_step = next(step for step in report.steps if step.key == "PRD11.AC11_3")

    assert "incomplete external attestation data" in prd11_step.summary
    assert "assessor/date/scope/findings/evidence fields" in prd11_step.summary


def test_acceptance_evidence_report_marks_prd12_runtime_host_mismatch_explicitly(tmp_path: Path):
    root = tmp_path / "artifacts"
    root.mkdir()
    _write_json(
        root / "lightroom-validation-windows.json",
        {
            "detected_runtime_host_platform": "macos",
            "detected_runtime_host_matches_requested_platform": False,
            "detected_lightroom_supported_for_plugin_sdk": True,
            "installed_bundle_present": True,
            "plugin_bundle_valid": True,
            "publish_service_visible": False,
            "publish_five_photos_ok": False,
            "attestation_present": False,
            "attestation_sha256": None,
            "attestation_checked_at": None,
            "attestation_attested_by": None,
            "attestation_lightroom_version": None,
            "attestation_tested_photo_count": 0,
            "attestation_evidence_reference": None,
            "attestation_evidence_sha256": None,
            "attestation_failures": ["Runtime attestation field 'checked_at' is missing."],
            "errors": [
                "Requested Lightroom runtime validation platform 'windows' does not match the current host platform 'macos'. Capture this artifact on a matching host."
            ],
        },
    )

    report = build_acceptance_evidence_report(root)
    rendered = render_acceptance_evidence_report(report)

    assert "PRD12.AC12_1_AC12_4_WIN: FAIL" in rendered
    assert "detected_runtime_host_matches_requested_platform is not true" in rendered
    assert "requested runtime platform does not match current host platform 'macos'" in rendered


def test_acceptance_evidence_report_marks_prd6_dns_failure_explicitly(tmp_path: Path):
    root = tmp_path / "artifacts"
    root.mkdir()
    _write_json(
        root / "tunnel-smoke.json",
        {
            "smoke_run_id": "tunnel-smoke-1-abc123",
            "provider": "cloudflared",
            "public_url_prefix": "https://demo.trycloudflare.com",
            "media_url": "https://demo.trycloudflare.com/media/1/token.jpg",
            "http_status": 0,
            "content_type": "",
            "content_length": 0,
            "content_sha256": "",
            "launch_within_target": True,
            "failure_kind": "dns_resolution",
            "hostname_resolution_failed": True,
            "ac6_1_status": "FAIL",
            "failures": ["<urlopen error [Errno 8] nodename nor servname provided, or not known>"],
        },
    )

    report = build_acceptance_evidence_report(root)
    rendered = render_acceptance_evidence_report(report)

    assert "PRD6.AC6_1: FAIL" in rendered
    assert "hostname_resolution_failed is true" in rendered
    assert "failure_kind is 'dns_resolution'" in rendered


def test_acceptance_evidence_report_marks_prd11_tenant_attestation_failure_explicitly(tmp_path: Path):
    root = tmp_path / "artifacts"
    root.mkdir()
    _write_json(
        root / "hosted-pen-test.json",
        {
            "ac11_3_status": "FAIL",
            "local_checks_passed": True,
            "external_attestation_present": False,
            "external_attestation_sha256": "abc123",
            "external_attestation_fields": {},
            "external_attestation_evidence_sha256": None,
            "failure_kinds": ["incomplete_external_attestation"],
            "missing_external_attestation": False,
            "incomplete_external_attestation": True,
            "external_attestation_failures": ["External pen-test attestation section is blank: - Assessor / firm:"],
            "failures": ["External pen-test attestation is incomplete."],
        },
    )

    report = build_acceptance_evidence_report(root)
    rendered = render_acceptance_evidence_report(report)

    assert "PRD11.AC11_3: FAIL" in rendered
    assert "incomplete_external_attestation is true" in rendered
    assert "failure_kinds includes 'incomplete_external_attestation'" in rendered


def test_acceptance_evidence_report_marks_prd11_slo_failure_explicitly(tmp_path: Path):
    root = tmp_path / "artifacts"
    root.mkdir()
    _write_json(
        root / "hosted-uptime-summary.json",
        {
            "ac11_5_status": "FAIL",
            "total_checks": 0,
            "coverage_span_days": 0.0,
            "observed_availability": 1.0,
            "latest_observation": None,
            "latest_import": None,
            "failure_kinds": ["missing_health_observations", "insufficient_coverage_span", "missing_latest_import"],
            "missing_health_observations": True,
            "insufficient_coverage_span": True,
            "missing_latest_import": True,
            "failures": ["Hosted service health observations are missing for the requested SLO window."],
        },
    )

    report = build_acceptance_evidence_report(root)
    rendered = render_acceptance_evidence_report(report)

    assert "PRD11.AC11_5: FAIL" in rendered
    assert "missing_health_observations is true" in rendered
    assert "failure_kinds includes 'missing_health_observations'" in rendered
    assert "insufficient_coverage_span is true" in rendered
    assert "missing_latest_import is true" in rendered


def test_acceptance_evidence_report_marks_prd12_unsupported_lightroom_variant_explicitly(tmp_path: Path):
    root = tmp_path / "artifacts"
    root.mkdir()
    _write_json(
        root / "lightroom-validation-macos.json",
        {
            "detected_runtime_host_platform": "macos",
            "detected_runtime_host_matches_requested_platform": True,
            "detected_lightroom_product_variant": "lightroom_cloud",
            "detected_lightroom_supported_for_plugin_sdk": False,
            "installed_bundle_present": True,
            "plugin_bundle_valid": True,
            "publish_service_visible": False,
            "publish_five_photos_ok": False,
            "attestation_present": False,
            "attestation_sha256": None,
            "attestation_checked_at": None,
            "attestation_attested_by": None,
            "attestation_lightroom_version": "9.1",
            "attestation_tested_photo_count": 0,
            "attestation_evidence_reference": None,
            "attestation_evidence_sha256": None,
            "attestation_failures": ["Runtime attestation field 'checked_at' is missing."],
            "errors": [
                "Detected installed Adobe Lightroom app is not Lightroom Classic; the Lua Lightroom plugin SDK targets Lightroom Classic."
            ],
        },
    )

    report = build_acceptance_evidence_report(root)
    rendered = render_acceptance_evidence_report(report)

    assert "PRD12.AC12_1_AC12_4: FAIL" in rendered
    assert "detected_lightroom_supported_for_plugin_sdk is false" in rendered
    assert "detected_lightroom_product_variant is 'lightroom_cloud'" in rendered


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

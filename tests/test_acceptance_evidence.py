from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from post_relay.acceptance_evidence import (
    build_acceptance_evidence_report,
    build_acceptance_next_steps_report,
    build_acceptance_readiness_report,
    bootstrap_acceptance_local_prerequisites,
    render_acceptance_evidence_report,
    render_acceptance_bootstrap_report,
    render_acceptance_next_steps_report,
    render_acceptance_readiness_report,
)
from post_relay.cli import app


runner = CliRunner()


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
    _write_json(root / "llm-benchmark.json", {"ac1_status": "PASS", "ac2_status": "PASS"})
    _write_json(root / "vision-benchmark.json", {"ac5_2_status": "PASS"})
    _write_json(root / "tunnel-smoke.json", {"ac6_1_status": "PASS"})
    _write_json(root / "reel-validation.json", {"status": "published", "meta_called": True})
    _write_json(root / "hosted-kms-audit.json", {"ac11_2_status": "PASS"})
    _write_json(root / "hosted-pen-test.json", {"ac11_3_status": "PASS"})
    _write_json(root / "hosted-uptime-summary.json", {"ac11_5_status": "PASS"})
    _write_json(root / "lightroom-validation-macos.json", {"publish_service_visible": True, "publish_five_photos_ok": True})
    _write_json(root / "lightroom-validation-windows.json", {"publish_service_visible": True, "publish_five_photos_ok": True})
    _write_json(root / "adobe-plugin-validation.json", {"basic_validation_passed": True})

    report = build_acceptance_evidence_report(root)

    assert report.passed_count == 10
    assert all(check.status == "PASS" for check in report.checks)


def test_cli_acceptance_evidence_status_renders_failures_and_passes(tmp_path: Path):
    root = tmp_path / "artifacts"
    root.mkdir()
    _write_json(root / "llm-benchmark.json", {"ac1_status": "PASS", "ac2_status": "FAIL"})
    _write_json(root / "vision-benchmark.json", {"ac5_2_status": "PASS"})

    result = runner.invoke(
        app,
        ["acceptance", "evidence-status", "--artifact-root", str(root)],
    )

    assert result.exit_code == 0
    assert "Acceptance evidence status" in result.output
    assert "PRD1.AC1_AC2: FAIL" in result.output
    assert "PRD5.AC5_2: PASS" in result.output
    assert "ac2_status='FAIL' (expected 'PASS')" in result.output


def test_acceptance_readiness_report_marks_missing_prerequisites(tmp_path: Path):
    report = build_acceptance_readiness_report(tmp_path)
    rendered = render_acceptance_readiness_report(report)

    assert report.ready_count == 2
    assert report.total_count == 10
    assert "Acceptance readiness status" in rendered
    assert "env_file: MISSING" in rendered
    assert "ffmpeg: READY" in rendered
    assert "ffprobe: READY" in rendered


def test_cli_acceptance_readiness_status_reads_present_project_files(tmp_path: Path):
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "artifacts").mkdir()
    (tmp_path / ".env").write_text(
        "\n".join(
            [
                "POST_RELAY_ANTHROPIC_API_KEY=sk-ant-test",
                "POST_RELAY_META_ACCESS_TOKEN=test-token",
                "POST_RELAY_INSTAGRAM_ACCOUNT_ID=17841400498120050",
                "POST_RELAY_NGROK_AUTHTOKEN=ngrok-token",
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


def test_acceptance_next_steps_report_prioritizes_bootstrap_and_live_gaps(tmp_path: Path):
    report = build_acceptance_next_steps_report(tmp_path, tmp_path / "artifacts")
    rendered = render_acceptance_next_steps_report(report)

    assert report.steps[0].key == "bootstrap_local"
    assert "Acceptance next steps" in rendered
    assert "analytics llm-benchmark-run --help" in rendered
    assert "vision benchmark --help" in rendered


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


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

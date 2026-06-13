from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from PIL import Image
import pytest
from typer.testing import CliRunner

from post_relay.cli import app
from post_relay.db import connect_db, initialize_db
from post_relay.hosted_monitoring import CloudWatchHealthDiscoveryReport, CloudWatchHealthExportReport
from post_relay.repository import create_r2_staged_object_record, list_candidate_group_photo_paths


runner = CliRunner()


def test_cli_hosted_print_config_renders_runtime_summary(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
                "POST_RELAY_HOSTED_PUBLISH_QUEUE_MODE=redis_queue",
                "POST_RELAY_HOSTED_REDIS_URL=redis://localhost:6379/5",
                "POST_RELAY_HOSTED_MEDIA_STORAGE_MODE=local_filesystem",
            ]
        )
    )

    result = runner.invoke(app, ["hosted", "print-config", "--env-file", str(env_file)])

    assert result.exit_code == 0
    assert "Hosted Runtime Config" in result.output
    assert "Queue mode: redis_queue" in result.output
    assert "Redis URL: redis://localhost:6379/5" in result.output
    assert "Master key: [configured]" in result.output


def test_python_module_cli_invocation_executes_commands(tmp_path: Path):
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir()
    env = os.environ.copy()
    existing_pythonpath = env.get("PYTHONPATH", "")
    src_path = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = src_path if not existing_pythonpath else f"{src_path}{os.pathsep}{existing_pythonpath}"

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "post_relay.cli",
            "acceptance",
            "evidence-status",
            "--artifact-root",
            artifact_root.as_posix(),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert result.returncode == 0
    assert "Acceptance evidence status" in result.stdout
    assert "Passing checks: 0/10" in result.stdout


def test_cli_hosted_export_cloudwatch_health_writes_importable_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    captured: dict[str, object] = {}

    def fake_build_cloudwatch_health_export(**kwargs):
        captured["kwargs"] = kwargs
        return CloudWatchHealthExportReport(
            namespace="AWS/EC2",
            metric_name="StatusCheckFailed",
            statistic="Maximum",
            period_seconds=300,
            region_name="us-east-1",
            dimensions=({"Name": "InstanceId", "Value": "i-123"},),
            window_days=30,
            fail_when_above=0.0,
            datapoint_count=1,
            ok_count=1,
            fail_count=0,
            first_checked_at="2026-05-01T00:00:00+00:00",
            last_checked_at="2026-05-01T00:00:00+00:00",
            observations=(
                {
                    "status": "ok",
                    "detail": "CloudWatch AWS/EC2/StatusCheckFailed",
                    "latency_ms": 0,
                    "checked_at": "2026-05-01T00:00:00+00:00",
                },
            ),
        )

    monkeypatch.setattr("post_relay.cli.build_cloudwatch_health_export", fake_build_cloudwatch_health_export)

    output_path = tmp_path / "monitor-export.json"
    result = runner.invoke(
        app,
        [
            "hosted",
            "export-cloudwatch-health",
            "--namespace",
            "AWS/EC2",
            "--metric-name",
            "StatusCheckFailed",
            "--dimension",
            "InstanceId=i-123",
            "--region",
            "us-east-1",
            "--output-file",
            str(output_path),
        ],
    )

    assert result.exit_code == 0
    assert "Hosted CloudWatch Health Export" in result.output
    assert "CloudWatch health observations JSON written to" in result.output
    assert output_path.exists()
    assert captured["kwargs"]["dimensions"] == [{"Name": "InstanceId", "Value": "i-123"}]


def test_cli_hosted_discover_cloudwatch_health_writes_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    class FakeCandidate:
        region_name = "us-east-1"
        namespace = "AWS/EC2"
        metric_name = "StatusCheckFailed"
        statistic = "Maximum"
        period_seconds = 300
        fail_when_above = 0.0
        dimensions = ({"Name": "InstanceId", "Value": "i-123"},)
        instance_id = "i-123"
        instance_state = "running"
        instance_name = "post-relay-api"
        key_name = None
        launch_time = "2026-05-01T00:00:00+00:00"
        private_ip_address = "10.0.1.10"
        public_ip_address = "54.1.2.3"
        private_dns_name = "ip-10-0-1-10.ec2.internal"
        public_dns_name = "ec2-54-1-2-3.compute.amazonaws.com"
        vpc_id = "vpc-123"
        subnet_id = "subnet-123"
        security_group_names = ("post-relay-sg",)
        ownership_conflict_detected = False
        ownership_conflict_reason = None
        matched_keyword = "relay"
        datapoint_count = 288
        ok_count = 288
        fail_count = 0
        first_checked_at = "2026-05-01T00:00:00+00:00"
        last_checked_at = "2026-05-30T00:00:00+00:00"
        suggested_command = ".venv/bin/post-relay hosted cloudwatch-slo-audit --dimension InstanceId=i-123"

    monkeypatch.setattr(
        "post_relay.cli.discover_cloudwatch_health_candidates",
        lambda **kwargs: CloudWatchHealthDiscoveryReport(
            region_names=("us-east-1",),
            namespace="AWS/EC2",
            metric_name="StatusCheckFailed",
            statistic="Maximum",
            period_seconds=300,
            window_days=30,
            fail_when_above=0.0,
            keyword="relay",
            candidate_count=1,
            named_resource_matches={"cloudformation": ("post-relay-prod",), "load_balancers": (), "target_groups": (), "ecr": (), "logs": (), "ssm": (), "secretsmanager": (), "acm": (), "ecs": (), "lambda": (), "apigateway": (), "apigatewayv2": (), "rds": (), "autoscaling": (), "kms": ()},
            candidates=(FakeCandidate(),),
        ),
    )

    json_out = tmp_path / "cloudwatch-discovery.json"
    result = runner.invoke(
        app,
        [
            "hosted",
            "discover-cloudwatch-health",
            "--region",
            "us-east-1",
            "--keyword",
            "relay",
            "--json-out",
            str(json_out),
        ],
    )

    assert result.exit_code == 0
    assert "Hosted CloudWatch Health Discovery" in result.output
    assert "cloudformation: post-relay-prod" in result.output
    assert "post-relay-api (i-123)" in result.output
    assert "CloudWatch health discovery JSON written to" in result.output
    assert json_out.exists()


def test_cli_hosted_discover_cloudwatch_health_all_enabled_regions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    captured: dict[str, object] = {}

    class FakeCandidate:
        region_name = "us-east-1"
        namespace = "AWS/EC2"
        metric_name = "StatusCheckFailed"
        statistic = "Maximum"
        period_seconds = 300
        fail_when_above = 0.0
        dimensions = ({"Name": "InstanceId", "Value": "i-123"},)
        instance_id = "i-123"
        instance_state = "running"
        instance_name = "post-relay-api"
        key_name = None
        launch_time = "2026-05-01T00:00:00+00:00"
        private_ip_address = "10.0.1.10"
        public_ip_address = "54.1.2.3"
        private_dns_name = "ip-10-0-1-10.ec2.internal"
        public_dns_name = "ec2-54-1-2-3.compute.amazonaws.com"
        vpc_id = "vpc-123"
        subnet_id = "subnet-123"
        security_group_names = ("post-relay-sg",)
        ownership_conflict_detected = False
        ownership_conflict_reason = None
        matched_keyword = None
        datapoint_count = 288
        ok_count = 288
        fail_count = 0
        first_checked_at = "2026-05-01T00:00:00+00:00"
        last_checked_at = "2026-05-30T00:00:00+00:00"
        suggested_command = ".venv/bin/post-relay hosted cloudwatch-slo-audit --dimension InstanceId=i-123"

    monkeypatch.setattr("post_relay.cli.discover_enabled_aws_regions", lambda: ("us-east-1", "eu-west-1"))

    def fake_discover(**kwargs):
        captured["region_names"] = kwargs["region_names"]
        return CloudWatchHealthDiscoveryReport(
            region_names=("us-east-1", "eu-west-1"),
            namespace="AWS/EC2",
            metric_name="StatusCheckFailed",
            statistic="Maximum",
            period_seconds=300,
            window_days=30,
            fail_when_above=0.0,
            keyword=None,
            candidate_count=1,
            named_resource_matches={"cloudformation": (), "load_balancers": (), "target_groups": (), "ecr": (), "logs": (), "ssm": (), "secretsmanager": (), "acm": (), "ecs": (), "lambda": (), "apigateway": (), "apigatewayv2": (), "rds": (), "autoscaling": (), "kms": ()},
            candidates=(FakeCandidate(),),
        )

    monkeypatch.setattr("post_relay.cli.discover_cloudwatch_health_candidates", fake_discover)

    result = runner.invoke(
        app,
        [
            "hosted",
            "discover-cloudwatch-health",
            "--all-enabled-regions",
        ],
    )

    assert result.exit_code == 0
    assert captured["region_names"] == ["us-east-1", "eu-west-1"]


def test_cli_hosted_monitor_source_template_writes_file(tmp_path: Path):
    discovery_path = tmp_path / "cloudwatch-discovery.json"
    discovery_path.write_text(
        json.dumps(
            {
                "candidates": [
                    {
                        "region_name": "us-east-1",
                        "instance_id": "i-123",
                        "instance_name": "post-relay-api",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    output_path = tmp_path / "hosted-monitor-source.json"

    result = runner.invoke(
        app,
        [
            "hosted",
            "monitor-source-template",
            "--discovery-file",
            str(discovery_path),
            "--output",
            str(output_path),
        ],
    )

    payload = json.loads(output_path.read_text(encoding="utf-8"))
    assert result.exit_code == 0
    assert "Hosted monitor source template written to" in result.output
    assert payload["candidate_summaries"][0]["instance_id"] == "i-123"
    assert payload["service_name"] == ""


def test_cli_hosted_cloudwatch_slo_audit_runs_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def fake_build_cloudwatch_health_export(**kwargs):
        return CloudWatchHealthExportReport(
            namespace="AWS/EC2",
            metric_name="StatusCheckFailed",
            statistic="Maximum",
            period_seconds=300,
            region_name="us-east-1",
            dimensions=({"Name": "InstanceId", "Value": "i-123"},),
            window_days=30,
            fail_when_above=0.0,
            datapoint_count=1,
            ok_count=1,
            fail_count=0,
            first_checked_at="2026-05-01T00:00:00+00:00",
            last_checked_at="2026-05-01T00:00:00+00:00",
            observations=(
                {
                    "status": "ok",
                    "detail": "CloudWatch AWS/EC2/StatusCheckFailed",
                    "latency_ms": 0,
                    "checked_at": "2026-05-01T00:00:00+00:00",
                },
            ),
        )

    class FakeSloReport:
        ac11_5_status = "PASS"
        window_days = 30
        target_availability = 0.995
        observed_availability = 1.0
        total_checks = 1
        failed_checks = 0
        coverage_span_days = 29.0
        latest_import = {"source_path": "/tmp/monitor-export.json", "imported_count": 1}
        failures = ()

        def to_payload(self):
            return {"ac11_5_status": "PASS"}

    monkeypatch.setattr("post_relay.cli.build_cloudwatch_health_export", fake_build_cloudwatch_health_export)
    monkeypatch.setattr("post_relay.cli.build_hosted_slo_audit_report", lambda db_path, window_days: FakeSloReport())

    output_path = tmp_path / "monitor-export.json"
    db_path = tmp_path / "hosted.sqlite"
    json_out = tmp_path / "hosted-uptime-summary.json"
    result = runner.invoke(
        app,
        [
            "hosted",
            "cloudwatch-slo-audit",
            "--namespace",
            "AWS/EC2",
            "--metric-name",
            "StatusCheckFailed",
            "--dimension",
            "InstanceId=i-123",
            "--region",
            "us-east-1",
            "--output-file",
            str(output_path),
            "--db",
            str(db_path),
            "--json-out",
            str(json_out),
        ],
    )

    assert result.exit_code == 0
    assert "Hosted CloudWatch Health Export" in result.output
    assert "Imported 1 hosted health observations into" in result.output
    assert "Hosted SLO audit JSON written to" in result.output
    assert output_path.exists()
    assert json_out.exists()


def test_cli_hosted_serve_loads_settings_and_applies_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
                "POST_RELAY_HOSTED_HOST=127.0.0.1",
                "POST_RELAY_HOSTED_PORT=9010",
            ]
        )
    )
    captured: dict[str, object] = {}

    def fake_serve(settings):
        captured["settings"] = settings

    monkeypatch.setattr("post_relay.cli.serve_hosted_api_from_settings", fake_serve)

    result = runner.invoke(
        app,
        [
            "hosted",
            "serve",
            "--env-file",
            str(env_file),
            "--host",
            "0.0.0.0",
            "--port",
            "9133",
        ],
    )

    assert result.exit_code == 0
    settings = captured["settings"]
    assert settings.host == "0.0.0.0"
    assert settings.port == 9133
    assert settings.master_key == "test-master-key"


def test_cli_hosted_doctor_renders_readiness_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
            ]
        )
    )
    monkeypatch.setattr(
        "post_relay.cli.build_hosted_service_health_from_settings",
        lambda settings: {"status": "ok", "db_ready": True, "storage_ready": True, "queue_ready": True},
    )

    result = runner.invoke(app, ["hosted", "doctor", "--env-file", str(env_file)])

    assert result.exit_code == 0
    assert "Hosted Runtime Health" in result.output
    assert "status: ok" in result.output
    assert "queue_ready: True" in result.output


def test_cli_hosted_meta_kms_audit_writes_fail_artifact(tmp_path: Path):
    env_file = tmp_path / ".env"
    artifact_path = tmp_path / "hosted-kms-audit.json"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
            ]
        )
    )

    result = runner.invoke(
        app,
        ["hosted", "meta-kms-audit", "--env-file", str(env_file), "--json-out", str(artifact_path)],
    )

    assert result.exit_code == 2
    assert "Hosted Meta KMS Audit" in result.output
    assert "ac11_2_status: FAIL" in result.output
    assert "Hosted Meta KMS audit JSON written to" in result.output
    assert "\"ac11_2_status\": \"FAIL\"" in artifact_path.read_text(encoding="utf-8")


def test_cli_hosted_meta_kms_audit_writes_fail_artifact_when_runtime_config_missing(tmp_path: Path):
    artifact_path = tmp_path / "hosted-kms-audit.json"

    result = runner.invoke(
        app,
        ["hosted", "meta-kms-audit", "--env-file", str(tmp_path / ".env"), "--json-out", str(artifact_path)],
    )

    assert result.exit_code == 2
    assert "Hosted Meta KMS Audit" in result.output
    assert "runtime configuration" in artifact_path.read_text(encoding="utf-8")


def test_cli_hosted_slo_audit_writes_fail_artifact(tmp_path: Path):
    artifact_path = tmp_path / "hosted-uptime-summary.json"

    result = runner.invoke(
        app,
        ["hosted", "slo-audit", "--db", str(tmp_path / "hosted.sqlite"), "--json-out", str(artifact_path)],
    )

    assert result.exit_code == 2
    assert "Hosted SLO Audit" in result.output
    assert "ac11_5_status: FAIL" in result.output
    assert "Hosted SLO audit JSON written to" in result.output
    assert "\"ac11_5_status\": \"FAIL\"" in artifact_path.read_text(encoding="utf-8")


def test_cli_hosted_import_health_observations_enables_slo_audit_pass(tmp_path: Path):
    import_path = tmp_path / "health.json"
    artifact_path = tmp_path / "hosted-uptime-summary.json"
    now = datetime.now(timezone.utc)
    import_path.write_text(
        json.dumps(
            [
                {
                    "status": "ok",
                    "detail": "Imported monitor sample 1",
                    "latency_ms": 120,
                    "checked_at": (now - timedelta(days=29)).isoformat(timespec="seconds"),
                },
                {
                    "status": "ok",
                    "detail": "Imported monitor sample 2",
                    "latency_ms": 140,
                    "checked_at": (now - timedelta(days=14)).isoformat(timespec="seconds"),
                },
                {
                    "status": "ok",
                    "detail": "Imported monitor sample 3",
                    "latency_ms": 110,
                    "checked_at": now.isoformat(timespec="seconds"),
                },
            ],
            indent=2,
        ),
        encoding="utf-8",
    )

    import_result = runner.invoke(
        app,
        [
            "hosted",
            "import-health-observations",
            "--input-file",
            str(import_path),
            "--db",
            str(tmp_path / "hosted.sqlite"),
        ],
    )
    slo_result = runner.invoke(
        app,
        [
            "hosted",
            "slo-audit",
            "--db",
            str(tmp_path / "hosted.sqlite"),
            "--json-out",
            str(artifact_path),
        ],
    )

    assert import_result.exit_code == 0
    assert "Imported 3 hosted health observations" in import_result.output
    assert slo_result.exit_code == 0
    assert "ac11_5_status: PASS" in slo_result.output
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert artifact["ac11_5_status"] == "PASS"
    assert artifact["latest_import"] == {
        "source_path": import_path.resolve().as_posix(),
        "source_sha256": hashlib.sha256(import_path.read_bytes()).hexdigest(),
        "imported_count": 3,
        "first_checked_at": (now - timedelta(days=29)).isoformat(timespec="seconds"),
        "last_checked_at": now.isoformat(timespec="seconds"),
        "imported_at": artifact["latest_import"]["imported_at"],
    }


def test_cli_hosted_import_health_observations_still_fails_slo_audit_with_short_span(tmp_path: Path):
    import_path = tmp_path / "health.json"
    artifact_path = tmp_path / "hosted-uptime-summary.json"
    now = datetime.now(timezone.utc)
    import_path.write_text(
        json.dumps(
            [
                {
                    "status": "ok",
                    "detail": "Imported monitor sample 1",
                    "latency_ms": 120,
                    "checked_at": (now - timedelta(days=1)).isoformat(timespec="seconds"),
                },
                {
                    "status": "ok",
                    "detail": "Imported monitor sample 2",
                    "latency_ms": 140,
                    "checked_at": (now - timedelta(days=5)).isoformat(timespec="seconds"),
                },
                {
                    "status": "ok",
                    "detail": "Imported monitor sample 3",
                    "latency_ms": 110,
                    "checked_at": (now - timedelta(days=10)).isoformat(timespec="seconds"),
                },
            ],
            indent=2,
        ),
        encoding="utf-8",
    )

    import_result = runner.invoke(
        app,
        [
            "hosted",
            "import-health-observations",
            "--input-file",
            str(import_path),
            "--db",
            str(tmp_path / "hosted.sqlite"),
        ],
    )
    slo_result = runner.invoke(
        app,
        [
            "hosted",
            "slo-audit",
            "--db",
            str(tmp_path / "hosted.sqlite"),
            "--json-out",
            str(artifact_path),
        ],
    )

    assert import_result.exit_code == 0
    assert slo_result.exit_code == 2
    assert "coverage_span_days" in slo_result.output
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert artifact["ac11_5_status"] == "FAIL"
    assert artifact["latest_import"]["source_path"] == import_path.resolve().as_posix()


def test_cli_hosted_import_health_observations_rejects_invalid_status(tmp_path: Path):
    import_path = tmp_path / "health.jsonl"
    import_path.write_text('{"status":"warn","detail":"bad","latency_ms":10}\n', encoding="utf-8")

    result = runner.invoke(
        app,
        [
            "hosted",
            "import-health-observations",
            "--input-file",
            str(import_path),
            "--db",
            str(tmp_path / "hosted.sqlite"),
        ],
    )

    assert result.exit_code != 0
    assert "invalid status 'warn'" in result.output


def test_cli_acceptance_prepare_external_evidence_writes_templates(tmp_path: Path):
    env_file = tmp_path / ".env"
    artifact_root = tmp_path / "artifacts"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
            ]
        ),
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        [
            "acceptance",
            "prepare-external-evidence",
            "--project-root",
            str(tmp_path),
            "--artifact-root",
            str(artifact_root),
            "--env-file",
            str(env_file),
        ],
    )

    assert result.exit_code == 0
    assert "Prepared external evidence templates" in result.output
    assert (artifact_root / "tenant-pen-test-template.md").is_file()
    assert (artifact_root / "lightroom-attestation-macos.json").is_file()
    assert (artifact_root / "lightroom-attestation-windows.json").is_file()
    assert (artifact_root / "hosted-monitor-source.json").is_file()
    monitor_template = json.loads((artifact_root / "monitor-export.template.json").read_text(encoding="utf-8"))
    assert monitor_template[0]["latency_ms"] == "<integer-ms>"


def test_cli_hosted_tenant_isolation_audit_writes_fail_artifact_when_runtime_config_missing(tmp_path: Path):
    artifact_path = tmp_path / "hosted-pen-test.json"

    result = runner.invoke(
        app,
        ["hosted", "tenant-isolation-audit", "--env-file", str(tmp_path / ".env"), "--json-out", str(artifact_path)],
    )

    assert result.exit_code == 2
    assert "Hosted Tenant Isolation Audit" in result.output
    assert "Hosted tenant isolation audit JSON written to" in result.output
    assert "\"ac11_3_status\": \"FAIL\"" in artifact_path.read_text(encoding="utf-8")


def test_cli_hosted_tenant_attestation_template_writes_file(tmp_path: Path):
    env_file = tmp_path / ".env"
    output = tmp_path / "tenant-template.md"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
            ]
        )
    )

    result = runner.invoke(
        app,
        ["hosted", "tenant-attestation-template", "--env-file", str(env_file), "--output", str(output)],
    )

    assert result.exit_code == 0
    assert "Hosted tenant attestation template written to" in result.output
    text = output.read_text(encoding="utf-8")
    assert "# Hosted Tenant Isolation External Attestation" in text
    assert "Assessment date:" in text


def test_cli_hosted_worker_once_runs_and_prints_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
            ]
        )
    )

    class FakeResult:
        processed_attempt_id = "attempt-123"
        status = "published"
        detail = "processed by hosted worker"

    monkeypatch.setattr("post_relay.cli.run_hosted_publish_worker_once_from_settings", lambda settings: FakeResult())

    result = runner.invoke(app, ["hosted", "worker-once", "--env-file", str(env_file)])

    assert result.exit_code == 0
    assert "Hosted Worker Result" in result.output
    assert "processed_attempt_id: attempt-123" in result.output
    assert "status: published" in result.output


def test_cli_lightroom_runtime_attestation_template_writes_json(tmp_path: Path):
    output = tmp_path / "lightroom-attestation-macos.json"

    from unittest.mock import patch

    with patch(
        "post_relay.lightroom_plugin.detect_lightroom_application",
        return_value=("/Applications/Adobe Lightroom.app", "9.1"),
    ):
        result = runner.invoke(
            app,
            [
                "lightroom",
                "runtime-attestation-template",
                "--platform",
                "macos",
                "--modules-dir",
                str(tmp_path / "Modules"),
                "--output",
                str(output),
            ],
        )

    assert result.exit_code == 0
    assert "Lightroom runtime attestation template written to" in result.output
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["platform"] == "macos"
    assert payload["lightroom_app_path"] == "/Applications/Adobe Lightroom.app"
    assert payload["lightroom_version"] == "9.1"
    assert payload["publish_service_visible"] is False
    assert payload["publish_five_photos_ok"] is False
    assert payload["attested_by"] == ""
    assert payload["tested_photo_count"] == 0
    assert payload["evidence_reference"] == ""


def test_cli_hosted_worker_loop_runs_and_prints_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
            ]
        )
    )

    class FakeSummary:
        total_cycles = 3
        active_cycles = 1
        idle_cycles = 2
        total_processed_count = 1
        last_result_status = "idle"
        last_result_detail = "No due queued hosted publish attempts were found."

    monkeypatch.setattr("post_relay.cli.run_hosted_publish_worker_loop", lambda settings, **kwargs: FakeSummary())

    result = runner.invoke(
        app,
        [
            "hosted",
            "worker-loop",
            "--env-file",
            str(env_file),
            "--max-attempts",
            "5",
            "--poll-interval-seconds",
            "0.5",
            "--max-cycles",
            "3",
        ],
    )

    assert result.exit_code == 0
    assert "Hosted Worker Loop Summary" in result.output
    assert "total_cycles: 3" in result.output
    assert "total_processed_count: 1" in result.output


def test_cli_hosted_deployment_check_renders_report(monkeypatch: pytest.MonkeyPatch):
    class FakeReport:
        ready = True
        compose_path = Path("docker-compose.hosted.yml")
        dockerfile_path = Path("Dockerfile.hosted")
        services = ["api", "worker", "postgres", "redis", "minio"]
        missing_services = []
        api_command = "post-relay hosted serve --env-file /app/.env --host 0.0.0.0"
        worker_command = "post-relay hosted worker-loop --env-file /app/.env"
        required_env = {"POST_RELAY_HOSTED_DB": "present"}
        issues = []

    monkeypatch.setattr("post_relay.cli.build_hosted_deployment_report", lambda compose_path: FakeReport())
    monkeypatch.setattr(
        "post_relay.cli.render_hosted_deployment_report",
        lambda report: "Hosted Deployment Report\nready: True\nservices: api, worker, postgres, redis, minio",
    )

    result = runner.invoke(app, ["hosted", "deployment-check"])

    assert result.exit_code == 0
    assert "Hosted Deployment Report" in result.output
    assert "ready: True" in result.output


def test_cli_hosted_bootstrap_renders_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
            ]
        )
    )

    class FakeReport:
        ready = True
        db_initialized = True
        queue_ready = True
        storage_ready = True
        bucket_created = False

    monkeypatch.setattr("post_relay.cli.bootstrap_hosted_runtime_from_settings", lambda settings: FakeReport())
    monkeypatch.setattr(
        "post_relay.cli.render_hosted_runtime_bootstrap_report",
        lambda report: "Hosted Runtime Bootstrap\nready: True\ndb_initialized: True",
    )

    result = runner.invoke(app, ["hosted", "bootstrap", "--env-file", str(env_file)])

    assert result.exit_code == 0
    assert "Hosted Runtime Bootstrap" in result.output
    assert "ready: True" in result.output


def test_cli_hosted_smoke_local_renders_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_HOSTED_MASTER_KEY=test-master-key",
                f"POST_RELAY_HOSTED_DB={(tmp_path / 'hosted.sqlite').as_posix()}",
            ]
        )
    )

    class FakeReport:
        passed = True
        account_email = "smoke@example.com"
        draft_id = "draft-1"
        publish_attempt_id = "attempt-1"
        worker_status = "published"
        final_draft_status = "posted"
        publish_attempt_status = "published"

    monkeypatch.setattr("post_relay.cli.run_hosted_local_smoke", lambda settings: FakeReport())
    monkeypatch.setattr(
        "post_relay.cli.render_hosted_local_smoke_report",
        lambda report: "Hosted Local Smoke\npassed: True\nworker_status: published",
    )

    result = runner.invoke(app, ["hosted", "smoke-local", "--env-file", str(env_file)])

    assert result.exit_code == 0
    assert "Hosted Local Smoke" in result.output
    assert "passed: True" in result.output


def test_cli_db_init_creates_database(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"

    result = runner.invoke(app, ["db", "init", "--db", str(db_path)])

    assert result.exit_code == 0
    assert db_path.exists()
    assert "Initialized database" in result.output


def test_cli_index_scan_and_library_stats(tmp_path: Path):
    root = tmp_path / "processed"
    (root / "2023").mkdir(parents=True)
    (root / "2023" / "kyoto.jpg").write_bytes(b"fake image")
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

    scan_result = runner.invoke(
        app, ["index", "scan", "--config", str(config_path), "--db", str(db_path)]
    )
    stats_result = runner.invoke(app, ["library", "stats", "--db", str(db_path)])

    assert scan_result.exit_code == 0
    assert "Indexed 1 photos from 1 source" in scan_result.output
    assert stats_result.exit_code == 0
    assert "Total photos: 1" in stats_result.output
    assert "processed: 1" in stats_result.output
    assert "2023: 1" in stats_result.output


def test_cli_candidate_build_and_list(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    (folder / "garden.jpg").write_bytes(b"fake image")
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
    build_result = runner.invoke(app, ["candidates", "build", "--db", str(db_path)])
    list_result = runner.invoke(app, ["candidates", "list", "--db", str(db_path)])

    assert build_result.exit_code == 0
    assert "Created 1 candidate group" in build_result.output
    assert list_result.exit_code == 0
    assert "2023 / kyoto" in list_result.output
    assert "carousel" in list_result.output
    assert "2 photos" in list_result.output


def test_cli_draft_create_and_list(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    (folder / "garden.jpg").write_bytes(b"fake image")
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
    create_result = runner.invoke(
        app, ["drafts", "create", "--candidate-id", "1", "--db", str(db_path)]
    )
    list_result = runner.invoke(app, ["drafts", "list", "--db", str(db_path)])

    assert create_result.exit_code == 0
    assert "Created post #1 from candidate #1" in create_result.output
    assert list_result.exit_code == 0
    assert "#1 candidate #1" in list_result.output
    assert "carousel" in list_result.output
    assert "drafting" in list_result.output


def test_cli_draft_preview_outputs_review_package(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    (folder / "garden.jpg").write_bytes(b"fake image")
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
    preview_result = runner.invoke(app, ["drafts", "preview", "--post-id", "1", "--db", str(db_path)])

    assert preview_result.exit_code == 0
    assert "Post Review Package" in preview_result.output
    assert "Post ID: 1" in preview_result.output
    assert "Status: drafting" in preview_result.output
    assert "Candidate: 2023 / kyoto" in preview_result.output
    assert "Post type: carousel" in preview_result.output
    assert (folder / "garden.jpg").as_posix() in preview_result.output
    assert (folder / "temple.jpg").as_posix() in preview_result.output
    assert "Caption: <empty>" in preview_result.output
    assert "Unresolved context notes:" in preview_result.output
    assert "Allowed next actions:" in preview_result.output


def test_cli_post_id_option_is_primary_and_draft_id_still_works(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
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

    help_result = runner.invoke(app, ["drafts", "preview", "--help"])
    post_id_result = runner.invoke(app, ["drafts", "preview", "--post-id", "1", "--db", str(db_path)])
    legacy_result = runner.invoke(app, ["drafts", "preview", "--draft-id", "1", "--db", str(db_path)])

    assert help_result.exit_code == 0
    assert "--post-id" in help_result.output
    assert "--draft-id" in help_result.output
    assert post_id_result.exit_code == 0
    assert "Post ID: 1" in post_id_result.output
    assert legacy_result.exit_code == 0
    assert "Post ID: 1" in legacy_result.output


def test_cli_draft_artifacts_render_creates_local_review_artifacts(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2025" / "tokyo"
    folder.mkdir(parents=True)
    Image.new("RGB", (400, 300), color="red").save(folder / "shibuya.jpg", format="JPEG")
    Image.new("RGB", (300, 500), color="blue").save(folder / "rooftop.jpg", format="JPEG")
    artifact_root = tmp_path / "review_artifacts"
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        f"""
photo_sources:
  - name: processed
    root: {root.as_posix()}
    source_type: processed_folder
review_artifacts:
  root: {artifact_root.as_posix()}
  thumbnail_max_px: 120
  contact_sheet_columns: 2
  mode: local
""".strip()
    )
    db_path = tmp_path / "post_relay.sqlite"

    runner.invoke(app, ["index", "scan", "--config", str(config_path), "--db", str(db_path)])
    runner.invoke(app, ["candidates", "build", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "create", "--candidate-id", "1", "--db", str(db_path)])
    result = runner.invoke(
        app,
        [
            "drafts",
            "artifacts",
            "render",
            "--post-id",
            "1",
            "--config",
            str(config_path),
            "--db",
            str(db_path),
        ],
    )

    assert result.exit_code == 0
    assert "Review Artifacts" in result.output
    assert "Post ID: 1" in result.output
    assert "Thumbnails:" in result.output
    assert "Stage 1 · Select:" in result.output
    assert "Stage 2 · Crop:" not in result.output
    assert (artifact_root / "draft-1" / "contact-sheet-select.png").is_file()
    assert not (artifact_root / "draft-1" / "contact-sheet-crop.png").exists()
    assert len(list((artifact_root / "draft-1" / "thumbnails").glob("*.jpg"))) == 2


def test_cli_drafts_reel_thumbnail_creates_expected_artifact(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2025" / "tokyo-reel"
    folder.mkdir(parents=True)
    _make_test_video(folder / "clip.mp4", duration_seconds=4, size="720x1280")
    artifact_root = tmp_path / "review_artifacts"
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        f"""
photo_sources:
  - name: processed
    root: {root.as_posix()}
    source_type: processed_folder
review_artifacts:
  root: {artifact_root.as_posix()}
video:
  ffmpeg_path: ffmpeg
  thumbnail_default_offset_seconds: 1.0
""".strip()
    )
    db_path = tmp_path / "post_relay.sqlite"

    runner.invoke(app, ["index", "scan", "--config", str(config_path), "--db", str(db_path)])
    runner.invoke(app, ["candidates", "build", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "create", "--candidate-id", "1", "--db", str(db_path)])
    result = runner.invoke(
        app,
        [
            "drafts",
            "reel-thumbnail",
            "--post-id",
            "1",
            "--config",
            str(config_path),
            "--db",
            str(db_path),
        ],
    )

    assert result.exit_code == 0
    assert "Reel Thumbnail" in result.output
    assert (artifact_root / "draft-1" / "reel_thumbs" / "01-clip.jpg").is_file()


def test_cli_draft_r2_stage_plan_prints_sanitized_no_network_plan(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2025" / "tokyo"
    folder.mkdir(parents=True)
    Image.new("RGB", (400, 300), color="red").save(folder / "shibuya crossing.jpg", format="JPEG")
    Image.new("RGB", (300, 500), color="blue").save(folder / "rooftop.jpg", format="JPEG")
    artifact_root = tmp_path / "review_artifacts"
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        f"""
photo_sources:
  - name: processed
    root: {root.as_posix()}
    source_type: processed_folder
review_artifacts:
  root: {artifact_root.as_posix()}
  thumbnail_max_px: 120
  contact_sheet_columns: 2
  mode: local
r2_staging:
  enabled: false
  bucket: post-relay-publish
  public_base_url: https://peddocks.net
  prefix: post-relay/staging
""".strip()
    )
    db_path = tmp_path / "post_relay.sqlite"

    runner.invoke(app, ["index", "scan", "--config", str(config_path), "--db", str(db_path)])
    runner.invoke(app, ["candidates", "build", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "create", "--candidate-id", "1", "--db", str(db_path)])
    runner.invoke(
        app,
        [
            "drafts",
            "artifacts",
            "render",
            "--post-id",
            "1",
            "--config",
            str(config_path),
            "--db",
            str(db_path),
        ],
    )

    result = runner.invoke(
        app,
        [
            "drafts",
            "r2-stage-plan",
            "--post-id",
            "1",
            "--config",
            str(config_path),
            "--db",
            str(db_path),
        ],
    )

    assert result.exit_code == 0
    assert "R2 Staging Plan (dry run)" in result.output
    assert "Post ID: 1" in result.output
    assert "Ready to upload: yes" in result.output
    assert "https://peddocks.net/post-relay/staging/drafts/1/media/" in result.output
    assert "contact-sheet-select.png" in result.output
    assert "contact-sheet-crop.png" not in result.output
    assert "No network calls were made." in result.output
    assert tmp_path.as_posix() not in result.output.split("Object keys:")[-1]


def _make_test_video(path: Path, *, duration_seconds: int, size: str) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=black:s={size}:d={duration_seconds}",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-shortest",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            path.as_posix(),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def test_cli_draft_r2_stage_upload_and_cleanup_are_dry_run_by_default(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2025" / "tokyo"
    folder.mkdir(parents=True)
    Image.new("RGB", (400, 300), color="red").save(folder / "shibuya.jpg", format="JPEG")
    artifact_root = tmp_path / "review_artifacts"
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        f"""
photo_sources:
  - name: processed
    root: {root.as_posix()}
    source_type: processed_folder
review_artifacts:
  root: {artifact_root.as_posix()}
  thumbnail_max_px: 120
  contact_sheet_columns: 2
  mode: local
r2_staging:
  enabled: true
  bucket: post-relay-publish
  endpoint_url: https://example-account.r2.cloudflarestorage.com
  public_base_url: https://peddocks.net
  prefix: post-relay/staging
""".strip()
    )
    db_path = tmp_path / "post_relay.sqlite"

    runner.invoke(app, ["index", "scan", "--config", str(config_path), "--db", str(db_path)])
    runner.invoke(app, ["candidates", "build", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "create", "--candidate-id", "1", "--db", str(db_path)])
    runner.invoke(
        app,
        ["drafts", "artifacts", "render", "--post-id", "1", "--config", str(config_path), "--db", str(db_path)],
    )

    upload_result = runner.invoke(
        app,
        ["drafts", "r2-stage-upload", "--post-id", "1", "--config", str(config_path), "--db", str(db_path)],
    )
    upload_with_artifacts_result = runner.invoke(
        app,
        [
            "drafts",
            "r2-stage-upload",
            "--post-id",
            "1",
            "--include-review-artifacts",
            "--config",
            str(config_path),
            "--db",
            str(db_path),
        ],
    )
    cleanup_result = runner.invoke(
        app,
        ["drafts", "r2-cleanup", "--post-id", "1", "--config", str(config_path), "--db", str(db_path)],
    )

    assert upload_result.exit_code == 0
    assert "R2 Staging Upload (dry run)" in upload_result.output
    assert "Planned objects: 1" in upload_result.output
    assert "review-artifacts" not in upload_result.output
    assert "No network calls were made." in upload_result.output
    assert upload_with_artifacts_result.exit_code == 0
    assert "Planned objects: 3" in upload_with_artifacts_result.output
    assert "review-artifacts" in upload_with_artifacts_result.output
    assert cleanup_result.exit_code == 0
    assert "R2 Staging Cleanup (dry run)" in cleanup_result.output
    assert "No objects were deleted." in cleanup_result.output


def test_cli_draft_media_plan_and_edit_updates_lead_keep_and_post_type(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2025" / "tokyo"
    folder.mkdir(parents=True)
    for filename in ["01-wide.jpg", "02-detail.jpg", "03-hero.jpg"]:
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
    plan_result = runner.invoke(app, ["drafts", "media-plan", "--post-id", "1", "--db", str(db_path)])
    edit_result = runner.invoke(
        app,
        [
            "drafts",
            "media-edit",
            "--post-id",
            "1",
            "--lead",
            "3",
            "--keep",
            "1,3",
            "--post-type",
            "carousel",
            "--db",
            str(db_path),
        ],
    )
    preview_result = runner.invoke(app, ["drafts", "preview", "--post-id", "1", "--db", str(db_path)])

    assert plan_result.exit_code == 0
    assert "Post Media Plan" in plan_result.output
    assert "1. [primary] included" in plan_result.output
    assert "3. [support] included" in plan_result.output
    assert edit_result.exit_code == 0
    assert "Updated media selection for post #1" in edit_result.output
    assert "Lead: 03-hero.jpg" in edit_result.output
    assert "Excluded:" in edit_result.output
    assert "02-detail.jpg" in edit_result.output
    assert preview_result.exit_code == 0
    assert preview_result.output.index("03-hero.jpg") < preview_result.output.index("01-wide.jpg")
    assert "02-detail.jpg" not in preview_result.output


def test_drafts_media_plan_uses_existing_artifact_paths_for_inline_preview(tmp_path, monkeypatch):
    from PIL import Image

    photo_root = tmp_path / "photos"
    day_folder = photo_root / "2024" / "kyoto"
    day_folder.mkdir(parents=True)
    Image.new("RGB", (400, 300), color="red").save(day_folder / "01-kinkakuji.jpg", format="JPEG")
    Image.new("RGB", (300, 400), color="blue").save(day_folder / "02-gion.jpg", format="JPEG")

    config_path = tmp_path / "photo_sources.yaml"
    artifact_root = tmp_path / "review_artifacts"
    config_path.write_text(
        f"""
photo_sources:
  - name: local
    root: {photo_root.as_posix()}
    source_type: processed_folder
review_artifacts:
  root: {artifact_root.as_posix()}
  thumbnail_max_px: 120
  contact_sheet_columns: 2
  mode: local
""".strip()
    )
    db_path = tmp_path / "post_relay.sqlite"

    runner.invoke(app, ["index", "scan", "--config", str(config_path), "--db", str(db_path)])
    runner.invoke(app, ["candidates", "build", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "create", "--candidate-id", "1", "--db", str(db_path)])
    runner.invoke(
        app,
        [
            "drafts",
            "artifacts",
            "render",
            "--post-id",
            "1",
            "--config",
            str(config_path),
            "--db",
            str(db_path),
        ],
    )

    observed: dict[str, object] = {}

    def _fake_render(paths, *, no_inline=False):
        observed["paths"] = list(paths)
        observed["no_inline"] = no_inline
        return []

    monkeypatch.setattr("post_relay.cli.render_inline_file_paths", _fake_render)

    plan_result = runner.invoke(
        app,
        [
            "drafts",
            "media-plan",
            "--post-id",
            "1",
            "--db",
            str(db_path),
            "--config",
            str(config_path),
        ],
    )

    assert plan_result.exit_code == 0
    assert observed["paths"] == [(artifact_root / "draft-1" / "contact-sheet-select.png").as_posix()]
    assert observed["no_inline"] is False


def test_cli_draft_approval_and_edit_invalidation_flow(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    (folder / "garden.jpg").write_bytes(b"fake image")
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
    submit_result = runner.invoke(app, ["drafts", "submit", "--post-id", "1", "--db", str(db_path)])
    approve_result = runner.invoke(
        app,
        [
            "drafts",
            "approve",
            "--post-id",
            "1",
            "--approved-by",
            "andrew",
            "--notes",
            "Carousel direction approved.",
            "--db",
            str(db_path),
        ],
    )
    edit_result = runner.invoke(
        app,
        [
            "drafts",
            "edit",
            "--post-id",
            "1",
            "--caption",
            "A quiet morning wandering through Kyoto temple gardens.",
            "--db",
            str(db_path),
        ],
    )
    list_result = runner.invoke(app, ["drafts", "list", "--db", str(db_path)])

    assert submit_result.exit_code == 0
    assert "Submitted post #1 for content review" in submit_result.output
    assert approve_result.exit_code == 0
    assert "Approved post #1 for queue" in approve_result.output
    assert edit_result.exit_code == 0
    assert "Updated post #1" in edit_result.output
    assert "invalidated active approvals" in edit_result.output
    assert list_result.exit_code == 0
    assert "needs_edits" in list_result.output


def test_cli_schedule_and_publish_approval_flow(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    (folder / "garden.jpg").write_bytes(b"fake image")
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
    runner.invoke(app, ["drafts", "submit", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(
        app,
        ["drafts", "approve", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)],
    )
    schedule_result = runner.invoke(
        app,
        [
            "drafts",
            "schedule",
            "--post-id",
            "1",
            "--scheduled-for",
            "2026-05-05T09:30:00-07:00",
            "--db",
            str(db_path),
        ],
    )
    request_result = runner.invoke(
        app, ["drafts", "request-publish-approval", "--post-id", "1", "--db", str(db_path)]
    )
    approve_publish_result = runner.invoke(
        app,
        [
            "drafts",
            "approve-publish",
            "--post-id",
            "1",
            "--approved-by",
            "andrew",
            "--notes",
            "Ready for the scheduled queue.",
            "--db",
            str(db_path),
        ],
    )
    list_result = runner.invoke(app, ["drafts", "list", "--db", str(db_path)])

    assert schedule_result.exit_code == 0
    assert "Scheduled post #1 for 2026-05-05T09:30:00-07:00" in schedule_result.output
    assert request_result.exit_code == 0
    assert "no separate publish-approval request gate is required" in request_result.output
    assert approve_publish_result.exit_code == 0
    assert "Approved post #1 for publishing" in approve_publish_result.output
    assert list_result.exit_code == 0
    assert "ready_to_publish" in list_result.output



def test_cli_controlled_image_publish_dry_run_requires_ready_draft_and_redacts_url(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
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
    not_ready_result = runner.invoke(
        app,
        [
            "meta",
            "validate-image-publish",
            "--post-id",
            "1",
            "--image-url",
            "https://example.com/test-image.jpg?token=abc123",
            "--db",
            str(db_path),
            "--dry-run",
        ],
    )

    runner.invoke(
        app,
        [
            "drafts",
            "edit",
            "--post-id",
            "1",
            "--caption",
            "Temple morning.",
            "--db",
            str(db_path),
        ],
    )
    runner.invoke(app, ["drafts", "submit", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(
        app,
        ["drafts", "approve", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)],
    )
    runner.invoke(
        app,
        [
            "drafts",
            "schedule",
            "--post-id",
            "1",
            "--scheduled-for",
            "2026-05-05T09:30:00-07:00",
            "--db",
            str(db_path),
        ],
    )
    runner.invoke(app, ["drafts", "request-publish-approval", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(
        app,
        ["drafts", "approve-publish", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)],
    )
    dry_run_result = runner.invoke(
        app,
        [
            "meta",
            "validate-image-publish",
            "--post-id",
            "1",
            "--image-url",
            "https://example.com/test-image.jpg?token=abc123",
            "--db",
            str(db_path),
            "--dry-run",
        ],
    )

    assert not_ready_result.exit_code != 0
    assert "ready_to_publish" in not_ready_result.output
    assert dry_run_result.exit_code == 0
    assert "Single-image publish validation" in dry_run_result.output
    assert "Status: planned" in dry_run_result.output
    assert "https://example.com/test-image.jpg?token=<redacted>" in dry_run_result.output
    assert "abc123" not in dry_run_result.output
    assert "No Meta publishing endpoints were called." in dry_run_result.output



def test_cli_controlled_image_publish_execute_refuses_before_scheduled_time(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        f"""
photo_sources:
  - name: processed
    root: {root.as_posix()}
    source_type: processed_folder
""".strip()
    )
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_USER_ACCESS_TOKEN=fake-token",
                "POST_RELAY_INSTAGRAM_ACCOUNT_ID=17841400498120050",
            ]
        )
    )
    db_path = tmp_path / "post_relay.sqlite"

    runner.invoke(app, ["index", "scan", "--config", str(config_path), "--db", str(db_path)])
    runner.invoke(app, ["candidates", "build", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "create", "--candidate-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "edit", "--post-id", "1", "--caption", "Temple morning.", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "submit", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "approve", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "schedule", "--post-id", "1", "--scheduled-for", "2026-05-05T09:30:00-07:00", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "request-publish-approval", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "approve-publish", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)])

    result = runner.invoke(
        app,
        [
            "meta",
            "validate-image-publish",
            "--post-id",
            "1",
            "--image-url",
            "https://example.com/test-image.jpg",
            "--db",
            str(db_path),
            "--env-file",
            str(env_file),
            "--execute",
            "--now",
            "2026-05-05T08:30:00-07:00",
        ],
    )

    assert result.exit_code != 0
    assert "2026-05-05T09:30:00-07:00" in result.output
    assert "refusing to publish before the scheduled time" in result.output
    assert "Current time:" in result.output
    assert "2026-05-05T08:30:00-07:00" in result.output
    assert "--publish-now" in result.output
    assert "fake-token" not in result.output



def test_cli_draft_discord_preview_payload_dry_run_reports_images(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    (folder / "garden.jpg").write_bytes(b"fake image")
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
    payload_result = runner.invoke(
        app, ["drafts", "discord-preview", "--post-id", "1", "--db", str(db_path)]
    )

    assert payload_result.exit_code == 0
    assert "Discord Preview Payload (dry run)" in payload_result.output
    assert "Ready to send: yes" in payload_result.output
    assert "Image attachments:" in payload_result.output
    assert (folder / "garden.jpg").as_posix() in payload_result.output
    assert (folder / "temple.jpg").as_posix() in payload_result.output
    assert "Missing image files:" in payload_result.output
    assert "  - <none>" in payload_result.output
    assert "Post Review Package" in payload_result.output



def test_cli_meta_validate_readonly_dry_run_redacts_token(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "POST_RELAY_USER_ACCESS_TOKEN=super-secret-token",
                "POST_RELAY_FACEBOOK_PAGE_ID=998312870038313",
                "POST_RELAY_INSTAGRAM_ACCOUNT_ID=17841400498120050",
            ]
        )
    )

    result = runner.invoke(
        app, ["meta", "validate-readonly", "--env-file", str(env_file), "--dry-run"]
    )

    assert result.exit_code == 0
    assert "Meta Graph read-only validation (dry run)" in result.output
    assert "graph.facebook.com" in result.output
    assert "998312870038313" in result.output
    assert "17841400498120050" in result.output
    assert "super-secret-token" not in result.output
    assert "<redacted>" in result.output
    assert "No publishing endpoints will be called." in result.output



def test_cli_draft_context_questions_generate_and_list(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    (folder / "garden.jpg").write_bytes(b"fake image")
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
    generate_result = runner.invoke(
        app, ["drafts", "questions", "generate", "--post-id", "1", "--db", str(db_path)]
    )
    list_result = runner.invoke(
        app, ["drafts", "questions", "list", "--post-id", "1", "--db", str(db_path)]
    )

    assert generate_result.exit_code == 0
    assert "Generated 3 unresolved context questions for post #1" in generate_result.output
    assert list_result.exit_code == 0
    assert "[place] Where exactly was this photo set taken?" in list_result.output
    assert "[mood] What mood should the caption convey?" in list_result.output
    assert "[story_angle] What story or takeaway should this post highlight?" in list_result.output
    assert "[trip_name]" not in list_result.output
    assert "[approximate_date]" not in list_result.output


def test_cli_controlled_carousel_publish_dry_run_records_sanitized_plan(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    (folder / "garden.jpg").write_bytes(b"fake image")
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
    runner.invoke(
        app,
        [
            "drafts",
            "edit",
            "--post-id",
            "1",
            "--caption",
            "Kyoto garden sequence.",
            "--db",
            str(db_path),
        ],
    )
    runner.invoke(app, ["drafts", "submit", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "approve", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)])
    runner.invoke(
        app,
        [
            "drafts",
            "schedule",
            "--post-id",
            "1",
            "--scheduled-for",
            "2026-05-05T09:30:00-07:00",
            "--db",
            str(db_path),
        ],
    )
    runner.invoke(app, ["drafts", "request-publish-approval", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "approve-publish", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)])

    dry_run_result = runner.invoke(
        app,
        [
            "meta",
            "validate-carousel-publish",
            "--post-id",
            "1",
            "--image-url",
            "https://example.com/temple.jpg?token=abc123",
            "--image-url",
            "https://example.com/garden.jpg?signature=def456",
            "--db",
            str(db_path),
            "--dry-run",
        ],
    )

    assert dry_run_result.exit_code == 0
    assert "Carousel publish validation" in dry_run_result.output
    assert "Status: planned" in dry_run_result.output
    assert "https://example.com/temple.jpg?token=<redacted>" in dry_run_result.output
    assert "https://example.com/garden.jpg?signature=<redacted>" in dry_run_result.output
    assert "abc123" not in dry_run_result.output
    assert "def456" not in dry_run_result.output
    assert "No Meta publishing endpoints were called." in dry_run_result.output


def test_cli_controlled_carousel_publish_dry_run_can_use_staged_r2_urls(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    (folder / "garden.jpg").write_bytes(b"fake image")
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        f"""
photo_sources:
  - name: processed
    root: {root.as_posix()}
    source_type: processed_folder
r2_staging:
  enabled: true
  bucket: post-relay-publish
  public_base_url: https://peddocks.net
  prefix: post-relay/staging
""".strip()
    )
    db_path = tmp_path / "post_relay.sqlite"

    runner.invoke(app, ["index", "scan", "--config", str(config_path), "--db", str(db_path)])
    runner.invoke(app, ["candidates", "build", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "create", "--candidate-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "edit", "--post-id", "1", "--caption", "Kyoto garden sequence.", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "submit", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "approve", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "schedule", "--post-id", "1", "--scheduled-for", "2026-05-05T09:30:00-07:00", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "request-publish-approval", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "approve-publish", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)])
    connection = connect_db(db_path)
    initialize_db(connection)
    selected_paths = list_candidate_group_photo_paths(connection, 1)
    for index, source_path in enumerate(selected_paths, start=1):
        create_r2_staged_object_record(
            connection,
            draft_id=1,
            kind="draft_media",
            source_path=source_path,
            bucket="post-relay-publish",
            object_key=f"post-relay/staging/drafts/1/media/{index:02d}-image.jpg",
            public_url=f"https://peddocks.net/post-relay/staging/drafts/1/media/{index:02d}-image.jpg?token=secret",
        )
    connection.commit()

    dry_run_result = runner.invoke(
        app,
        [
            "meta",
            "validate-carousel-publish",
            "--post-id",
            "1",
            "--from-staged-r2",
            "--config",
            str(config_path),
            "--db",
            str(db_path),
            "--dry-run",
        ],
    )

    assert dry_run_result.exit_code == 0
    assert "Carousel publish validation" in dry_run_result.output
    assert "https://peddocks.net/post-relay/staging/drafts/1/media/01-image.jpg?token=<redacted>" in dry_run_result.output
    assert "https://peddocks.net/post-relay/staging/drafts/1/media/02-image.jpg?token=<redacted>" in dry_run_result.output
    assert "secret" not in dry_run_result.output
    assert "No Meta publishing endpoints were called." in dry_run_result.output


def test_cli_scheduled_publish_preflight_uses_staged_r2_urls_without_meta_calls(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    (folder / "garden.jpg").write_bytes(b"fake image")
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        f"""
photo_sources:
  - name: processed
    root: {root.as_posix()}
    source_type: processed_folder
r2_staging:
  enabled: true
  bucket: post-relay-publish
  public_base_url: https://peddocks.net
  prefix: post-relay/staging
""".strip()
    )
    db_path = tmp_path / "post_relay.sqlite"

    runner.invoke(app, ["index", "scan", "--config", str(config_path), "--db", str(db_path)])
    runner.invoke(app, ["candidates", "build", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "create", "--candidate-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "edit", "--post-id", "1", "--caption", "Kyoto garden sequence.", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "submit", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "approve", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "schedule", "--post-id", "1", "--scheduled-for", "2026-05-05T09:30:00-07:00", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "request-publish-approval", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "approve-publish", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)])
    connection = connect_db(db_path)
    initialize_db(connection)
    selected_paths = list_candidate_group_photo_paths(connection, 1)
    for index, source_path in enumerate(selected_paths, start=1):
        create_r2_staged_object_record(
            connection,
            draft_id=1,
            kind="draft_media",
            source_path=source_path,
            bucket="post-relay-publish",
            object_key=f"post-relay/staging/drafts/1/media/{index:02d}-image.jpg",
            public_url=f"https://peddocks.net/post-relay/staging/drafts/1/media/{index:02d}-image.jpg?token=secret",
        )
    connection.commit()

    result = runner.invoke(
        app,
        [
            "meta",
            "publish-scheduled",
            "--post-id",
            "1",
            "--from-staged-r2",
            "--config",
            str(config_path),
            "--db",
            str(db_path),
            "--now",
            "2026-05-05T09:31:00-07:00",
        ],
    )

    assert result.exit_code == 0
    assert "Scheduled publish preflight" in result.output
    assert "Ready: yes" in result.output
    assert "https://peddocks.net/post-relay/staging/drafts/1/media/01-image.jpg?token=<redacted>" in result.output
    assert "secret" not in result.output
    assert "No Meta publishing endpoints were called." in result.output


def test_cli_final_publish_preview_shows_exact_meta_caption_and_review_only_fields(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    (folder / "garden.jpg").write_bytes(b"fake image")
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        f"""
photo_sources:
  - name: processed
    root: {root.as_posix()}
    source_type: processed_folder
r2_staging:
  enabled: true
  bucket: post-relay-publish
  public_base_url: https://peddocks.net
  prefix: post-relay/staging
""".strip()
    )
    db_path = tmp_path / "post_relay.sqlite"

    runner.invoke(app, ["index", "scan", "--config", str(config_path), "--db", str(db_path)])
    runner.invoke(app, ["candidates", "build", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "create", "--candidate-id", "1", "--db", str(db_path)])
    runner.invoke(
        app,
        [
            "drafts",
            "edit",
            "--post-id",
            "1",
            "--caption",
            "Kyoto garden sequence.",
            "--hashtags",
            "#travelphotography,#Kyoto",
            "--location",
            "Kyoto, Japan",
            "--alt-text",
            "Review-only accessibility note",
            "--db",
            str(db_path),
        ],
    )
    runner.invoke(app, ["drafts", "submit", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "approve", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "schedule", "--post-id", "1", "--scheduled-for", "2026-05-05T09:30:00-07:00", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "request-publish-approval", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "approve-publish", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)])
    connection = connect_db(db_path)
    initialize_db(connection)
    selected_paths = list_candidate_group_photo_paths(connection, 1)
    for index, source_path in enumerate(selected_paths, start=1):
        create_r2_staged_object_record(
            connection,
            draft_id=1,
            kind="draft_media",
            source_path=source_path,
            bucket="post-relay-publish",
            object_key=f"post-relay/staging/drafts/1/media/{index:02d}-image.jpg",
            public_url=f"https://peddocks.net/post-relay/staging/drafts/1/media/{index:02d}-image.jpg?token=secret",
        )
    connection.commit()

    result = runner.invoke(
        app,
        [
            "meta",
            "final-publish-preview",
            "--post-id",
            "1",
            "--from-staged-r2",
            "--config",
            str(config_path),
            "--db",
            str(db_path),
        ],
    )

    assert result.exit_code == 0
    assert "Final publish preview" in result.output
    assert "Exact Meta-bound caption:" in result.output
    assert "Kyoto garden sequence." in result.output
    assert "#travelphotography #Kyoto" in result.output
    assert "Location handling: unresolved Meta location tag choice" in result.output
    assert "No Meta location_id will be sent unless a publishable Meta location tag is selected." in result.output
    assert "Review-only fields:" in result.output
    assert "alt_text: Review-only accessibility note" in result.output
    assert "https://peddocks.net/post-relay/staging/drafts/1/media/01-image.jpg?token=<redacted>" in result.output
    assert "secret" not in result.output
    assert "No Meta publishing endpoints were called." in result.output


def test_cli_unattended_publish_plan_outputs_scriptless_cron_prompt(tmp_path: Path):
    root = tmp_path / "processed"
    folder = root / "2023" / "kyoto"
    folder.mkdir(parents=True)
    (folder / "temple.jpg").write_bytes(b"fake image")
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        f"""
photo_sources:
  - name: processed
    root: {root.as_posix()}
    source_type: processed_folder
r2_staging:
  enabled: true
  bucket: post-relay-publish
  public_base_url: https://peddocks.net
  prefix: post-relay/staging
""".strip()
    )
    db_path = tmp_path / "post_relay.sqlite"

    runner.invoke(app, ["index", "scan", "--config", str(config_path), "--db", str(db_path)])
    runner.invoke(app, ["candidates", "build", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "create", "--candidate-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "edit", "--post-id", "1", "--caption", "Ready caption.", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "submit", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "approve", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "schedule", "--post-id", "1", "--scheduled-for", "2026-05-05T09:30:00-07:00", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "request-publish-approval", "--post-id", "1", "--db", str(db_path)])
    runner.invoke(app, ["drafts", "approve-publish", "--post-id", "1", "--approved-by", "andrew", "--db", str(db_path)])
    connection = connect_db(db_path)
    initialize_db(connection)
    source_path = list_candidate_group_photo_paths(connection, 1)[0]
    create_r2_staged_object_record(
        connection,
        draft_id=1,
        kind="draft_media",
        source_path=source_path,
        bucket="post-relay-publish",
        object_key="post-relay/staging/drafts/1/media/01-image.jpg",
        public_url="https://peddocks.net/post-relay/staging/drafts/1/media/01-image.jpg?token=secret",
    )
    connection.commit()

    result = runner.invoke(
        app,
        [
            "meta",
            "unattended-publish-plan",
            "--post-id",
            "1",
            "--from-staged-r2",
            "--config",
            str(config_path),
            "--db",
            str(db_path),
            "--env-file",
            ".env",
        ],
    )

    assert result.exit_code == 0
    assert "Unattended scheduled publish plan" in result.output
    assert "No per-post script is required." in result.output
    assert "meta publish-scheduled" in result.output
    assert "--execute" in result.output
    assert "Hermes cron prompt" in result.output
    assert "post_relay_publish_draft" not in result.output
    assert "secret" not in result.output

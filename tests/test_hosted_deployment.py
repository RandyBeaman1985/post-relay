from __future__ import annotations

from pathlib import Path

import pytest

from post_relay.hosted_deployment import (
    build_hosted_deployment_report,
    render_hosted_deployment_report,
)


def test_hosted_deployment_report_accepts_repo_compose_file():
    report = build_hosted_deployment_report(Path("docker-compose.hosted.yml"))

    assert report.ready is True
    assert report.compose_path == Path("docker-compose.hosted.yml")
    assert report.dockerfile_path == Path("Dockerfile.hosted")
    assert set(report.services) >= {"api", "worker", "postgres", "redis", "minio"}
    assert report.api_command is not None
    assert "post-relay hosted serve" in report.api_command
    assert report.worker_command is not None
    assert "post-relay hosted worker-loop" in report.worker_command
    assert report.required_env["POST_RELAY_HOSTED_DB"] == "present"
    assert report.required_env["POST_RELAY_HOSTED_REDIS_URL"] == "present"
    assert report.required_env["POST_RELAY_HOSTED_MEDIA_ENDPOINT_URL"] == "present"


def test_hosted_deployment_report_rejects_missing_core_services(tmp_path: Path):
    compose_path = tmp_path / "docker-compose.hosted.yml"
    compose_path.write_text(
        """
services:
  api:
    image: example
    command: post-relay hosted serve --env-file /app/.env
""".strip()
    )

    report = build_hosted_deployment_report(compose_path)

    assert report.ready is False
    assert "worker" in report.missing_services
    assert "postgres" in report.missing_services
    assert "redis" in report.missing_services
    assert "minio" in report.missing_services


def test_render_hosted_deployment_report_includes_summary():
    report = build_hosted_deployment_report(Path("docker-compose.hosted.yml"))
    rendered = render_hosted_deployment_report(report)

    assert "Hosted Deployment Report" in rendered
    assert "ready: True" in rendered
    assert "api_command:" in rendered
    assert "worker_command:" in rendered
    assert "services:" in rendered

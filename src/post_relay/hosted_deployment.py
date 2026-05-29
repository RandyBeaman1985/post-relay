from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml


@dataclass(frozen=True)
class HostedDeploymentReport:
    compose_path: Path
    dockerfile_path: Path
    ready: bool
    services: list[str]
    missing_services: list[str]
    api_command: str | None
    worker_command: str | None
    required_env: dict[str, str]
    issues: list[str]


def build_hosted_deployment_report(compose_path: Path) -> HostedDeploymentReport:
    dockerfile_path = Path("Dockerfile.hosted")
    issues: list[str] = []
    if not compose_path.exists():
        return HostedDeploymentReport(
            compose_path=compose_path,
            dockerfile_path=dockerfile_path,
            ready=False,
            services=[],
            missing_services=["api", "worker", "postgres", "redis", "minio"],
            api_command=None,
            worker_command=None,
            required_env={},
            issues=[f"Compose file not found: {compose_path.as_posix()}"],
        )
    try:
        payload = yaml.safe_load(compose_path.read_text()) or {}
    except yaml.YAMLError as error:
        return HostedDeploymentReport(
            compose_path=compose_path,
            dockerfile_path=dockerfile_path,
            ready=False,
            services=[],
            missing_services=["api", "worker", "postgres", "redis", "minio"],
            api_command=None,
            worker_command=None,
            required_env={},
            issues=[f"Compose file is invalid YAML: {error}"],
        )
    services_block = payload.get("services")
    if not isinstance(services_block, Mapping):
        return HostedDeploymentReport(
            compose_path=compose_path,
            dockerfile_path=dockerfile_path,
            ready=False,
            services=[],
            missing_services=["api", "worker", "postgres", "redis", "minio"],
            api_command=None,
            worker_command=None,
            required_env={},
            issues=["Compose file does not define a services mapping."],
        )
    services = sorted(str(key) for key in services_block.keys())
    required_services = ["api", "worker", "postgres", "redis", "minio"]
    missing_services = [name for name in required_services if name not in services_block]
    if not dockerfile_path.exists():
        issues.append(f"Dockerfile not found: {dockerfile_path.as_posix()}")
    api_service = _mapping_or_empty(services_block.get("api"))
    worker_service = _mapping_or_empty(services_block.get("worker"))
    api_command = _normalize_command(api_service.get("command"))
    worker_command = _normalize_command(worker_service.get("command"))
    if api_command is None or "post-relay hosted serve" not in api_command:
        issues.append("API service does not run `post-relay hosted serve`.")
    if worker_command is None or "post-relay hosted worker-loop" not in worker_command:
        issues.append("Worker service does not run `post-relay hosted worker-loop`.")
    required_env_keys = [
        "POST_RELAY_HOSTED_DB",
        "POST_RELAY_HOSTED_REDIS_URL",
        "POST_RELAY_HOSTED_MEDIA_ENDPOINT_URL",
        "POST_RELAY_HOSTED_MEDIA_BUCKET",
        "POST_RELAY_HOSTED_MEDIA_ACCESS_KEY_ID",
        "POST_RELAY_HOSTED_MEDIA_SECRET_ACCESS_KEY",
    ]
    api_environment = _normalize_environment(api_service.get("environment"))
    worker_environment = _normalize_environment(worker_service.get("environment"))
    required_env = {
        key: ("present" if key in api_environment or key in worker_environment else "missing")
        for key in required_env_keys
    }
    for key, status in required_env.items():
        if status != "present":
            issues.append(f"Required hosted deployment env is not declared in compose services: {key}")
    if "depends_on" not in api_service:
        issues.append("API service is missing depends_on.")
    if "depends_on" not in worker_service:
        issues.append("Worker service is missing depends_on.")
    ready = not missing_services and not issues
    return HostedDeploymentReport(
        compose_path=compose_path,
        dockerfile_path=dockerfile_path,
        ready=ready,
        services=services,
        missing_services=missing_services,
        api_command=api_command,
        worker_command=worker_command,
        required_env=required_env,
        issues=issues,
    )


def render_hosted_deployment_report(report: HostedDeploymentReport) -> str:
    lines = [
        "Hosted Deployment Report",
        f"ready: {report.ready}",
        f"compose_path: {report.compose_path.as_posix()}",
        f"dockerfile_path: {report.dockerfile_path.as_posix()}",
        f"services: {', '.join(report.services) if report.services else '<none>'}",
        f"missing_services: {', '.join(report.missing_services) if report.missing_services else '<none>'}",
        f"api_command: {report.api_command or '<none>'}",
        f"worker_command: {report.worker_command or '<none>'}",
    ]
    for key in sorted(report.required_env):
        lines.append(f"{key}: {report.required_env[key]}")
    if report.issues:
        lines.append("issues:")
        lines.extend(f"- {item}" for item in report.issues)
    return "\n".join(lines)


def _mapping_or_empty(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    return {}


def _normalize_command(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " ".join(str(item) for item in value)
    return str(value)


def _normalize_environment(value: Any) -> dict[str, str]:
    if isinstance(value, Mapping):
        return {str(key): str(item) for key, item in value.items()}
    if isinstance(value, list):
        environment: dict[str, str] = {}
        for item in value:
            if not isinstance(item, str) or "=" not in item:
                continue
            key, raw_value = item.split("=", 1)
            environment[key] = raw_value
        return environment
    return {}

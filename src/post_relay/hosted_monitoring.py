from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shlex
from typing import Any, Optional

CLOUDWATCH_GET_METRIC_STATISTICS_MAX_DATAPOINTS = 1440
AWS_DISCOVERY_CONNECT_TIMEOUT_SECONDS = 3
AWS_DISCOVERY_READ_TIMEOUT_SECONDS = 5
AWS_DISCOVERY_MAX_ATTEMPTS = 2
DEFAULT_DISCOVERY_KEYWORDS = (
    "post-relay",
    "postrelay",
    "post_relay",
    "relay",
    "post-relay-hosted",
    "post_relay_hosted",
    "hosted-publish",
)
KMS_USAGE_EVENT_NAMES = {
    "Decrypt",
    "Encrypt",
    "GenerateDataKey",
    "GenerateDataKeyWithoutPlaintext",
    "ReEncrypt",
    "CreateGrant",
}


class HostedMonitoringError(ValueError):
    """Raised when hosted monitoring export inputs or runtime dependencies are invalid."""


@dataclass(frozen=True)
class CloudWatchHealthExportReport:
    namespace: str
    metric_name: str
    statistic: str
    period_seconds: int
    region_name: str | None
    dimensions: tuple[dict[str, str], ...]
    window_days: int
    fail_when_above: float
    datapoint_count: int
    ok_count: int
    fail_count: int
    first_checked_at: str | None
    last_checked_at: str | None
    observations: tuple[dict[str, object], ...]
    requested_period_seconds: int | None = None

    def to_payload(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "metric_name": self.metric_name,
            "statistic": self.statistic,
            "period_seconds": self.period_seconds,
            "requested_period_seconds": self.requested_period_seconds,
            "region_name": self.region_name,
            "dimensions": list(self.dimensions),
            "window_days": self.window_days,
            "fail_when_above": self.fail_when_above,
            "datapoint_count": self.datapoint_count,
            "ok_count": self.ok_count,
            "fail_count": self.fail_count,
            "first_checked_at": self.first_checked_at,
            "last_checked_at": self.last_checked_at,
            "observations": list(self.observations),
        }


@dataclass(frozen=True)
class CloudWatchHealthDiscoveryCandidate:
    region_name: str
    namespace: str
    metric_name: str
    statistic: str
    period_seconds: int
    fail_when_above: float
    dimensions: tuple[dict[str, str], ...]
    instance_id: str
    instance_state: str
    instance_name: str | None
    key_name: str | None
    launch_time: str | None
    private_ip_address: str | None
    public_ip_address: str | None
    private_dns_name: str | None
    public_dns_name: str | None
    vpc_id: str | None
    subnet_id: str | None
    security_group_names: tuple[str, ...]
    ownership_conflict_detected: bool
    ownership_conflict_reason: str | None
    matched_keyword: str | None
    datapoint_count: int
    ok_count: int
    fail_count: int
    first_checked_at: str | None
    last_checked_at: str | None
    suggested_command: str


@dataclass(frozen=True)
class CloudWatchHealthDiscoveryReport:
    region_names: tuple[str, ...]
    namespace: str
    metric_name: str
    statistic: str
    period_seconds: int
    window_days: int
    fail_when_above: float
    keyword: str | None
    candidate_count: int
    candidates: tuple[CloudWatchHealthDiscoveryCandidate, ...]
    named_resource_matches: dict[str, tuple[str, ...]]
    named_resource_provenance: dict[str, tuple[str, ...]] | None = None

    def to_payload(self) -> dict[str, Any]:
        return {
            "region_names": list(self.region_names),
            "namespace": self.namespace,
            "metric_name": self.metric_name,
            "statistic": self.statistic,
            "period_seconds": self.period_seconds,
            "window_days": self.window_days,
            "fail_when_above": self.fail_when_above,
            "keyword": self.keyword,
            "candidate_count": self.candidate_count,
            "named_resource_matches": {
                key: list(values) for key, values in self.named_resource_matches.items()
            },
            "named_resource_provenance": {
                key: list(values) for key, values in (self.named_resource_provenance or {}).items()
            },
            "candidates": [
                {
                    "region_name": candidate.region_name,
                    "namespace": candidate.namespace,
                    "metric_name": candidate.metric_name,
                    "statistic": candidate.statistic,
                    "period_seconds": candidate.period_seconds,
                    "fail_when_above": candidate.fail_when_above,
                    "dimensions": list(candidate.dimensions),
                    "instance_id": candidate.instance_id,
                    "instance_state": candidate.instance_state,
                    "instance_name": candidate.instance_name,
                    "key_name": candidate.key_name,
                    "launch_time": candidate.launch_time,
                    "private_ip_address": candidate.private_ip_address,
                    "public_ip_address": candidate.public_ip_address,
                    "private_dns_name": candidate.private_dns_name,
                    "public_dns_name": candidate.public_dns_name,
                    "vpc_id": candidate.vpc_id,
                    "subnet_id": candidate.subnet_id,
                    "security_group_names": list(candidate.security_group_names),
                    "ownership_conflict_detected": candidate.ownership_conflict_detected,
                    "ownership_conflict_reason": candidate.ownership_conflict_reason,
                    "matched_keyword": candidate.matched_keyword,
                    "datapoint_count": candidate.datapoint_count,
                    "ok_count": candidate.ok_count,
                    "fail_count": candidate.fail_count,
                    "first_checked_at": candidate.first_checked_at,
                    "last_checked_at": candidate.last_checked_at,
                    "suggested_command": candidate.suggested_command,
                }
                for candidate in self.candidates
            ],
        }


def build_cloudwatch_monitor_source_template(
    *,
    discovery_payload: dict[str, Any] | None = None,
) -> dict[str, object]:
    candidates: list[dict[str, object]] = []
    if discovery_payload is not None:
        for candidate in discovery_payload.get("candidates") or []:
            if not isinstance(candidate, dict):
                continue
            candidates.append(
                {
                    "region_name": candidate.get("region_name"),
                    "instance_id": candidate.get("instance_id"),
                    "instance_name": candidate.get("instance_name"),
                    "key_name": candidate.get("key_name"),
                    "instance_state": candidate.get("instance_state"),
                    "launch_time": candidate.get("launch_time"),
                    "private_ip_address": candidate.get("private_ip_address"),
                    "public_ip_address": candidate.get("public_ip_address"),
                    "private_dns_name": candidate.get("private_dns_name"),
                    "public_dns_name": candidate.get("public_dns_name"),
                    "vpc_id": candidate.get("vpc_id"),
                    "subnet_id": candidate.get("subnet_id"),
                    "security_group_names": candidate.get("security_group_names") or [],
                    "ownership_conflict_detected": candidate.get("ownership_conflict_detected"),
                    "ownership_conflict_reason": candidate.get("ownership_conflict_reason"),
                    "datapoint_count": candidate.get("datapoint_count"),
                    "fail_count": candidate.get("fail_count"),
                    "suggested_command": candidate.get("suggested_command"),
                }
            )
    return {
        "template_generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "service_name": "",
        "confirmed_by": "",
        "checked_at": "",
        "selection_reason": "",
        "source_type": "cloudwatch_ec2",
        "region_name": "",
        "namespace": "AWS/EC2",
        "metric_name": "StatusCheckFailed",
        "statistic": "Maximum",
        "period_seconds": 1800,
        "fail_when_above": 0,
        "dimensions": [{"Name": "InstanceId", "Value": ""}],
        "selected_candidate_instance_id": "",
        "evidence_reference": "",
        "template_instructions": [
            "Fill this file only after confirming which discovered AWS resource actually backs the Post Relay hosted service.",
            "Set evidence_reference to a concrete local supporting file path (for example an ops note, screenshot, or deployment record).",
            "Remove this template_instructions list once the source ownership attestation is complete.",
        ],
        "candidate_summaries": candidates,
    }


def parse_cloudwatch_dimensions(values: list[str]) -> list[dict[str, str]]:
    dimensions: list[dict[str, str]] = []
    for raw_value in values:
        text = str(raw_value).strip()
        if not text:
            raise HostedMonitoringError("CloudWatch dimension values must be non-empty.")
        if text.lower().startswith("name=") and ",value=" in text.lower():
            parts = {}
            for item in text.split(","):
                if "=" not in item:
                    raise HostedMonitoringError(
                        f"Invalid CloudWatch dimension {raw_value!r}; expected 'Name=KEY,Value=VALUE'."
                    )
                key, value = item.split("=", 1)
                parts[key.strip().lower()] = value.strip()
            name = parts.get("name") or ""
            value = parts.get("value") or ""
        else:
            if "=" not in text:
                raise HostedMonitoringError(
                    f"Invalid CloudWatch dimension {raw_value!r}; expected 'KEY=VALUE' or 'Name=KEY,Value=VALUE'."
                )
            name, value = (piece.strip() for piece in text.split("=", 1))
        if not name or not value:
            raise HostedMonitoringError(
                f"Invalid CloudWatch dimension {raw_value!r}; both name and value are required."
            )
        dimensions.append({"Name": name, "Value": value})
    return dimensions


def build_cloudwatch_health_export(
    *,
    namespace: str,
    metric_name: str,
    dimensions: list[dict[str, str]],
    region_name: Optional[str],
    window_days: int,
    period_seconds: int,
    statistic: str,
    fail_when_above: float,
    latency_ms: int = 0,
    detail_prefix: Optional[str] = None,
    end_time: Optional[datetime] = None,
    cloudwatch_client: Any = None,
) -> CloudWatchHealthExportReport:
    normalized_namespace = namespace.strip()
    normalized_metric_name = metric_name.strip()
    normalized_statistic = statistic.strip()
    if not normalized_namespace:
        raise HostedMonitoringError("CloudWatch namespace is required.")
    if not normalized_metric_name:
        raise HostedMonitoringError("CloudWatch metric name is required.")
    if not dimensions:
        raise HostedMonitoringError("At least one CloudWatch metric dimension is required.")
    if period_seconds <= 0:
        raise HostedMonitoringError("CloudWatch period_seconds must be positive.")
    if latency_ms < 0:
        raise HostedMonitoringError("CloudWatch latency_ms must be zero or positive.")
    effective_period_seconds = _normalize_cloudwatch_period_seconds(
        window_days=window_days,
        requested_period_seconds=period_seconds,
    )
    if cloudwatch_client is None:
        cloudwatch_client = build_cloudwatch_client(region_name=region_name)
    end = end_time.astimezone(timezone.utc) if end_time is not None else datetime.now(timezone.utc)
    start = end - timedelta(days=window_days)
    response = cloudwatch_client.get_metric_statistics(
        Namespace=normalized_namespace,
        MetricName=normalized_metric_name,
        Dimensions=dimensions,
        StartTime=start,
        EndTime=end,
        Period=effective_period_seconds,
        Statistics=[normalized_statistic],
    )
    datapoints = sorted(response.get("Datapoints", []), key=lambda item: item["Timestamp"])
    observations: list[dict[str, object]] = []
    ok_count = 0
    fail_count = 0
    rendered_dimensions = ", ".join(f"{item['Name']}={item['Value']}" for item in dimensions)
    base_detail = detail_prefix.strip() if detail_prefix else f"CloudWatch {normalized_namespace}/{normalized_metric_name}"
    for datapoint in datapoints:
        if normalized_statistic not in datapoint:
            continue
        raw_value = float(datapoint[normalized_statistic])
        status = "fail" if raw_value > fail_when_above else "ok"
        checked_at = datapoint["Timestamp"].astimezone(timezone.utc).isoformat(timespec="seconds")
        detail = (
            f"{base_detail}; statistic={normalized_statistic}; value={raw_value:g}; "
            f"threshold={fail_when_above:g}; dimensions={rendered_dimensions}"
        )
        observations.append(
            {
                "status": status,
                "detail": detail,
                "latency_ms": latency_ms,
                "checked_at": checked_at,
            }
        )
        if status == "ok":
            ok_count += 1
        else:
            fail_count += 1
    return CloudWatchHealthExportReport(
        namespace=normalized_namespace,
        metric_name=normalized_metric_name,
        statistic=normalized_statistic,
        period_seconds=effective_period_seconds,
        requested_period_seconds=period_seconds,
        region_name=region_name,
        dimensions=tuple(dimensions),
        window_days=window_days,
        fail_when_above=fail_when_above,
        datapoint_count=len(observations),
        ok_count=ok_count,
        fail_count=fail_count,
        first_checked_at=str(observations[0]["checked_at"]) if observations else None,
        last_checked_at=str(observations[-1]["checked_at"]) if observations else None,
        observations=tuple(observations),
    )


def build_cloudwatch_client(*, region_name: str | None):
    try:
        import boto3
        from botocore.config import Config
    except ImportError as error:  # pragma: no cover - exercised in tests
        raise HostedMonitoringError("The boto3 package is required for CloudWatch health export.") from error
    session_kwargs: dict[str, Any] = {}
    if region_name:
        session_kwargs["region_name"] = region_name
    session = boto3.session.Session(**session_kwargs)
    return session.client(
        "cloudwatch",
        config=Config(
            connect_timeout=AWS_DISCOVERY_CONNECT_TIMEOUT_SECONDS,
            read_timeout=AWS_DISCOVERY_READ_TIMEOUT_SECONDS,
            retries={"max_attempts": AWS_DISCOVERY_MAX_ATTEMPTS, "mode": "standard"},
        ),
    )


def build_ec2_client(*, region_name: str | None):
    return build_boto3_client("ec2", region_name=region_name)


def discover_enabled_aws_regions(*, ec2_client: Any | None = None) -> tuple[str, ...]:
    client = ec2_client if ec2_client is not None else build_ec2_client(region_name="us-east-1")
    response = client.describe_regions(AllRegions=True)
    region_names: list[str] = []
    for region in response.get("Regions", []):
        name = str(region.get("RegionName") or "").strip()
        opt_in_status = str(region.get("OptInStatus") or "").strip()
        if not name:
            continue
        if opt_in_status in ("opt-in-not-required", "opted-in"):
            region_names.append(name)
    return tuple(sorted(dict.fromkeys(region_names)))


def build_boto3_client(service_name: str, *, region_name: str | None):
    try:
        import boto3
        from botocore.config import Config
    except ImportError as error:  # pragma: no cover - exercised in tests
        raise HostedMonitoringError(f"The boto3 package is required for {service_name} discovery.") from error
    session_kwargs: dict[str, Any] = {}
    if region_name:
        session_kwargs["region_name"] = region_name
    session = boto3.session.Session(**session_kwargs)
    return session.client(
        service_name,
        config=Config(
            connect_timeout=AWS_DISCOVERY_CONNECT_TIMEOUT_SECONDS,
            read_timeout=AWS_DISCOVERY_READ_TIMEOUT_SECONDS,
            retries={"max_attempts": AWS_DISCOVERY_MAX_ATTEMPTS, "mode": "standard"},
        ),
    )


def discover_cloudwatch_health_candidates(
    *,
    region_names: list[str],
    keyword: str | None,
    namespace: str = "AWS/EC2",
    metric_name: str = "StatusCheckFailed",
    statistic: str = "Maximum",
    period_seconds: int = 300,
    window_days: int = 30,
    fail_when_above: float = 0.0,
    ec2_clients: Optional[dict[str, Any]] = None,
    cloudwatch_clients: Optional[dict[str, Any]] = None,
    cloudformation_clients: Optional[dict[str, Any]] = None,
    elbv2_clients: Optional[dict[str, Any]] = None,
    ecr_clients: Optional[dict[str, Any]] = None,
    logs_clients: Optional[dict[str, Any]] = None,
    ssm_clients: Optional[dict[str, Any]] = None,
    secretsmanager_clients: Optional[dict[str, Any]] = None,
    acm_clients: Optional[dict[str, Any]] = None,
    ecs_clients: Optional[dict[str, Any]] = None,
    lambda_clients: Optional[dict[str, Any]] = None,
    apigateway_clients: Optional[dict[str, Any]] = None,
    apigatewayv2_clients: Optional[dict[str, Any]] = None,
    rds_clients: Optional[dict[str, Any]] = None,
    autoscaling_clients: Optional[dict[str, Any]] = None,
    kms_clients: Optional[dict[str, Any]] = None,
    sqs_clients: Optional[dict[str, Any]] = None,
    sns_clients: Optional[dict[str, Any]] = None,
    events_clients: Optional[dict[str, Any]] = None,
    eks_clients: Optional[dict[str, Any]] = None,
    elasticbeanstalk_clients: Optional[dict[str, Any]] = None,
    route53_client: Any | None = None,
    cloudfront_client: Any | None = None,
    s3_client: Any | None = None,
    iam_client: Any | None = None,
    apprunner_clients: Optional[dict[str, Any]] = None,
    stepfunctions_clients: Optional[dict[str, Any]] = None,
    cloudwatch_alarm_clients: Optional[dict[str, Any]] = None,
    resourcegroupstaggingapi_clients: Optional[dict[str, Any]] = None,
    cloudtrail_clients: Optional[dict[str, Any]] = None,
) -> CloudWatchHealthDiscoveryReport:
    normalized_regions = tuple(dict.fromkeys(region.strip() for region in region_names if region and region.strip()))
    if not normalized_regions:
        raise HostedMonitoringError("At least one AWS region is required for CloudWatch health discovery.")
    normalized_keyword = keyword.strip().lower() if keyword and keyword.strip() else None
    candidates: list[CloudWatchHealthDiscoveryCandidate] = []
    keyword_tokens = tuple(
        token for token in dict.fromkeys(
            [normalized_keyword] if normalized_keyword else list(DEFAULT_DISCOVERY_KEYWORDS)
        )
        if token
    )
    named_resource_matches: dict[str, set[str]] = {
        "cloudformation": set(),
        "load_balancers": set(),
        "target_groups": set(),
        "ecr": set(),
        "logs": set(),
        "ssm": set(),
        "secretsmanager": set(),
        "acm": set(),
        "ecs": set(),
        "lambda": set(),
        "apigateway": set(),
        "apigatewayv2": set(),
        "rds": set(),
        "autoscaling": set(),
        "kms": set(),
        "sqs": set(),
        "sns": set(),
        "eventbridge": set(),
        "eks": set(),
        "elasticbeanstalk": set(),
        "elasticbeanstalk_environments": set(),
        "route53": set(),
        "route53_health_checks": set(),
        "cloudfront": set(),
        "s3": set(),
        "iam_instance_profiles": set(),
        "apprunner": set(),
        "stepfunctions": set(),
        "cloudwatch_alarms": set(),
        "resource_tags": set(),
    }
    named_resource_provenance: dict[str, set[str]] = {
        "kms": set(),
        "kms_usage": set(),
        "kms_bindings": set(),
    }
    _merge_named_resource_matches(
        named_resource_matches,
        _discover_global_named_resource_matches(
            keyword_tokens=keyword_tokens,
            route53_client=route53_client if route53_client is not None else build_boto3_client("route53", region_name=None),
            cloudfront_client=(
                cloudfront_client if cloudfront_client is not None else build_boto3_client("cloudfront", region_name=None)
            ),
            s3_client=s3_client if s3_client is not None else build_boto3_client("s3", region_name=None),
            iam_client=iam_client if iam_client is not None else build_boto3_client("iam", region_name=None),
        ),
    )
    for region_name in normalized_regions:
        ec2_client = ec2_clients.get(region_name) if ec2_clients is not None else build_ec2_client(region_name=region_name)
        cloudwatch_client = (
            cloudwatch_clients.get(region_name) if cloudwatch_clients is not None else build_cloudwatch_client(region_name=region_name)
        )
        _merge_named_resource_matches(
            named_resource_matches,
            _discover_named_resource_matches(
                keyword_tokens=keyword_tokens,
                cloudformation_client=cloudformation_clients.get(region_name) if cloudformation_clients is not None else build_boto3_client("cloudformation", region_name=region_name),
                elbv2_client=elbv2_clients.get(region_name) if elbv2_clients is not None else build_boto3_client("elbv2", region_name=region_name),
                ecr_client=ecr_clients.get(region_name) if ecr_clients is not None else build_boto3_client("ecr", region_name=region_name),
                logs_client=logs_clients.get(region_name) if logs_clients is not None else build_boto3_client("logs", region_name=region_name),
                ssm_client=ssm_clients.get(region_name) if ssm_clients is not None else build_boto3_client("ssm", region_name=region_name),
                secretsmanager_client=secretsmanager_clients.get(region_name) if secretsmanager_clients is not None else build_boto3_client("secretsmanager", region_name=region_name),
                acm_client=acm_clients.get(region_name) if acm_clients is not None else build_boto3_client("acm", region_name=region_name),
                ecs_client=ecs_clients.get(region_name) if ecs_clients is not None else build_boto3_client("ecs", region_name=region_name),
                lambda_client=lambda_clients.get(region_name) if lambda_clients is not None else build_boto3_client("lambda", region_name=region_name),
                apigateway_client=apigateway_clients.get(region_name) if apigateway_clients is not None else build_boto3_client("apigateway", region_name=region_name),
                apigatewayv2_client=apigatewayv2_clients.get(region_name) if apigatewayv2_clients is not None else build_boto3_client("apigatewayv2", region_name=region_name),
                rds_client=rds_clients.get(region_name) if rds_clients is not None else build_boto3_client("rds", region_name=region_name),
                autoscaling_client=autoscaling_clients.get(region_name) if autoscaling_clients is not None else build_boto3_client("autoscaling", region_name=region_name),
                kms_client=kms_clients.get(region_name) if kms_clients is not None else build_boto3_client("kms", region_name=region_name),
                sqs_client=sqs_clients.get(region_name) if sqs_clients is not None else build_boto3_client("sqs", region_name=region_name),
                sns_client=sns_clients.get(region_name) if sns_clients is not None else build_boto3_client("sns", region_name=region_name),
                events_client=events_clients.get(region_name) if events_clients is not None else build_boto3_client("events", region_name=region_name),
                eks_client=eks_clients.get(region_name) if eks_clients is not None else build_boto3_client("eks", region_name=region_name),
                elasticbeanstalk_client=(
                    elasticbeanstalk_clients.get(region_name)
                    if elasticbeanstalk_clients is not None
                    else build_boto3_client("elasticbeanstalk", region_name=region_name)
                ),
                apprunner_client=(
                    apprunner_clients.get(region_name)
                    if apprunner_clients is not None
                    else build_boto3_client("apprunner", region_name=region_name)
                ),
                stepfunctions_client=(
                    stepfunctions_clients.get(region_name)
                    if stepfunctions_clients is not None
                    else build_boto3_client("stepfunctions", region_name=region_name)
                ),
                cloudwatch_alarm_client=(
                    cloudwatch_alarm_clients.get(region_name)
                    if cloudwatch_alarm_clients is not None
                    else build_boto3_client("cloudwatch", region_name=region_name)
                ),
                resourcegroupstaggingapi_client=(
                    resourcegroupstaggingapi_clients.get(region_name)
                    if resourcegroupstaggingapi_clients is not None
                    else build_boto3_client("resourcegroupstaggingapi", region_name=region_name)
                ),
            ),
        )
        _merge_named_resource_matches(
            named_resource_provenance,
            _discover_named_resource_provenance(
                keyword_tokens=keyword_tokens,
                kms_client=kms_clients.get(region_name) if kms_clients is not None else build_boto3_client("kms", region_name=region_name),
                cloudtrail_client=(
                    cloudtrail_clients.get(region_name)
                    if cloudtrail_clients is not None
                    else build_boto3_client("cloudtrail", region_name=region_name)
                ),
                region_name=region_name,
            ),
        )
        response = ec2_client.describe_instances(
            Filters=[{"Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped"]}]
        )
        for reservation in response.get("Reservations", []):
            for instance in reservation.get("Instances", []):
                instance_id = str(instance.get("InstanceId") or "").strip()
                if not instance_id:
                    continue
                instance_state = str(((instance.get("State") or {}).get("Name") or "")).strip() or "unknown"
                tags = instance.get("Tags") or []
                security_groups = tuple(
                    str(group.get("GroupName") or "").strip()
                    for group in (instance.get("SecurityGroups") or [])
                    if str(group.get("GroupName") or "").strip()
                )
                instance_name = next(
                    (str(tag.get("Value") or "").strip() for tag in tags if str(tag.get("Key") or "").strip() == "Name"),
                    None,
                )
                ownership_conflict_detected, ownership_conflict_reason = _classify_ownership_conflict(
                    instance_id=instance_id,
                    instance_name=instance_name,
                    key_name=str(instance.get("KeyName") or "").strip() or None,
                    security_group_names=security_groups,
                    tags=tags,
                )
                searchable_fields = [instance_id, instance_name or ""]
                searchable_fields.extend(
                    f"{str(tag.get('Key') or '').strip()}={str(tag.get('Value') or '').strip()}" for tag in tags
                )
                searchable_fields.extend(security_groups)
                searchable_text = " ".join(field for field in searchable_fields if field).lower()
                if normalized_keyword is not None and normalized_keyword not in searchable_text:
                    continue
                export_report = build_cloudwatch_health_export(
                    namespace=namespace,
                    metric_name=metric_name,
                    dimensions=[{"Name": "InstanceId", "Value": instance_id}],
                    region_name=region_name,
                    window_days=window_days,
                    period_seconds=period_seconds,
                    statistic=statistic,
                    fail_when_above=fail_when_above,
                    cloudwatch_client=cloudwatch_client,
                )
                suggested_parts = [
                    ".venv/bin/post-relay",
                    "hosted",
                    "cloudwatch-slo-audit",
                    "--namespace",
                    namespace,
                    "--metric-name",
                    metric_name,
                    "--dimension",
                    f"InstanceId={instance_id}",
                    "--region",
                    region_name,
                    "--window-days",
                    str(window_days),
                    "--period-seconds",
                    str(export_report.period_seconds),
                    "--statistic",
                    statistic,
                    "--fail-when-above",
                    f"{fail_when_above:g}",
                    "--output-file",
                    "monitor-export.json",
                    "--db",
                    "data/hosted.sqlite",
                    "--json-out",
                    "artifacts/hosted-uptime-summary.json",
                ]
                candidates.append(
                    CloudWatchHealthDiscoveryCandidate(
                        region_name=region_name,
                        namespace=namespace,
                        metric_name=metric_name,
                        statistic=statistic,
                        period_seconds=period_seconds,
                        fail_when_above=fail_when_above,
                        dimensions=({"Name": "InstanceId", "Value": instance_id},),
                        instance_id=instance_id,
                        instance_state=instance_state,
                        instance_name=instance_name,
                        key_name=str(instance.get("KeyName") or "").strip() or None,
                        launch_time=(
                            instance.get("LaunchTime").astimezone(timezone.utc).isoformat(timespec="seconds")
                            if instance.get("LaunchTime") is not None
                            else None
                        ),
                        private_ip_address=str(instance.get("PrivateIpAddress") or "").strip() or None,
                        public_ip_address=str(instance.get("PublicIpAddress") or "").strip() or None,
                        private_dns_name=str(instance.get("PrivateDnsName") or "").strip() or None,
                        public_dns_name=str(instance.get("PublicDnsName") or "").strip() or None,
                        vpc_id=str(instance.get("VpcId") or "").strip() or None,
                        subnet_id=str(instance.get("SubnetId") or "").strip() or None,
                        security_group_names=security_groups,
                        ownership_conflict_detected=ownership_conflict_detected,
                        ownership_conflict_reason=ownership_conflict_reason,
                        matched_keyword=normalized_keyword,
                        datapoint_count=export_report.datapoint_count,
                        ok_count=export_report.ok_count,
                        fail_count=export_report.fail_count,
                        first_checked_at=export_report.first_checked_at,
                        last_checked_at=export_report.last_checked_at,
                        suggested_command=shlex.join(suggested_parts),
                    )
                )
    candidates.sort(key=lambda item: (-(1 if item.instance_name else 0), item.instance_name or "", item.region_name, item.instance_id))
    return CloudWatchHealthDiscoveryReport(
        region_names=normalized_regions,
        namespace=namespace,
        metric_name=metric_name,
        statistic=statistic,
        period_seconds=period_seconds,
        window_days=window_days,
        fail_when_above=fail_when_above,
        keyword=normalized_keyword,
        candidate_count=len(candidates),
        candidates=tuple(candidates),
        named_resource_matches={key: tuple(sorted(values)) for key, values in named_resource_matches.items()},
        named_resource_provenance={key: tuple(sorted(values)) for key, values in named_resource_provenance.items() if values},
    )


def render_cloudwatch_health_export_report(report: CloudWatchHealthExportReport) -> str:
    dimensions_text = ", ".join(f"{item['Name']}={item['Value']}" for item in report.dimensions)
    lines = [
        "Hosted CloudWatch Health Export",
        f"Namespace: {report.namespace}",
        f"Metric: {report.metric_name}",
        f"Statistic: {report.statistic}",
        f"Region: {report.region_name or '[default]'}",
        f"Dimensions: {dimensions_text}",
        f"Window days: {report.window_days}",
        f"Period seconds: {report.period_seconds}",
        f"Threshold: > {report.fail_when_above:g} => fail",
        f"Datapoints: {report.datapoint_count}",
        f"OK datapoints: {report.ok_count}",
        f"Fail datapoints: {report.fail_count}",
    ]
    if report.first_checked_at is not None:
        lines.append(f"First checked_at: {report.first_checked_at}")
    if report.last_checked_at is not None:
        lines.append(f"Last checked_at: {report.last_checked_at}")
    if report.requested_period_seconds is not None and report.requested_period_seconds != report.period_seconds:
        lines.append(
            f"Requested period seconds: {report.requested_period_seconds} (raised to {report.period_seconds} to stay within CloudWatch's 1440-datapoint limit)"
        )
    if report.datapoint_count == 0:
        lines.append("No CloudWatch datapoints were returned for the requested query.")
    return "\n".join(lines)


def render_cloudwatch_health_discovery_report(report: CloudWatchHealthDiscoveryReport) -> str:
    lines = [
        "Hosted CloudWatch Health Discovery",
        f"Regions: {', '.join(report.region_names)}",
        f"Metric: {report.namespace}/{report.metric_name}",
        f"Statistic: {report.statistic}",
        f"Window days: {report.window_days}",
        f"Period seconds: {report.period_seconds}",
        f"Threshold: > {report.fail_when_above:g} => fail",
        f"Candidates: {report.candidate_count}",
    ]
    if report.keyword is not None:
        lines.append(f"Keyword filter: {report.keyword}")
    if any(report.named_resource_matches.values()):
        for key, values in report.named_resource_matches.items():
            if values:
                lines.append(f"{key}: {', '.join(values)}")
        for key, values in (report.named_resource_provenance or {}).items():
            if values:
                lines.append(f"{key}_provenance: {', '.join(values)}")
    else:
        lines.append("Named/tag deployment signals: none matched default project/resource keywords in the scanned regions.")
    if not report.candidates:
        lines.append("No EC2 candidates matched the requested regions/filter.")
        return "\n".join(lines)
    for index, candidate in enumerate(report.candidates, start=1):
        label = candidate.instance_name or candidate.instance_id
        if candidate.instance_name:
            label = f"{candidate.instance_name} ({candidate.instance_id})"
        lines.extend(
            [
                f"{index}. {label}",
                f"   Region: {candidate.region_name}",
                f"   State: {candidate.instance_state}",
                f"   Key pair: {candidate.key_name or '<none>'}",
                f"   Launch time: {candidate.launch_time or '<unknown>'}",
                f"   Private IP: {candidate.private_ip_address or '<none>'}",
                f"   Public IP: {candidate.public_ip_address or '<none>'}",
                f"   Private DNS: {candidate.private_dns_name or '<none>'}",
                f"   Public DNS: {candidate.public_dns_name or '<none>'}",
                f"   VPC/Subnet: {(candidate.vpc_id or '<none>')}/{(candidate.subnet_id or '<none>')}",
                f"   Security groups: {', '.join(candidate.security_group_names) if candidate.security_group_names else '<none>'}",
                f"   Ownership conflict: {candidate.ownership_conflict_reason if candidate.ownership_conflict_detected else 'none'}",
                f"   Datapoints: {candidate.datapoint_count}",
                f"   Fail datapoints: {candidate.fail_count}",
                f"   First checked_at: {candidate.first_checked_at or '<none>'}",
                f"   Last checked_at: {candidate.last_checked_at or '<none>'}",
                f"   Suggested command: {candidate.suggested_command}",
            ]
        )
    return "\n".join(lines)


def write_cloudwatch_health_observations(report: CloudWatchHealthExportReport, output_path: Path) -> Path:
    destination = output_path.expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(list(report.observations), indent=2) + "\n", encoding="utf-8")
    return destination


def write_cloudwatch_health_discovery_report(report: CloudWatchHealthDiscoveryReport, output_path: Path) -> Path:
    destination = output_path.expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report.to_payload(), indent=2) + "\n", encoding="utf-8")
    return destination


def write_cloudwatch_monitor_source_template(template: dict[str, object], output_path: Path) -> Path:
    destination = output_path.expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(template, indent=2) + "\n", encoding="utf-8")
    return destination


def _discover_named_resource_matches(
    *,
    keyword_tokens: tuple[str, ...],
    cloudformation_client: Any,
    elbv2_client: Any,
    ecr_client: Any,
    logs_client: Any,
    ssm_client: Any,
    secretsmanager_client: Any,
    acm_client: Any,
    ecs_client: Any,
    lambda_client: Any,
    apigateway_client: Any,
    apigatewayv2_client: Any,
    rds_client: Any,
    autoscaling_client: Any,
    kms_client: Any,
    sqs_client: Any,
    sns_client: Any,
    events_client: Any,
    eks_client: Any,
    elasticbeanstalk_client: Any,
    apprunner_client: Any,
    stepfunctions_client: Any,
    cloudwatch_alarm_client: Any,
    resourcegroupstaggingapi_client: Any,
) -> dict[str, set[str]]:
    matches: dict[str, set[str]] = {
        "cloudformation": set(),
        "load_balancers": set(),
        "target_groups": set(),
        "ecr": set(),
        "logs": set(),
        "ssm": set(),
        "secretsmanager": set(),
        "acm": set(),
        "ecs": set(),
        "lambda": set(),
        "apigateway": set(),
        "apigatewayv2": set(),
        "rds": set(),
        "autoscaling": set(),
        "kms": set(),
        "sqs": set(),
        "sns": set(),
        "eventbridge": set(),
        "eks": set(),
        "elasticbeanstalk": set(),
        "elasticbeanstalk_environments": set(),
        "apprunner": set(),
        "stepfunctions": set(),
        "cloudwatch_alarms": set(),
        "resource_tags": set(),
    }
    try:
        for stack in cloudformation_client.describe_stacks().get("Stacks", []):
            _maybe_add_match(matches["cloudformation"], str(stack.get("StackName") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for load_balancer in elbv2_client.describe_load_balancers().get("LoadBalancers", []):
            _maybe_add_match(matches["load_balancers"], str(load_balancer.get("LoadBalancerName") or ""), keyword_tokens)
        for target_group in elbv2_client.describe_target_groups().get("TargetGroups", []):
            _maybe_add_match(matches["target_groups"], str(target_group.get("TargetGroupName") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for repository in ecr_client.describe_repositories().get("repositories", []):
            _maybe_add_match(matches["ecr"], str(repository.get("repositoryName") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for log_group in logs_client.describe_log_groups().get("logGroups", []):
            _maybe_add_match(matches["logs"], str(log_group.get("logGroupName") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for parameter in ssm_client.describe_parameters().get("Parameters", []):
            _maybe_add_match(matches["ssm"], str(parameter.get("Name") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for secret in secretsmanager_client.list_secrets().get("SecretList", []):
            _maybe_add_match(matches["secretsmanager"], str(secret.get("Name") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for certificate in acm_client.list_certificates().get("CertificateSummaryList", []):
            _maybe_add_match(matches["acm"], str(certificate.get("DomainName") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for cluster_arn in ecs_client.list_clusters().get("clusterArns", []):
            _maybe_add_match(matches["ecs"], str(cluster_arn or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for function in lambda_client.list_functions().get("Functions", []):
            _maybe_add_match(matches["lambda"], str(function.get("FunctionName") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for rest_api in apigateway_client.get_rest_apis().get("items", []):
            _maybe_add_match(matches["apigateway"], str(rest_api.get("name") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for api in apigatewayv2_client.get_apis().get("Items", []):
            _maybe_add_match(matches["apigatewayv2"], str(api.get("Name") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for instance in rds_client.describe_db_instances().get("DBInstances", []):
            _maybe_add_match(matches["rds"], str(instance.get("DBInstanceIdentifier") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for group in autoscaling_client.describe_auto_scaling_groups().get("AutoScalingGroups", []):
            _maybe_add_match(matches["autoscaling"], str(group.get("AutoScalingGroupName") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for alias in kms_client.list_aliases().get("Aliases", []):
            _maybe_add_match(matches["kms"], str(alias.get("AliasName") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for queue_url in sqs_client.list_queues().get("QueueUrls", []):
            _maybe_add_match(matches["sqs"], str(queue_url or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for topic in sns_client.list_topics().get("Topics", []):
            _maybe_add_match(matches["sns"], str(topic.get("TopicArn") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for rule in events_client.list_rules().get("Rules", []):
            _maybe_add_match(matches["eventbridge"], str(rule.get("Name") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for cluster_name in eks_client.list_clusters().get("clusters", []):
            _maybe_add_match(matches["eks"], str(cluster_name or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for application in elasticbeanstalk_client.describe_applications().get("Applications", []):
            _maybe_add_match(matches["elasticbeanstalk"], str(application.get("ApplicationName") or ""), keyword_tokens)
        for environment in elasticbeanstalk_client.describe_environments().get("Environments", []):
            _maybe_add_match(
                matches["elasticbeanstalk_environments"],
                str(environment.get("EnvironmentName") or "") or str(environment.get("CNAME") or ""),
                keyword_tokens,
            )
    except Exception:
        pass
    try:
        for service in apprunner_client.list_services().get("ServiceSummaryList", []):
            _maybe_add_match(matches["apprunner"], str(service.get("ServiceName") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for machine in stepfunctions_client.list_state_machines().get("stateMachines", []):
            _maybe_add_match(matches["stepfunctions"], str(machine.get("name") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        response = cloudwatch_alarm_client.describe_alarms()
        for alarm in response.get("MetricAlarms", []):
            _maybe_add_match(matches["cloudwatch_alarms"], str(alarm.get("AlarmName") or ""), keyword_tokens)
        for alarm in response.get("CompositeAlarms", []):
            _maybe_add_match(matches["cloudwatch_alarms"], str(alarm.get("AlarmName") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        pagination_token: str | None = None
        while True:
            request: dict[str, Any] = {"ResourcesPerPage": 100}
            if pagination_token:
                request["PaginationToken"] = pagination_token
            response = resourcegroupstaggingapi_client.get_resources(**request)
            for mapping in response.get("ResourceTagMappingList", []):
                _maybe_add_tagged_resource_match(matches["resource_tags"], mapping, keyword_tokens)
            pagination_token = str(response.get("PaginationToken") or "").strip() or None
            if pagination_token is None:
                break
    except Exception:
        pass
    return matches


def _discover_global_named_resource_matches(
    *,
    keyword_tokens: tuple[str, ...],
    route53_client: Any,
    cloudfront_client: Any,
    s3_client: Any,
    iam_client: Any,
) -> dict[str, set[str]]:
    matches: dict[str, set[str]] = {
        "route53": set(),
        "route53_health_checks": set(),
        "cloudfront": set(),
        "s3": set(),
        "iam_instance_profiles": set(),
    }
    try:
        for zone in route53_client.list_hosted_zones().get("HostedZones", []):
            _maybe_add_match(matches["route53"], str(zone.get("Name") or ""), keyword_tokens)
        for health_check in route53_client.list_health_checks().get("HealthChecks", []):
            _maybe_add_match(
                matches["route53_health_checks"],
                str((health_check.get("HealthCheckConfig") or {}).get("FullyQualifiedDomainName") or "")
                or str(health_check.get("CallerReference") or ""),
                keyword_tokens,
            )
    except Exception:
        pass
    try:
        distribution_list = (cloudfront_client.list_distributions().get("DistributionList") or {}).get("Items", [])
        for distribution in distribution_list:
            aliases = ((distribution.get("Aliases") or {}).get("Items") or [])
            values = [str(alias or "") for alias in aliases]
            values.append(str(distribution.get("DomainName") or ""))
            values.append(str(distribution.get("Comment") or ""))
            for value in values:
                _maybe_add_match(matches["cloudfront"], value, keyword_tokens)
    except Exception:
        pass
    try:
        for bucket in s3_client.list_buckets().get("Buckets", []):
            _maybe_add_match(matches["s3"], str(bucket.get("Name") or ""), keyword_tokens)
    except Exception:
        pass
    try:
        for profile in iam_client.list_instance_profiles().get("InstanceProfiles", []):
            _maybe_add_match(matches["iam_instance_profiles"], str(profile.get("InstanceProfileName") or ""), keyword_tokens)
    except Exception:
        pass
    return matches


def _discover_named_resource_provenance(
    *,
    keyword_tokens: tuple[str, ...],
    kms_client: Any,
    cloudtrail_client: Any,
    region_name: str,
) -> dict[str, set[str]]:
    provenance: dict[str, set[str]] = {"kms": set(), "kms_usage": set(), "kms_bindings": set()}
    try:
        aliases = [
            alias
            for alias in kms_client.list_aliases().get("Aliases", [])
            if str(alias.get("AliasName") or "").strip()
        ]
        aliases = [
            alias
            for alias in aliases
            if any(token in str(alias.get("AliasName") or "").strip().lower() for token in keyword_tokens)
        ]
    except Exception:
        aliases = []
    if not aliases:
        return provenance
    alias_key_pairs = tuple(
        (
            str(alias.get("AliasName") or "").strip(),
            str(alias.get("TargetKeyId") or "").strip(),
        )
        for alias in aliases
    )
    for alias_name, target_key_id in alias_key_pairs:
        if not target_key_id:
            continue
        provenance["kms_bindings"].update(
            _describe_kms_bindings(
                kms_client=kms_client,
                alias_name=alias_name,
                target_key_id=target_key_id,
                region_name=region_name,
            )
        )
    try:
        next_token: str | None = None
        pages_remaining = 3
        while pages_remaining > 0:
            request: dict[str, Any] = {
                "LookupAttributes": [{"AttributeKey": "EventSource", "AttributeValue": "kms.amazonaws.com"}],
                "MaxResults": 50,
            }
            if next_token:
                request["NextToken"] = next_token
            response = cloudtrail_client.lookup_events(**request)
            for event in response.get("Events", []):
                raw_event = str(event.get("CloudTrailEvent") or "")
                lowered_event = raw_event.lower()
                parsed_event = _parse_cloudtrail_event(raw_event)
                event_name = str(event.get("EventName") or "").strip()
                event_time = event.get("EventTime")
                rendered_time = (
                    event_time.astimezone(timezone.utc).isoformat(timespec="seconds")
                    if hasattr(event_time, "astimezone")
                    else str(event_time or "")
                )
                for alias_name, target_key_id in alias_key_pairs:
                    if alias_name.lower() not in lowered_event and (
                        not target_key_id or target_key_id.lower() not in lowered_event
                    ):
                        continue
                    if event_name in KMS_USAGE_EVENT_NAMES:
                        actor = _cloudtrail_actor_label(event=event, parsed_event=parsed_event)
                        provenance["kms_usage"].add(
                            f"{alias_name} ({region_name}): {event_name} by {actor} at {rendered_time}"
                        )
                    else:
                        provenance["kms"].add(
                            f"{alias_name} ({region_name}): {event_name} by {str(event.get('Username') or '').strip() or '<unknown>'} at {rendered_time}"
                        )
                    break
            next_token = str(response.get("NextToken") or "").strip() or None
            if next_token is None:
                break
            pages_remaining -= 1
    except Exception:
        pass
    return provenance


def _describe_kms_bindings(
    *,
    kms_client: Any,
    alias_name: str,
    target_key_id: str,
    region_name: str,
) -> set[str]:
    findings: set[str] = set()
    try:
        policy_response = kms_client.get_key_policy(KeyId=target_key_id, PolicyName="default")
        policy_text = str(policy_response.get("Policy") or "")
        policy_payload = json.loads(policy_text) if policy_text else {}
        principals: set[str] = set()
        for statement in policy_payload.get("Statement") or []:
            if not isinstance(statement, dict):
                continue
            principal = statement.get("Principal")
            if isinstance(principal, dict):
                aws_principal = principal.get("AWS")
                if isinstance(aws_principal, list):
                    principals.update(str(value).strip() for value in aws_principal if str(value).strip())
                else:
                    value = str(aws_principal or "").strip()
                    if value:
                        principals.add(value)
        if principals:
            rendered = ", ".join(sorted(principals))
            findings.add(f"{alias_name} ({region_name}): key policy principals = {rendered}")
    except Exception:
        pass
    try:
        grants = kms_client.list_grants(KeyId=target_key_id).get("Grants", [])
        if not grants:
            findings.add(f"{alias_name} ({region_name}): no grants")
        else:
            grantees = sorted(
                {
                    str(grant.get("GranteePrincipal") or "").strip()
                    for grant in grants
                    if str(grant.get("GranteePrincipal") or "").strip()
                }
            )
            if grantees:
                findings.add(f"{alias_name} ({region_name}): grant principals = {', '.join(grantees)}")
    except Exception:
        pass
    try:
        tags = kms_client.list_resource_tags(KeyId=target_key_id).get("Tags", [])
        if not tags:
            findings.add(f"{alias_name} ({region_name}): no resource tags")
        else:
            rendered_tags = []
            for tag in tags:
                if not isinstance(tag, dict):
                    continue
                key = str(tag.get("TagKey") or "").strip()
                value = str(tag.get("TagValue") or "").strip()
                if key:
                    rendered_tags.append(f"{key}={value}")
            if rendered_tags:
                findings.add(f"{alias_name} ({region_name}): resource tags = {', '.join(rendered_tags)}")
    except Exception:
        pass
    return findings


def _maybe_add_match(target: set[str], value: str, keyword_tokens: tuple[str, ...]) -> None:
    normalized_value = value.strip()
    if not normalized_value:
        return
    lowered = normalized_value.lower()
    if any(token in lowered for token in keyword_tokens):
        target.add(normalized_value)


def _maybe_add_tagged_resource_match(
    target: set[str],
    resource_mapping: dict[str, Any],
    keyword_tokens: tuple[str, ...],
) -> None:
    resource_arn = str(resource_mapping.get("ResourceARN") or "").strip()
    if not resource_arn:
        return
    matched_tags: list[str] = []
    for tag in resource_mapping.get("Tags") or []:
        if not isinstance(tag, dict):
            continue
        key = str(tag.get("Key") or "").strip()
        value = str(tag.get("Value") or "").strip()
        searchable_text = f"{key}={value}".lower()
        if any(token in searchable_text for token in keyword_tokens):
            matched_tags.append(f"{key}={value}")
    if matched_tags:
        target.add(f"{resource_arn} [{'; '.join(dict.fromkeys(matched_tags))}]")


def _merge_named_resource_matches(target: dict[str, set[str]], source: dict[str, set[str]]) -> None:
    for key, values in source.items():
        target.setdefault(key, set()).update(values)


def _parse_cloudtrail_event(raw_event: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(raw_event)
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def _cloudtrail_actor_label(*, event: dict[str, Any], parsed_event: dict[str, Any] | None) -> str:
    if parsed_event is not None:
        user_identity = parsed_event.get("userIdentity")
        if isinstance(user_identity, dict):
            session_context = user_identity.get("sessionContext")
            if isinstance(session_context, dict):
                session_issuer = session_context.get("sessionIssuer")
                if isinstance(session_issuer, dict):
                    for key in ("arn", "userName", "principalId", "type"):
                        value = str(session_issuer.get(key) or "").strip()
                        if value:
                            return value
            for key in ("arn", "principalId", "userName", "invokedBy", "type"):
                value = str(user_identity.get(key) or "").strip()
                if value:
                    return value
    username = str(event.get("Username") or "").strip()
    return username or "<unknown>"


def _classify_ownership_conflict(
    *,
    instance_id: str,
    instance_name: str | None,
    key_name: str | None,
    security_group_names: tuple[str, ...],
    tags: list[dict[str, Any]],
) -> tuple[bool, str | None]:
    searchable_fields = [instance_id, instance_name or "", key_name or ""]
    searchable_fields.extend(security_group_names)
    searchable_fields.extend(
        f"{str(tag.get('Key') or '').strip()}={str(tag.get('Value') or '').strip()}" for tag in tags
    )
    searchable_text = " ".join(field for field in searchable_fields if field).lower()
    for keyword in ("clawdbot", "clawd.bot", "clawd-bot"):
        if keyword in searchable_text:
            return True, f"candidate metadata references another app keyword: {keyword}"
    return False, None


def _normalize_cloudwatch_period_seconds(*, window_days: int, requested_period_seconds: int) -> int:
    minimum_period_seconds = max(
        requested_period_seconds,
        int((window_days * 86400 + CLOUDWATCH_GET_METRIC_STATISTICS_MAX_DATAPOINTS - 1) / CLOUDWATCH_GET_METRIC_STATISTICS_MAX_DATAPOINTS),
    )
    if minimum_period_seconds % 60 != 0:
        minimum_period_seconds = ((minimum_period_seconds + 59) // 60) * 60
    return minimum_period_seconds

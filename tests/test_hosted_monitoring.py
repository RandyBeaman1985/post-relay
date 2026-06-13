from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from post_relay.hosted_monitoring import (
    CloudWatchHealthDiscoveryCandidate,
    CloudWatchHealthExportReport,
    CloudWatchHealthDiscoveryReport,
    HostedMonitoringError,
    build_cloudwatch_health_export,
    discover_enabled_aws_regions,
    discover_cloudwatch_health_candidates,
    parse_cloudwatch_dimensions,
    render_cloudwatch_health_discovery_report,
    render_cloudwatch_health_export_report,
    write_cloudwatch_health_discovery_report,
    write_cloudwatch_health_observations,
)


class FakeCloudWatchClient:
    def __init__(self, datapoints):
        self.datapoints = datapoints
        self.calls = []

    def get_metric_statistics(self, **kwargs):
        self.calls.append(kwargs)
        return {"Datapoints": list(self.datapoints)}


class FakeEc2Client:
    def __init__(self, instances):
        self.instances = instances
        self.calls = []

    def describe_instances(self, **kwargs):
        self.calls.append(kwargs)
        return {"Reservations": [{"Instances": list(self.instances)}]}


class StaticListClient:
    def __init__(self, method_name: str, payload: dict):
        self.method_name = method_name
        self.payload = payload

    def __getattr__(self, name: str):
        if name != self.method_name:
            raise AttributeError(name)
        return lambda **kwargs: dict(self.payload)


class MultiMethodStaticClient:
    def __init__(self, payloads: dict[str, dict]):
        self.payloads = payloads

    def __getattr__(self, name: str):
        if name not in self.payloads:
            raise AttributeError(name)
        return lambda **kwargs: dict(self.payloads[name])


def test_parse_cloudwatch_dimensions_accepts_short_and_long_forms():
    assert parse_cloudwatch_dimensions(["InstanceId=i-123", "Name=AutoScalingGroupName,Value=asg-prod"]) == [
        {"Name": "InstanceId", "Value": "i-123"},
        {"Name": "AutoScalingGroupName", "Value": "asg-prod"},
    ]


def test_parse_cloudwatch_dimensions_rejects_invalid_value():
    with pytest.raises(HostedMonitoringError):
        parse_cloudwatch_dimensions(["InstanceId"])


def test_discover_enabled_aws_regions_filters_to_enabled_regions():
    client = StaticListClient(
        "describe_regions",
        {
            "Regions": [
                {"RegionName": "us-east-1", "OptInStatus": "opt-in-not-required"},
                {"RegionName": "us-west-2", "OptInStatus": "opted-in"},
                {"RegionName": "ap-east-1", "OptInStatus": "not-opted-in"},
            ]
        },
    )

    assert discover_enabled_aws_regions(ec2_client=client) == ("us-east-1", "us-west-2")


def test_build_cloudwatch_health_export_maps_datapoints_to_importable_observations():
    client = FakeCloudWatchClient(
        [
            {"Timestamp": datetime(2026, 5, 1, 0, 0, tzinfo=timezone.utc), "Maximum": 0.0},
            {"Timestamp": datetime(2026, 5, 1, 1, 0, tzinfo=timezone.utc), "Maximum": 1.0},
        ]
    )

    report = build_cloudwatch_health_export(
        namespace="AWS/EC2",
        metric_name="StatusCheckFailed",
        dimensions=[{"Name": "InstanceId", "Value": "i-123"}],
        region_name="us-east-1",
        window_days=30,
        period_seconds=300,
        statistic="Maximum",
        fail_when_above=0.0,
        latency_ms=0,
        cloudwatch_client=client,
        end_time=datetime(2026, 5, 2, 0, 0, tzinfo=timezone.utc),
    )

    assert report.datapoint_count == 2
    assert report.ok_count == 1
    assert report.fail_count == 1
    assert report.first_checked_at == "2026-05-01T00:00:00+00:00"
    assert report.last_checked_at == "2026-05-01T01:00:00+00:00"
    assert report.period_seconds == 1800
    assert report.requested_period_seconds == 300
    assert report.observations[0]["status"] == "ok"
    assert report.observations[1]["status"] == "fail"
    assert "StatusCheckFailed" in str(report.observations[0]["detail"])
    assert client.calls[0]["Namespace"] == "AWS/EC2"
    assert client.calls[0]["MetricName"] == "StatusCheckFailed"
    assert client.calls[0]["Period"] == 1800


def test_render_and_write_cloudwatch_health_export(tmp_path: Path):
    report = CloudWatchHealthExportReport(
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

    rendered = render_cloudwatch_health_export_report(report)
    output_path = write_cloudwatch_health_observations(report, tmp_path / "monitor-export.json")

    assert "Hosted CloudWatch Health Export" in rendered
    assert "Datapoints: 1" in rendered
    assert output_path.read_text(encoding="utf-8").startswith("[\n  {")


def test_discover_cloudwatch_health_candidates_builds_ec2_backed_suggestions():
    ec2_client = FakeEc2Client(
        [
            {
                "InstanceId": "i-123",
                "State": {"Name": "running"},
                "PrivateIpAddress": "10.0.1.10",
                "PublicIpAddress": "54.1.2.3",
                "PrivateDnsName": "ip-10-0-1-10.ec2.internal",
                "PublicDnsName": "ec2-54-1-2-3.compute.amazonaws.com",
                "VpcId": "vpc-123",
                "SubnetId": "subnet-123",
                "SecurityGroups": [{"GroupName": "post-relay-sg"}],
                "Tags": [{"Key": "Name", "Value": "post-relay-api"}],
            },
            {
                "InstanceId": "i-456",
                "State": {"Name": "running"},
                "Tags": [{"Key": "Name", "Value": "other-service"}],
            },
        ]
    )
    cloudwatch_client = FakeCloudWatchClient(
        [
            {"Timestamp": datetime(2026, 5, 1, 0, 0, tzinfo=timezone.utc), "Maximum": 0.0},
            {"Timestamp": datetime(2026, 5, 1, 1, 0, tzinfo=timezone.utc), "Maximum": 1.0},
        ]
    )

    report = discover_cloudwatch_health_candidates(
        region_names=["us-east-1"],
        keyword="relay",
        ec2_clients={"us-east-1": ec2_client},
        cloudwatch_clients={"us-east-1": cloudwatch_client},
        cloudformation_clients={"us-east-1": StaticListClient("describe_stacks", {"Stacks": [{"StackName": "post-relay-prod"}]})},
        elbv2_clients={
            "us-east-1": type(
                "Elbv2Client",
                (),
                {
                    "describe_load_balancers": lambda self=None: {"LoadBalancers": [{"LoadBalancerName": "post-relay-alb"}]},
                    "describe_target_groups": lambda self=None: {"TargetGroups": [{"TargetGroupName": "post-relay-tg"}]},
                },
            )()
        },
        ecr_clients={"us-east-1": StaticListClient("describe_repositories", {"repositories": [{"repositoryName": "post-relay"}]})},
        logs_clients={"us-east-1": StaticListClient("describe_log_groups", {"logGroups": [{"logGroupName": "/aws/post-relay"}]})},
        ssm_clients={"us-east-1": StaticListClient("describe_parameters", {"Parameters": [{"Name": "/post-relay/config"}]})},
        secretsmanager_clients={"us-east-1": StaticListClient("list_secrets", {"SecretList": [{"Name": "post-relay/secret"}]})},
        acm_clients={"us-east-1": StaticListClient("list_certificates", {"CertificateSummaryList": [{"DomainName": "api.post-relay.example.com"}]})},
        ecs_clients={"us-east-1": StaticListClient("list_clusters", {"clusterArns": ["arn:aws:ecs:us-east-1:123456789012:cluster/post-relay"]})},
        lambda_clients={"us-east-1": StaticListClient("list_functions", {"Functions": [{"FunctionName": "post-relay-worker"}]})},
        apigateway_clients={"us-east-1": StaticListClient("get_rest_apis", {"items": [{"name": "post-relay-api"}]})},
        apigatewayv2_clients={"us-east-1": StaticListClient("get_apis", {"Items": [{"Name": "post-relay-http"}]})},
        rds_clients={"us-east-1": StaticListClient("describe_db_instances", {"DBInstances": [{"DBInstanceIdentifier": "post-relay-db"}]})},
        autoscaling_clients={"us-east-1": StaticListClient("describe_auto_scaling_groups", {"AutoScalingGroups": [{"AutoScalingGroupName": "post-relay-asg"}]})},
        kms_clients={
            "us-east-1": MultiMethodStaticClient(
                {
                    "list_aliases": {
                        "Aliases": [{"AliasName": "alias/post-relay-meta-v1", "TargetKeyId": "1234abcd-5678-ef90-1234-56789abcdef0"}]
                    },
                    "get_key_policy": {
                        "Policy": '{"Version":"2012-10-17","Statement":[{"Principal":{"AWS":"arn:aws:iam::123456789012:root"}}]}'
                    },
                    "list_grants": {"Grants": []},
                    "list_resource_tags": {"Tags": []},
                }
            )
        },
        sqs_clients={"us-east-1": StaticListClient("list_queues", {"QueueUrls": ["https://sqs.us-east-1.amazonaws.com/123456789012/post-relay-jobs"]})},
        sns_clients={"us-east-1": StaticListClient("list_topics", {"Topics": [{"TopicArn": "arn:aws:sns:us-east-1:123456789012:post-relay-events"}]})},
        events_clients={"us-east-1": StaticListClient("list_rules", {"Rules": [{"Name": "post-relay-nightly"}]})},
        eks_clients={"us-east-1": StaticListClient("list_clusters", {"clusters": ["post-relay-eks"]})},
        elasticbeanstalk_clients={
            "us-east-1": type(
                "ElasticBeanstalkClient",
                (),
                {
                    "describe_applications": lambda self=None: {"Applications": [{"ApplicationName": "post-relay-app"}]},
                    "describe_environments": lambda self=None: {"Environments": [{"EnvironmentName": "post-relay-env"}]},
                },
            )()
        },
        apprunner_clients={"us-east-1": StaticListClient("list_services", {"ServiceSummaryList": [{"ServiceName": "post-relay-runner"}]})},
        stepfunctions_clients={"us-east-1": StaticListClient("list_state_machines", {"stateMachines": [{"name": "post-relay-flow"}]})},
        cloudwatch_alarm_clients={
            "us-east-1": StaticListClient("describe_alarms", {"MetricAlarms": [{"AlarmName": "post-relay-alarm"}], "CompositeAlarms": []})
        },
        resourcegroupstaggingapi_clients={
            "us-east-1": StaticListClient(
                "get_resources",
                {
                    "ResourceTagMappingList": [
                        {
                            "ResourceARN": "arn:aws:ecs:us-east-1:123456789012:service/default/generic",
                            "Tags": [{"Key": "Project", "Value": "post-relay"}],
                        }
                    ]
                },
            )
        },
        cloudtrail_clients={
            "us-east-1": StaticListClient(
                "lookup_events",
                {
                    "Events": [
                        {
                            "EventTime": datetime(2026, 5, 29, 11, 51, 18, tzinfo=timezone.utc),
                            "EventName": "CreateAlias",
                            "Username": "root",
                            "CloudTrailEvent": '{"requestParameters":{"aliasName":"alias/post-relay-meta-v1"}}',
                        },
                        {
                            "EventTime": datetime(2026, 5, 29, 12, 0, 0, tzinfo=timezone.utc),
                            "EventName": "DescribeKey",
                            "Username": "root",
                            "CloudTrailEvent": '{"eventName":"DescribeKey","requestParameters":{"keyId":"1234abcd-5678-ef90-1234-56789abcdef0"},"resources":[{"ARN":"arn:aws:kms:us-east-1:123456789012:key/1234abcd-5678-ef90-1234-56789abcdef0"}]}',
                        },
                        {
                            "EventTime": datetime(2026, 5, 29, 12, 5, 0, tzinfo=timezone.utc),
                            "EventName": "Decrypt",
                            "Username": "assumed-role",
                            "CloudTrailEvent": '{"eventName":"Decrypt","requestParameters":{"keyId":"1234abcd-5678-ef90-1234-56789abcdef0"},"resources":[{"ARN":"arn:aws:kms:us-east-1:123456789012:key/1234abcd-5678-ef90-1234-56789abcdef0"}],"userIdentity":{"sessionContext":{"sessionIssuer":{"arn":"arn:aws:iam::123456789012:role/post-relay-task-role"}}}}',
                        }
                    ]
                },
            )
        },
        route53_client=type(
            "Route53Client",
            (),
            {
                "list_hosted_zones": lambda self=None: {"HostedZones": [{"Name": "post-relay.example.com."}]},
                "list_health_checks": lambda self=None: {
                    "HealthChecks": [{"HealthCheckConfig": {"FullyQualifiedDomainName": "api.post-relay.example.com"}}]
                },
            },
        )(),
        cloudfront_client=type(
            "CloudFrontClient",
            (),
            {
                "list_distributions": lambda self=None: {
                    "DistributionList": {
                        "Items": [
                            {
                                "DomainName": "d111111abcdef8.cloudfront.net",
                                "Comment": "post-relay cdn",
                                "Aliases": {"Items": ["cdn.post-relay.example.com"]},
                            }
                        ]
                    }
                }
            },
        )(),
        s3_client=StaticListClient("list_buckets", {"Buckets": [{"Name": "post-relay-assets"}]}),
        iam_client=StaticListClient("list_instance_profiles", {"InstanceProfiles": [{"InstanceProfileName": "post-relay-profile"}]}),
    )

    assert report.candidate_count == 1
    candidate = report.candidates[0]
    assert candidate.instance_id == "i-123"
    assert candidate.instance_name == "post-relay-api"
    assert candidate.key_name is None
    assert candidate.private_ip_address == "10.0.1.10"
    assert candidate.public_ip_address == "54.1.2.3"
    assert candidate.security_group_names == ("post-relay-sg",)
    assert candidate.ownership_conflict_detected is False
    assert candidate.ownership_conflict_reason is None
    assert candidate.datapoint_count == 2
    assert candidate.fail_count == 1
    assert "--dimension InstanceId=i-123" in candidate.suggested_command
    assert "--period-seconds 1800" in candidate.suggested_command
    assert report.named_resource_matches["cloudformation"] == ("post-relay-prod",)
    assert report.named_resource_matches["load_balancers"] == ("post-relay-alb",)
    assert report.named_resource_matches["acm"] == ("api.post-relay.example.com",)
    assert report.named_resource_matches["ecs"] == ("arn:aws:ecs:us-east-1:123456789012:cluster/post-relay",)
    assert report.named_resource_matches["lambda"] == ("post-relay-worker",)
    assert report.named_resource_matches["apigateway"] == ("post-relay-api",)
    assert report.named_resource_matches["apigatewayv2"] == ("post-relay-http",)
    assert report.named_resource_matches["rds"] == ("post-relay-db",)
    assert report.named_resource_matches["autoscaling"] == ("post-relay-asg",)
    assert report.named_resource_matches["kms"] == ("alias/post-relay-meta-v1",)
    assert report.named_resource_matches["sqs"] == ("https://sqs.us-east-1.amazonaws.com/123456789012/post-relay-jobs",)
    assert report.named_resource_matches["sns"] == ("arn:aws:sns:us-east-1:123456789012:post-relay-events",)
    assert report.named_resource_matches["eventbridge"] == ("post-relay-nightly",)
    assert report.named_resource_matches["eks"] == ("post-relay-eks",)
    assert report.named_resource_matches["elasticbeanstalk"] == ("post-relay-app",)
    assert report.named_resource_matches["elasticbeanstalk_environments"] == ("post-relay-env",)
    assert report.named_resource_matches["apprunner"] == ("post-relay-runner",)
    assert report.named_resource_matches["stepfunctions"] == ("post-relay-flow",)
    assert report.named_resource_matches["cloudwatch_alarms"] == ("post-relay-alarm",)
    assert report.named_resource_matches["resource_tags"] == (
        "arn:aws:ecs:us-east-1:123456789012:service/default/generic [Project=post-relay]",
    )
    assert report.named_resource_provenance == {
        "kms": (
            "alias/post-relay-meta-v1 (us-east-1): CreateAlias by root at 2026-05-29T11:51:18+00:00",
            "alias/post-relay-meta-v1 (us-east-1): DescribeKey by root at 2026-05-29T12:00:00+00:00",
        ),
        "kms_bindings": (
            "alias/post-relay-meta-v1 (us-east-1): key policy principals = arn:aws:iam::123456789012:root",
            "alias/post-relay-meta-v1 (us-east-1): no grants",
            "alias/post-relay-meta-v1 (us-east-1): no resource tags",
        ),
        "kms_usage": ("alias/post-relay-meta-v1 (us-east-1): Decrypt by arn:aws:iam::123456789012:role/post-relay-task-role at 2026-05-29T12:05:00+00:00",),
    }
    assert report.named_resource_matches["route53"] == ("post-relay.example.com.",)
    assert report.named_resource_matches["route53_health_checks"] == ("api.post-relay.example.com",)
    assert report.named_resource_matches["cloudfront"] == ("cdn.post-relay.example.com", "post-relay cdn")
    assert report.named_resource_matches["s3"] == ("post-relay-assets",)
    assert report.named_resource_matches["iam_instance_profiles"] == ("post-relay-profile",)
    assert cloudwatch_client.calls[0]["MetricName"] == "StatusCheckFailed"


def test_render_and_write_cloudwatch_health_discovery(tmp_path: Path):
    report = CloudWatchHealthDiscoveryReport(
        region_names=("us-east-1",),
        namespace="AWS/EC2",
        metric_name="StatusCheckFailed",
        statistic="Maximum",
        period_seconds=300,
        window_days=30,
        fail_when_above=0.0,
        keyword="relay",
        candidate_count=1,
        named_resource_matches={
            "cloudformation": ("post-relay-prod",),
            "load_balancers": (),
            "target_groups": (),
            "ecr": (),
            "logs": (),
            "ssm": (),
            "secretsmanager": (),
            "acm": (),
            "ecs": (),
            "lambda": (),
            "apigateway": (),
            "apigatewayv2": (),
            "rds": (),
            "autoscaling": (),
            "kms": (),
            "sqs": (),
            "sns": (),
            "eventbridge": (),
            "eks": (),
            "elasticbeanstalk": (),
            "elasticbeanstalk_environments": (),
            "apprunner": (),
            "stepfunctions": (),
            "cloudwatch_alarms": (),
            "resource_tags": (),
            "route53": (),
            "route53_health_checks": (),
            "cloudfront": (),
            "s3": (),
            "iam_instance_profiles": (),
        },
        candidates=(
            CloudWatchHealthDiscoveryCandidate(
                region_name="us-east-1",
                namespace="AWS/EC2",
                metric_name="StatusCheckFailed",
                statistic="Maximum",
                period_seconds=300,
                fail_when_above=0.0,
                dimensions=({"Name": "InstanceId", "Value": "i-123"},),
                instance_id="i-123",
                instance_state="running",
                instance_name="post-relay-api",
                key_name=None,
                launch_time="2026-05-01T00:00:00+00:00",
                private_ip_address="10.0.1.10",
                public_ip_address="54.1.2.3",
                private_dns_name="ip-10-0-1-10.ec2.internal",
                public_dns_name="ec2-54-1-2-3.compute.amazonaws.com",
                vpc_id="vpc-123",
                subnet_id="subnet-123",
                security_group_names=("post-relay-sg",),
                ownership_conflict_detected=False,
                ownership_conflict_reason=None,
                matched_keyword="relay",
                datapoint_count=288,
                ok_count=288,
                fail_count=0,
                first_checked_at="2026-05-01T00:00:00+00:00",
                last_checked_at="2026-05-30T00:00:00+00:00",
                suggested_command=".venv/bin/post-relay hosted cloudwatch-slo-audit --dimension InstanceId=i-123",
            ),
        ),
    )

    rendered = render_cloudwatch_health_discovery_report(report)
    output_path = write_cloudwatch_health_discovery_report(report, tmp_path / "cloudwatch-discovery.json")

    assert "Hosted CloudWatch Health Discovery" in rendered
    assert "Candidates: 1" in rendered
    assert "cloudformation: post-relay-prod" in rendered
    assert "kms_provenance" not in rendered
    assert "post-relay-api (i-123)" in rendered
    assert "Key pair: <none>" in rendered
    assert "Security groups: post-relay-sg" in rendered
    assert "Ownership conflict: none" in rendered
    assert output_path.read_text(encoding="utf-8").startswith("{\n  \"region_names\"")


def test_discover_cloudwatch_health_candidates_flags_other_app_keywords():
    ec2_client = FakeEc2Client(
        [
            {
                "InstanceId": "i-999",
                "State": {"Name": "running"},
                "SecurityGroups": [{"GroupName": "clawdbot-sg"}],
                "Tags": [{"Key": "Name", "Value": "clawdbot-gateway"}],
            },
        ]
    )
    cloudwatch_client = FakeCloudWatchClient([])

    report = discover_cloudwatch_health_candidates(
        region_names=["us-east-1"],
        keyword=None,
        ec2_clients={"us-east-1": ec2_client},
        cloudwatch_clients={"us-east-1": cloudwatch_client},
        cloudformation_clients={"us-east-1": StaticListClient("describe_stacks", {"Stacks": []})},
        elbv2_clients={
            "us-east-1": type(
                "Elbv2Client",
                (),
                {
                    "describe_load_balancers": lambda self=None: {"LoadBalancers": []},
                    "describe_target_groups": lambda self=None: {"TargetGroups": []},
                },
            )()
        },
        ecr_clients={"us-east-1": StaticListClient("describe_repositories", {"repositories": []})},
        logs_clients={"us-east-1": StaticListClient("describe_log_groups", {"logGroups": []})},
        ssm_clients={"us-east-1": StaticListClient("describe_parameters", {"Parameters": []})},
        secretsmanager_clients={"us-east-1": StaticListClient("list_secrets", {"SecretList": []})},
        acm_clients={"us-east-1": StaticListClient("list_certificates", {"CertificateSummaryList": []})},
        ecs_clients={"us-east-1": StaticListClient("list_clusters", {"clusterArns": []})},
        lambda_clients={"us-east-1": StaticListClient("list_functions", {"Functions": []})},
        apigateway_clients={"us-east-1": StaticListClient("get_rest_apis", {"items": []})},
        apigatewayv2_clients={"us-east-1": StaticListClient("get_apis", {"Items": []})},
        rds_clients={"us-east-1": StaticListClient("describe_db_instances", {"DBInstances": []})},
        autoscaling_clients={"us-east-1": StaticListClient("describe_auto_scaling_groups", {"AutoScalingGroups": []})},
        kms_clients={"us-east-1": StaticListClient("list_aliases", {"Aliases": []})},
        sqs_clients={"us-east-1": StaticListClient("list_queues", {"QueueUrls": []})},
        sns_clients={"us-east-1": StaticListClient("list_topics", {"Topics": []})},
        events_clients={"us-east-1": StaticListClient("list_rules", {"Rules": []})},
        eks_clients={"us-east-1": StaticListClient("list_clusters", {"clusters": []})},
        elasticbeanstalk_clients={
            "us-east-1": type(
                "ElasticBeanstalkClientEmpty",
                (),
                {
                    "describe_applications": lambda self=None: {"Applications": []},
                    "describe_environments": lambda self=None: {"Environments": []},
                },
            )()
        },
        apprunner_clients={"us-east-1": StaticListClient("list_services", {"ServiceSummaryList": []})},
        stepfunctions_clients={"us-east-1": StaticListClient("list_state_machines", {"stateMachines": []})},
        cloudwatch_alarm_clients={"us-east-1": StaticListClient("describe_alarms", {"MetricAlarms": [], "CompositeAlarms": []})},
        resourcegroupstaggingapi_clients={"us-east-1": StaticListClient("get_resources", {"ResourceTagMappingList": []})},
        cloudtrail_clients={"us-east-1": StaticListClient("lookup_events", {"Events": []})},
        route53_client=type(
            "Route53ClientEmpty",
            (),
            {
                "list_hosted_zones": lambda self=None: {"HostedZones": []},
                "list_health_checks": lambda self=None: {"HealthChecks": []},
            },
        )(),
        cloudfront_client=type(
            "CloudFrontClientEmpty",
            (),
            {"list_distributions": lambda self=None: {"DistributionList": {"Items": []}}},
        )(),
        s3_client=StaticListClient("list_buckets", {"Buckets": []}),
        iam_client=StaticListClient("list_instance_profiles", {"InstanceProfiles": []}),
    )

    candidate = report.candidates[0]
    assert candidate.ownership_conflict_detected is True
    assert candidate.ownership_conflict_reason == "candidate metadata references another app keyword: clawdbot"


def test_discover_cloudwatch_health_candidates_flags_other_app_key_name():
    ec2_client = FakeEc2Client(
        [
            {
                "InstanceId": "i-998",
                "State": {"Name": "running"},
                "KeyName": "clawdbot-server",
                "SecurityGroups": [{"GroupName": "launch-wizard-1"}],
                "Tags": [],
            },
        ]
    )
    cloudwatch_client = FakeCloudWatchClient([])

    report = discover_cloudwatch_health_candidates(
        region_names=["us-east-1"],
        keyword=None,
        ec2_clients={"us-east-1": ec2_client},
        cloudwatch_clients={"us-east-1": cloudwatch_client},
        cloudformation_clients={"us-east-1": StaticListClient("describe_stacks", {"Stacks": []})},
        elbv2_clients={
            "us-east-1": type(
                "Elbv2Client",
                (),
                {
                    "describe_load_balancers": lambda self=None: {"LoadBalancers": []},
                    "describe_target_groups": lambda self=None: {"TargetGroups": []},
                },
            )()
        },
        ecr_clients={"us-east-1": StaticListClient("describe_repositories", {"repositories": []})},
        logs_clients={"us-east-1": StaticListClient("describe_log_groups", {"logGroups": []})},
        ssm_clients={"us-east-1": StaticListClient("describe_parameters", {"Parameters": []})},
        secretsmanager_clients={"us-east-1": StaticListClient("list_secrets", {"SecretList": []})},
        acm_clients={"us-east-1": StaticListClient("list_certificates", {"CertificateSummaryList": []})},
        ecs_clients={"us-east-1": StaticListClient("list_clusters", {"clusterArns": []})},
        lambda_clients={"us-east-1": StaticListClient("list_functions", {"Functions": []})},
        apigateway_clients={"us-east-1": StaticListClient("get_rest_apis", {"items": []})},
        apigatewayv2_clients={"us-east-1": StaticListClient("get_apis", {"Items": []})},
        rds_clients={"us-east-1": StaticListClient("describe_db_instances", {"DBInstances": []})},
        autoscaling_clients={"us-east-1": StaticListClient("describe_auto_scaling_groups", {"AutoScalingGroups": []})},
        kms_clients={"us-east-1": StaticListClient("list_aliases", {"Aliases": []})},
        sqs_clients={"us-east-1": StaticListClient("list_queues", {"QueueUrls": []})},
        sns_clients={"us-east-1": StaticListClient("list_topics", {"Topics": []})},
        events_clients={"us-east-1": StaticListClient("list_rules", {"Rules": []})},
        eks_clients={"us-east-1": StaticListClient("list_clusters", {"clusters": []})},
        elasticbeanstalk_clients={
            "us-east-1": type(
                "ElasticBeanstalkClientEmpty2",
                (),
                {
                    "describe_applications": lambda self=None: {"Applications": []},
                    "describe_environments": lambda self=None: {"Environments": []},
                },
            )()
        },
        apprunner_clients={"us-east-1": StaticListClient("list_services", {"ServiceSummaryList": []})},
        stepfunctions_clients={"us-east-1": StaticListClient("list_state_machines", {"stateMachines": []})},
        cloudwatch_alarm_clients={"us-east-1": StaticListClient("describe_alarms", {"MetricAlarms": [], "CompositeAlarms": []})},
        resourcegroupstaggingapi_clients={"us-east-1": StaticListClient("get_resources", {"ResourceTagMappingList": []})},
        cloudtrail_clients={"us-east-1": StaticListClient("lookup_events", {"Events": []})},
        route53_client=type(
            "Route53ClientEmpty2",
            (),
            {
                "list_hosted_zones": lambda self=None: {"HostedZones": []},
                "list_health_checks": lambda self=None: {"HealthChecks": []},
            },
        )(),
        cloudfront_client=type(
            "CloudFrontClientEmpty2",
            (),
            {"list_distributions": lambda self=None: {"DistributionList": {"Items": []}}},
        )(),
        s3_client=StaticListClient("list_buckets", {"Buckets": []}),
        iam_client=StaticListClient("list_instance_profiles", {"InstanceProfiles": []}),
    )

    candidate = report.candidates[0]
    assert candidate.key_name == "clawdbot-server"
    assert candidate.ownership_conflict_detected is True
    assert candidate.ownership_conflict_reason == "candidate metadata references another app keyword: clawdbot"

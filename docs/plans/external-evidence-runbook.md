# External Evidence Runbook

Use this runbook for the PRD criteria that cannot be honestly closed by local unit/integration tests alone.

## Artifact root

Default root: `artifacts/`

Bootstrap the non-secret local prerequisites first:

```bash
.venv/bin/post-relay acceptance bootstrap-local --project-root .
.venv/bin/post-relay acceptance seed-local-evidence --project-root .
.venv/bin/post-relay acceptance prepare-external-evidence --project-root . --artifact-root artifacts --env-file .env
.venv/bin/post-relay acceptance readiness-status --project-root .
.venv/bin/post-relay acceptance next-steps --project-root . --artifact-root artifacts
```

For PRD 12, readiness now checks two separate local prerequisites: the plugin bundle under Lightroom `Modules/`, and a compatible local Lightroom Classic host. The cloud Lightroom desktop app (`Adobe Lightroom.app`) is not sufficient for the Lua publish-service SDK path.
If that host prerequisite is not met, `acceptance next-steps` will stop emitting the normal PRD 12 runtime-attestation commands for the local macOS path and will instead tell you to move to a Lightroom Classic host first.
Likewise, if live Anthropic or Meta credentials are still missing, `acceptance next-steps` will suppress the normal PRD 1 and PRD 8 live-evidence commands until those prerequisites are satisfied.
If the existing PRD 6 artifact already shows a Cloudflare hostname resolution failure, `acceptance next-steps` will now say that explicitly and steer you toward either an environment where `*.trycloudflare.com` resolves or an ngrok retry when `POST_RELAY_NGROK_AUTHTOKEN` is present.

Run the structured audit:

```bash
.venv/bin/post-relay acceptance evidence-status --artifact-root artifacts
```

## Expected artifact files

### PRD 1

- `artifacts/llm-benchmark.json`
- Produced by:

```bash
.venv/bin/post-relay analytics llm-benchmark-run --post-id 1 --repeats 3 --env-file .env --json-out artifacts/llm-benchmark.json --db data/post_relay.sqlite
.venv/bin/post-relay analytics llm-benchmark-audit --post-id 1 --env-file .env --json-out artifacts/llm-benchmark.json --db data/post_relay.sqlite
```

This requires a real `POST_RELAY_ANTHROPIC_API_KEY`, `ANTHROPIC_API_KEY`, `POST_RELAY_ANTHROPIC_AUTH_TOKEN`, or `ANTHROPIC_AUTH_TOKEN` plus a runnable local draft. In practice, a real API key is the safer default because some organizations reject OAuth subscriber tokens for API calls.

Required fields:

- `ac1_status = PASS`
- `ac2_status = PASS`
- `benchmark_run_id` present
- `generation_ids` length `>= 3`
- `model` present
- `prompt_hashes` length `>= 3`
- `latency_p95_ms < 8000`
- `repeated_prompt_cache_hit_rate > 0.70`

### PRD 5

- `artifacts/vision-benchmark.json`
- Produced by:

```bash
.venv/bin/post-relay vision benchmark --model vit_b_32 --sample-size 1000 --config config/photo_sources.yaml --json-out artifacts/vision-benchmark.json --db data/post_relay.sqlite
.venv/bin/post-relay vision benchmark-audit --model vit_b_32 --sample-size 1000 --config config/photo_sources.yaml --json-out artifacts/vision-benchmark.json --db data/post_relay.sqlite
```

Required fields:

- `ac5_2_status = PASS`

### PRD 6

- `artifacts/tunnel-smoke.json`
- Produced by:

```bash
.venv/bin/post-relay tunnel smoke --post-id 1 --provider cloudflared --json-out artifacts/tunnel-smoke.json --db data/post_relay.sqlite
.venv/bin/post-relay tunnel smoke-audit --post-id 1 --provider cloudflared --json-out artifacts/tunnel-smoke.json --db data/post_relay.sqlite
```

Required fields:

- `ac6_1_status = PASS`
- `http_status = 200`
- `content_type` non-empty
- `content_length > 0`
- `content_sha256` present

### PRD 8

- `artifacts/reel-validation.json`
- Produced by:

```bash
.venv/bin/post-relay meta validate-reel-publish --post-id 1 --from-tunnel --env-file .env --execute --json-out artifacts/reel-validation.json --db data/post_relay.sqlite
.venv/bin/post-relay meta reel-publish-audit --post-id 1 --from-tunnel --env-file .env --json-out artifacts/reel-validation.json --db data/post_relay.sqlite
```

Required fields:

- `status = published`
- `meta_called = true`
- `container_id` present
- `status_code` present
- `published_media_id` present
- `poll_attempts >= 1`
- `elapsed_seconds >= 1`
- `video_url_sha256` present
- `caption_sha256` present

### PRD 11

Structured external evidence expected:

- `artifacts/hosted-kms-audit.json`
- `artifacts/hosted-pen-test.json`
- `artifacts/hosted-uptime-summary.json`

Required fields:

- `ac11_2_status = PASS`
- `ac11_3_status = PASS`
- `ac11_5_status = PASS`

Local operator foundation for the KMS artifact:

```bash
.venv/bin/post-relay hosted meta-kms-audit --env-file .env --json-out artifacts/hosted-kms-audit.json
```

This audit now requires a real external-KMS round-trip for each configured DEK key reference. A production-looking ARN string alone is not enough; the configured key references must successfully complete generate/decrypt verification and the artifact must record `kms_round_trip_verified=true`.

Local operator foundation for the tenant-isolation artifact:

```bash
.venv/bin/post-relay hosted tenant-attestation-template --env-file .env --output artifacts/tenant-pen-test-template.md
.venv/bin/post-relay hosted tenant-isolation-audit --env-file .env --attestation-file artifacts/tenant-pen-test-template.md --json-out artifacts/hosted-pen-test.json
```

The generated tenant attestation file is only a placeholder. `hosted tenant-isolation-audit` will keep failing until the template is replaced with completed external assessment notes.
The completed tenant attestation should also set `- Evidence reference:` to a concrete local supporting file path; the audit records `external_attestation_evidence_sha256` only when that file exists.

Local operator foundation for the uptime/SLO artifact:

```bash
.venv/bin/post-relay hosted discover-cloudwatch-health --all-enabled-regions --json-out artifacts/cloudwatch-health-discovery.json
.venv/bin/post-relay hosted monitor-source-template --discovery-file artifacts/cloudwatch-health-discovery.json --output artifacts/hosted-monitor-source.json
.venv/bin/post-relay hosted export-cloudwatch-health --namespace AWS/EC2 --metric-name StatusCheckFailed --dimension InstanceId=i-123 --region us-east-1 --window-days 30 --period-seconds 1800 --statistic Maximum --fail-when-above 0 --output-file monitor-export.json
.venv/bin/post-relay hosted cloudwatch-slo-audit --namespace AWS/EC2 --metric-name StatusCheckFailed --dimension InstanceId=i-123 --region us-east-1 --window-days 30 --period-seconds 1800 --statistic Maximum --fail-when-above 0 --output-file monitor-export.json --db data/hosted.sqlite --json-out artifacts/hosted-uptime-summary.json
.venv/bin/post-relay hosted import-health-observations --input-file monitor-export.json --db data/hosted.sqlite
.venv/bin/post-relay hosted slo-audit --db data/hosted.sqlite --window-days 30 --json-out artifacts/hosted-uptime-summary.json
```

`hosted discover-cloudwatch-health` is the first step when the real hosted metric source is still unknown; it scans EC2-backed candidates and prints ready-to-run `hosted cloudwatch-slo-audit` commands. Use `--all-enabled-regions` when the deployment region is not already known; that path expands the scan across every enabled AWS region in the current account and is the correct default for uncertain ownership. The discovery report also includes non-EC2 ownership clues such as KMS aliases; named CloudFormation/ELB/ECR/Logs/SSM/Secrets/ACM/ECS/Lambda/API Gateway/RDS/Auto Scaling resources; Route53, CloudFront, S3, IAM instance profile, Elastic Beanstalk, EKS, SQS, SNS, and EventBridge names; and AWS resource-tag matches. The default scan also checks repo-derived hosted resource names such as `post-relay-hosted` and `hosted-publish`, so shared accounts can still surface Post Relay ownership evidence even when no viable EC2 uptime candidate exists yet and service names are generic. When discovery only finds a KMS alias, the artifact now also records CloudTrail provenance for that alias when available; treat a locally created alias as an ownership clue, not as uptime-source proof. `hosted monitor-source-template` should be completed immediately after discovery so the chosen CloudWatch source is backed by an explicit ownership attestation before the 30-day SLO artifact is captured. `hosted export-cloudwatch-health` converts real CloudWatch metric datapoints into the same observation rows that `hosted import-health-observations` expects. `hosted cloudwatch-slo-audit` is the one-shot version of the same path and is the preferred operator command when the real hosted metric/dimensions are known. For EC2-backed hosts, `AWS/EC2` + `StatusCheckFailed` with `--statistic Maximum --fail-when-above 0` is the intended starting point; adapt the metric/dimensions to your real hosted deployment if it uses a different health signal. The CloudWatch export path automatically raises too-small periods to stay within AWS's 1440-datapoint limit for long windows such as 30 days, so the suggested commands from discovery are safe to run directly. `hosted import-health-observations` records the imported file path, SHA256, imported row count, and observation span into the hosted DB. `hosted slo-audit` now carries that `latest_import` provenance into `artifacts/hosted-uptime-summary.json`, so PRD 11 AC11.5 requires a real monitor export file, not just manually edited summary numbers.

### PRD 12

Structured external evidence expected:

- `artifacts/lightroom-validation-macos.json`
- `artifacts/lightroom-validation-windows.json`
- `artifacts/adobe-plugin-validation.json`

Produced locally by:

```bash
.venv/bin/post-relay lightroom validate-plugin --json-out artifacts/adobe-plugin-validation.json
.venv/bin/post-relay lightroom install-plugin
.venv/bin/post-relay lightroom runtime-attestation-template --platform macos --output artifacts/lightroom-attestation-macos.json
.venv/bin/post-relay lightroom runtime-audit --platform macos --attestation-file artifacts/lightroom-attestation-macos.json --json-out artifacts/lightroom-validation-macos.json
.venv/bin/post-relay lightroom runtime-attestation-template --platform windows --output artifacts/lightroom-attestation-windows.json
.venv/bin/post-relay lightroom runtime-audit --platform windows --attestation-file artifacts/lightroom-attestation-windows.json --json-out artifacts/lightroom-validation-windows.json
```

The generated Lightroom attestation JSON files are placeholders. They must be edited with real UI/runtime observations before the runtime audits can pass.
They should also set `evidence_reference` to a concrete local supporting file path; the runtime audit records `attestation_evidence_sha256` only when that file exists.
When Lightroom is installed locally, the runtime audit now also records `detected_runtime_host_platform`, `detected_runtime_host_matches_requested_platform`, `detected_lightroom_app_path`, `detected_lightroom_version`, `detected_lightroom_product_variant`, and `detected_lightroom_supported_for_plugin_sdk`; the attestation template pre-fills both `lightroom_app_path` and `lightroom_version` from that detected install when available, and the runtime audit expects those attested values to match the detected local install. On macOS it also records whether a running Lightroom process appears to have the installed plugin bundle loaded, which helps distinguish “installed but not loaded” from “loaded but still not manually attested”. If the local app is the cloud-based Lightroom desktop app instead of Lightroom Classic, or if you request a Windows runtime audit from a non-Windows host, the artifact now marks that explicitly. If no local Classic app is installed but Creative Cloud still shows an active `LTRM` entitlement, readiness and next-steps now flag that as “entitled but not installed” so the operator can go straight to installing Lightroom Classic.

Required fields:

- macOS/Windows:
  - `publish_service_visible = true`
  - `publish_five_photos_ok = true`
- Adobe validation:
  - `basic_validation_passed = true`

## Notes

- Missing files are treated as missing proof, not as passes.
- Present files with the wrong fields are treated as failures, not partial credit.
- This runbook is intentionally strict so completion claims are backed by current artifacts.

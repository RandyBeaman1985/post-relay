# Post Relay

Local-first Instagram travel-photo workflow for turning processed photo folders into reviewed, scheduled, and optionally published posts.

Post Relay started as Andrew's personal workflow for the `andrewhml` Creator account, but the product direction is now to make it usable as a local-first app for other people too. Each user should bring their own photo folders, local database, private credentials, and optional integrations.

## Status

Post Relay is experimental and local-first. The current app supports:

- folder-based local media indexing with dimensions/orientation and available EXIF date/camera/lens metadata
- SQLite-backed candidates, posts, approvals, schedules, analytics snapshots, opportunity records, active user/agent goal artifacts, and user-scoped media-awareness memory
- staged local review artifacts: Stage 1 selection, Stage 2 crop/framing, Stage 3 final preview
- explicit media selection, ordering, lead image, crop/center feedback, and approval invalidation on material edits
- hook/caption/metadata package planning and acceptance
- dry-run Discord-style preview and private-DM operating-loop planning
- optional live-capable Discord DM commands behind environment-provided bot credentials
- self-hosted tunnel staging for Meta publish flows without R2 credentials
- guarded Cloudflare R2 staging upload/cleanup for selected publish media
- official Meta/Facebook Graph read-only validation and guarded single-image/carousel publish validation
- final Meta-bound publish previews, schedule enforcement, durable final publish approvals, and scriptless unattended publish planning
- local post-publish snapshots, read-only insights collection behind explicit `--execute`, follower summaries, and advisory feedback summaries

Safe defaults matter: local preview workflows make no network calls, source media is not mutated, and live publishing requires explicit approval and execute flags.

## Onboarding modes

Start with the lightest mode that gives you value.

| Mode | Purpose | External accounts required? |
| --- | --- | --- |
| Local preview | Scan local processed folders, build candidate posts, render contact sheets, plan copy | No |
| Connected Meta tester | Validate your own Facebook Page + professional Instagram account through the official Graph path | Yes |
| Self-hosted tunnel staging | Publish through Meta without configuring an R2 bucket | No account required if `cloudflared` is installed |
| Self-managed R2 staging | Stage selected publish assets to your own public HTTPS bucket for Meta publishing | Optional |

For the full setup guide, see `docs/setup-own-instance.md`.

For the reusable-user product roadmap, see `docs/plans/product-onboarding-roadmap.md`.

## Hosted API shell

The repo now also includes a local FastAPI shell for the PRD 11 hosted path. It is still a local-safe foundation, not a production SaaS stack: account auth, encrypted Meta connection storage, account-scoped media uploads, hosted draft creation/readback, signed asset URLs, hosted publish validation/queueing, optional external publish-queue broker wiring, a config-driven hosted serve path, a checked-in compose/Docker foundation, and a cookie-backed browser shell all work against the local SQLite DB.

For the production-data-layer track, `src/post_relay/db.py` now also includes explicit hosted Postgres schema export/apply helpers, database-target parsing, runtime connection selection for SQLite vs. Postgres, and a lightweight Postgres compatibility wrapper for the hosted API path. `src/post_relay/hosted_runtime.py` now adds env-driven hosted runtime loading, a launchable `post-relay hosted serve` entrypoint, Redis-style publish queue support, an S3-compatible object-store adapter for managed hosted media, a bootstrap path that initializes the hosted DB/key metadata and managed bucket foundation, standalone worker operator paths, a local-safe hosted smoke path that can exercise signup→connect→upload→draft→queue→worker publish with a fake executor, and env-driven AWS-KMS runtime wiring for hosted Meta-token envelopes. `Dockerfile.hosted` plus `docker-compose.hosted.yml` now provide a checked-in local deployment foundation for API, worker, Postgres, Redis, and MinIO. The broader PRD 11 production stack is still incomplete: there is no proven production deployment, external uptime evidence, or real cloud KMS deployment evidence yet.

Current hosted endpoints:

- `GET /api/health/live`
- `GET /api/health/ready`
- `GET /api/health/slo-summary`
- `POST /api/accounts/signup`
- `POST /api/accounts/login`
- `POST /api/accounts/logout`
- `POST /api/accounts/verify-email/request`
- `POST /api/accounts/verify-email/confirm`
- `GET /api/account/email-outbox`
- `GET /api/account/me`
- `GET /api/connect/meta/oauth-start`
- `GET /api/onboarding/goal`
- `PUT /api/onboarding/goal`
- `POST /api/connect/meta`
- `GET /api/meta/connections`
- `GET /api/security/meta-token-keys`
- `POST /api/security/meta-token-rotate`
- `POST /api/media/uploads`
- `GET /api/media/assets`
- `GET /api/media/assets/{asset_id}`
- `POST /api/drafts`
- `GET /api/drafts`
- `PATCH /api/drafts/{draft_id}`
- `GET /api/drafts/{draft_id}`
- `POST /api/drafts/{draft_id}/submit-review`
- `POST /api/drafts/{draft_id}/approve-content`
- `POST /api/drafts/{draft_id}/schedule`
- `POST /api/drafts/{draft_id}/approve-publish`
- `POST /api/drafts/{draft_id}/publish`
- `GET /api/drafts/{draft_id}/publish-attempts`
- `GET /api/publish-attempts`
- `POST /api/worker/publish/run-once`
- `POST /api/worker/publish/run-batch`
- `GET /api/worker/publish/runtime`
- `GET /api/worker/publish/runs`
- `GET /api/worker/publish/status`
- `GET /api/account/export`
- `DELETE /api/account`
- `POST /api/billing/webhooks/stripe`

Current hosted browser routes:

- `GET /`
- `GET /app/login`
- `GET /app`
- `GET /app/drafts/{draft_id}`

Current hosted runtime commands:

- `.venv/bin/post-relay hosted print-config --env-file .env`
- `.venv/bin/post-relay hosted meta-kms-audit --env-file .env --json-out artifacts/hosted-kms-audit.json`
- `.venv/bin/post-relay hosted tenant-attestation-template --env-file .env --output artifacts/tenant-pen-test-template.md`
- `.venv/bin/post-relay hosted discover-cloudwatch-health --all-enabled-regions --json-out artifacts/cloudwatch-health-discovery.json`
- `.venv/bin/post-relay hosted monitor-source-template --discovery-file artifacts/cloudwatch-health-discovery.json --output artifacts/hosted-monitor-source.json`
- `.venv/bin/post-relay hosted export-cloudwatch-health --namespace AWS/EC2 --metric-name StatusCheckFailed --dimension InstanceId=i-123 --region us-east-1 --window-days 30 --period-seconds 1800 --statistic Maximum --fail-when-above 0 --output-file monitor-export.json`
- `.venv/bin/post-relay hosted cloudwatch-slo-audit --namespace AWS/EC2 --metric-name StatusCheckFailed --dimension InstanceId=i-123 --region us-east-1 --window-days 30 --period-seconds 1800 --statistic Maximum --fail-when-above 0 --output-file monitor-export.json --db data/hosted.sqlite --json-out artifacts/hosted-uptime-summary.json`
- `.venv/bin/post-relay hosted import-health-observations --input-file monitor-export.json --db data/hosted.sqlite`
- `.venv/bin/post-relay hosted slo-audit --db data/hosted.sqlite --window-days 30 --json-out artifacts/hosted-uptime-summary.json`
- `.venv/bin/post-relay hosted tenant-isolation-audit --env-file .env --json-out artifacts/hosted-pen-test.json`
- `.venv/bin/post-relay hosted doctor --env-file .env`
- `.venv/bin/post-relay hosted bootstrap --env-file .env`
- `.venv/bin/post-relay hosted deployment-check`
- `.venv/bin/post-relay hosted smoke-local --env-file .env`
- `.venv/bin/post-relay hosted serve --env-file .env`

`hosted discover-cloudwatch-health` enumerates EC2-backed CloudWatch candidates and prints ready-to-run `hosted cloudwatch-slo-audit` commands, so PRD 11 AC11.5 does not depend on guessing the metric source first. Use `--all-enabled-regions` when the real hosted account/region is uncertain; that now expands discovery across every enabled AWS region in the current account instead of only the default `us-east-1` / `us-west-2` pair. The discovery report now also carries non-EC2 ownership clues such as named CloudFormation/ELB/ECR/Logs/SSM/Secrets resources, ACM/ECS/Lambda/API Gateway/RDS/Auto Scaling names, Route53 zones/health checks, CloudFront distributions, S3 buckets, IAM instance profiles, Elastic Beanstalk apps/environments, App Runner services, Step Functions state machines, CloudWatch alarms, EKS clusters, SQS queues, SNS topics, EventBridge rules, KMS aliases, and AWS resource-tag matches. The default scan also looks for repo-derived hosted resource names such as `post-relay-hosted` and `hosted-publish`, so shared accounts can still show Post Relay ownership evidence even when the deployment uses generic service names and none of the EC2 uptime candidates are valid. When a KMS alias is the only remaining clue, the discovery artifact now also records CloudTrail-style provenance for that alias when available, so PRD 11 can distinguish “shared account has a matching alias” from “shared account has a credible hosted uptime source.” `hosted monitor-source-template` turns that discovery output into a structured ownership-attestation artifact, so the final uptime proof is tied to a confirmed Post Relay source instead of an arbitrary EC2 instance. `hosted export-cloudwatch-health` turns real CloudWatch metric history into the exact JSON shape that `hosted import-health-observations` accepts, so PRD 11 AC11.5 can be backed by actual AWS monitoring data rather than hand-edited placeholders. `hosted cloudwatch-slo-audit` is the one-shot version of that path: export CloudWatch datapoints, import them into the hosted DB, and emit the structured SLO artifact in one command. The CloudWatch export path now automatically raises too-small periods to stay within AWS's 1440-datapoint limit for long windows such as 30 days. `hosted import-health-observations` records import provenance alongside the raw health rows: source file path, source SHA256, imported count, and the imported observation span. `hosted slo-audit` includes that `latest_import` block in `artifacts/hosted-uptime-summary.json`, and PRD 11 AC11.5 now expects real monitor-export provenance rather than hand-edited availability numbers alone.

`hosted meta-kms-audit` now requires more than plausible config: for `external_kms_envelope` mode it performs a real generate/decrypt round-trip against each configured DEK key reference and records `kms_round_trip_verified` plus `verified_provider_versions` in the artifact. Placeholder-looking values or unreachable/invalid AWS KMS references fail the audit.
- `.venv/bin/post-relay hosted worker-once --env-file .env`
- `.venv/bin/post-relay hosted worker-batch --env-file .env --max-attempts 10`
- `.venv/bin/post-relay hosted worker-loop --env-file .env --max-attempts 10 --poll-interval-seconds 30`

Current hosted deployment artifacts:

- `Dockerfile.hosted`
- `docker-compose.hosted.yml`

Hosted publish is still local-operator-driven rather than a production SaaS runtime: dry runs validate payloads, `execute=true` queues a publish attempt, and local worker endpoints process due queued attempts against Meta either one at a time (`POST /api/worker/publish/run-once`) or in bounded batches (`POST /api/worker/publish/run-batch`). The hosted app now also has an optional bounded background worker loop that can wake immediately when new publish work is queued, with operator runtime visibility at `GET /api/worker/publish/runtime`. In addition, the hosted runtime now has standalone operator commands for readiness checks, bootstrap/init, one-shot worker execution, bounded batch execution, a long-running polling worker loop, and a local-safe `hosted smoke-local` flow that drives the hosted API end-to-end with a fake publish executor. When a worker operator token is configured, the trigger/runtime endpoints require `X-Worker-Token` while tenant-facing worker status and run history remain account-authenticated. Queued attempts now carry lease-based worker claims so a second worker run skips actively claimed work until the lease expires, and expired claims recover a draft out of stale `posting` back to `ready_to_publish` before retry. The queue path is no longer DB-only: hosted publish attempts can stay on the local queue by default or enqueue onto an external broker client, and the hosted runtime now includes a concrete Redis-style adapter for that broker path. Successful worker runs mark the hosted draft posted, persist the published media id/URL, and delete the staged hosted upload; OAuth-style token failures mark the Meta connection `reauth_required`. Worker executions are now persisted and tenant-visible through `GET /api/worker/publish/runs`, while `GET /api/worker/publish/status` summarizes queued/claimed/due work and whether execution is manual or background-driven. Hosted media storage is no longer hard-wired to the local filesystem: uploads still work locally by default, but the hosted API now has a managed-object-storage provider mode with per-tenant object-key prefixes, signed app download URLs, managed delete-on-publish cleanup, and purge support for account deletion, and the hosted runtime now has an S3-compatible adapter plus bucket-bootstrap path for wiring that storage from environment config. The hosted shell now also includes an email-verification foundation: signup issues a local-safe verification token preview, queues a verification email into a tenant-visible hosted outbox, `/api/accounts/verify-email/request` rotates a fresh token and queues another verification email, `/api/accounts/verify-email/confirm` marks the account verified, and the workflow can be configured to require verification before onboarding, uploads, draft edits, or publishing. `GET /api/account/email-outbox` exposes the local-safe outbox for inspection, while the delivery layer can stay in `local_outbox` mode or attempt immediate provider-backed delivery through Resend or Postmark when configured. Meta connection setup now also has a hosted OAuth path: `GET /api/connect/meta/oauth-start` issues a stateful authorization URL and `POST /api/connect/meta` can complete the callback by exchanging an OAuth code, discovering linked Page/Instagram accounts, and storing the encrypted token without asking the user to paste a raw access token. The hosted shell also exposes unauthenticated liveness/readiness checks at `GET /api/health/live` and `GET /api/health/ready`, plus a rolling availability summary at `GET /api/health/slo-summary`. It tracks active Meta token DEK versions, quarterly-rotation compliance status, per-account token rewrap history, the provider/key-reference metadata used for each encrypted Meta token, the token-envelope algorithm itself, and now a real external-KMS-style envelope path that wraps a per-token root key instead of requiring locally loaded key material for every version. The default envelope remains the existing local-safe PBKDF2/HMAC/XOR scheme, while an optional `libsodium_secretbox_v1` path is available when PyNaCl is installed. The hosted runtime now also supports env-driven AWS KMS client wiring for those external envelope flows instead of requiring direct test-only injection. These security details surface through `GET /api/security/meta-token-keys`, `GET /api/meta/connections`, and `POST /api/security/meta-token-rotate`. The hosted shell also includes a browser-driven signup/login/dashboard/draft-review shell, onboarding-goal storage, explicit draft review/content-approval/schedule/final-approval gates, Stripe-style webhook handling for subscription start/cancel/payment-failed, a 3-day payment-failure grace window before downgrade, tier-based storage/publish/Meta-connection caps, a tenant export endpoint, and 30-day soft-delete scheduling with a purge helper.

## Quickstart: local preview only

This path does not require Meta, Discord, R2, or any network calls.

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/post-relay setup
```

The setup wizard prompts for a processed/exported photo folder, copies `.env.example` and `config/photo_sources.example.yaml` only when the private files are missing, writes your first local photo source, creates local artifact/export directories, initializes the SQLite DB, and makes no network calls. It now also prints a goal-setup command so a user and agent can agree on the north star before the first chat-driven post recommendation.

You can also pass the folder directly:

```bash
.venv/bin/post-relay setup --photo-root /path/to/your/processed/photos
```

Then run:

```bash
.venv/bin/post-relay doctor --config config/photo_sources.yaml --db data/post_relay.sqlite --env-file .env
.venv/bin/post-relay index scan --config config/photo_sources.yaml --db data/post_relay.sqlite
.venv/bin/post-relay library stats --db data/post_relay.sqlite
.venv/bin/post-relay candidates build --db data/post_relay.sqlite
.venv/bin/post-relay candidates list --db data/post_relay.sqlite
.venv/bin/post-relay drafts create --candidate-id 1 --db data/post_relay.sqlite
.venv/bin/post-relay drafts preview --post-id 1 --db data/post_relay.sqlite
.venv/bin/post-relay drafts artifacts render --post-id 1 --stage select --config config/photo_sources.yaml --db data/post_relay.sqlite
.venv/bin/post-relay drafts reel-thumbnail --post-id 1 --config config/photo_sources.yaml --db data/post_relay.sqlite
.venv/bin/post-relay drafts media-plan --post-id 1 --db data/post_relay.sqlite
.venv/bin/post-relay lightroom catalogs list
.venv/bin/post-relay lightroom connect --catalog ~/Pictures/Lightroom/Main.lrcat --collection IG-Queue --db data/post_relay.sqlite
.venv/bin/post-relay daemon api-key --db data/post_relay.sqlite
.venv/bin/post-relay lightroom validate-plugin --json-out artifacts/adobe-plugin-validation.json
.venv/bin/post-relay lightroom install-plugin
.venv/bin/post-relay lightroom runtime-audit --platform macos --json-out artifacts/lightroom-validation-macos.json
.venv/bin/post-relay lightroom runtime-audit --platform windows --json-out artifacts/lightroom-validation-windows.json
```

`lightroom runtime-audit` now also records detected local Lightroom install facts when available, including the installed app path, detected app version, detected product variant, whether that host is compatible with the Lua plug-in SDK, and whether the requested runtime-audit platform matches the current host OS. The runtime attestation template pre-fills both `lightroom_app_path` and `lightroom_version` from that detected install when available, and the audit now expects those attested values to match the detected local install. On macOS it also probes whether a running Lightroom process appears to have the installed `post-relay.lrdevplugin` bundle loaded via open file handles, so the artifact can distinguish “Lightroom is installed”, “Lightroom is running”, and “the installed plugin bundle still does not appear loaded”. If the local install is the cloud-based `Adobe Lightroom.app` instead of Lightroom Classic, the audit now reports that directly as an unsupported host for the Lua plug-in SDK. When no local Classic app is installed but Creative Cloud logs still show an active `LTRM` entitlement, acceptance readiness now calls that out separately so the next step is “install Lightroom Classic from Creative Cloud,” not “find a license.”

Generated review artifacts are written under the configured artifact root, usually `data/review_artifacts/`. Source media stays untouched.

On supported TTY terminals (`iTerm2`, `WezTerm`, `kitty`, `Ghostty`), `drafts artifacts render`, `drafts media-plan`, `drafts discord-selection-preview`, and `drafts final-preview-artifact render` now also show the rendered PNG inline while still printing the file path. Use `--no-inline` or `POST_RELAY_NO_INLINE=1` to force the old file-path-only behavior. In `tmux`, Post Relay warns and falls back unless passthrough is configured.

## Local files

These files are intentionally local/private and should not be committed:

- `.env` — private credentials, tokens, and per-instance IDs
- `config/photo_sources.yaml` — local/NAS paths and optional staging config
- `data/post_relay.sqlite` — local SQLite database
- `data/review_artifacts/` — generated contact sheets/thumbnails
- `data/publish_exports/` — generated publish-ready media files

Use these committed templates instead:

- `.env.example`
- `config/photo_sources.example.yaml`

## Optional Meta/Instagram integration

Meta integration is optional. Use it only after the local workflow is useful.

Requirements:

- Instagram professional Creator or Business account
- linked Facebook Page
- Facebook user with access to that Page
- Meta app credentials or tester access to a shared Post Relay app
- private user access token with the required Page/Instagram permissions

Configure your own values in `.env`; do not reuse Andrew's IDs or tokens.

Trusted-tester OAuth helper, account discovery, and validation:

```bash
.venv/bin/post-relay meta oauth-login --env-file .env
.venv/bin/post-relay meta oauth-login --env-file .env --execute --code OAUTH_CODE_FROM_REDIRECT
.venv/bin/post-relay meta oauth-login --env-file .env --execute --code OAUTH_CODE_FROM_REDIRECT --update-env --page-id YOUR_FACEBOOK_PAGE_ID --instagram-account-id YOUR_INSTAGRAM_ACCOUNT_ID
.venv/bin/post-relay meta discover-accounts --env-file .env --dry-run
.venv/bin/post-relay meta discover-accounts --env-file .env --execute
.venv/bin/post-relay meta discover-accounts --env-file .env --execute --update-env --page-id YOUR_FACEBOOK_PAGE_ID --instagram-account-id YOUR_INSTAGRAM_ACCOUNT_ID
.venv/bin/post-relay meta validate-readonly --env-file .env --dry-run
```

Token extension dry-run and execute path:

```bash
.venv/bin/post-relay meta token-extend --env-file .env
.venv/bin/post-relay meta token-extend --env-file .env --execute --update-env
```

Publishing is guarded and uses official Meta/Facebook Graph routes only. Public HTTPS media URLs are required for Meta publish containers; local file paths are not sent directly to Meta.

Reels use the same guarded flow as images/carousels, with local ffprobe validation and ffmpeg thumbnail extraction before any publish call:

```bash
.venv/bin/post-relay meta validate-reel-publish --post-id 1 --video-url https://example.com/clip.mp4 --dry-run --db data/post_relay.sqlite
.venv/bin/post-relay meta validate-reel-publish --post-id 1 --from-staged-r2 --config config/photo_sources.yaml --dry-run --db data/post_relay.sqlite
.venv/bin/post-relay meta validate-reel-publish --post-id 1 --from-tunnel --dry-run --json-out artifacts/reel-validation.json --db data/post_relay.sqlite
.venv/bin/post-relay meta reel-publish-audit --post-id 1 --from-tunnel --env-file .env --json-out artifacts/reel-validation.json --db data/post_relay.sqlite
.venv/bin/post-relay meta validate-reel-publish --post-id 1 --video-url https://example.com/clip.mp4 --env-file .env --execute --db data/post_relay.sqlite
```

`meta validate-reel-publish` now supports `--json-out` so a real tunnel or R2-backed reel publish can leave behind a durable validation artifact with a stable run id, source mode, poll counts, elapsed time, and whether Meta endpoints were actually called.
`meta reel-publish-audit` now writes a structured PASS/FAIL artifact even when the checkout lacks a live-ready draft, tunnel session, or Meta credentials, so PRD 8 acceptance no longer stalls at a missing file.

## Recommendation-engine direction

Post Relay's next product direction is making the agent smarter rather than adding more staging infrastructure. See `docs/plans/recommendation-engine-roadmap.md` for the current planning baseline. Recommendation work should start from the active local user/agent goal artifact plus auditable signals already present in the system: candidate metadata, folder/year/filename descriptors, selected media order, crop/export readiness, approvals and revisions, scheduled/published payloads, stored read-only insights, and follower-growth summaries.

The local signal baseline command summarizes which recommendation inputs are present, sparse, or missing without making network calls or mutating state. The candidate ranking command then scores candidate groups with deterministic local signals and explains every contribution without creating or changing posts. It now consults user-scoped Media Awareness memory so previously posted, scheduled, queued, or manually excluded images are warned about and penalized by default; use `--include-used` only for audits or intentional reuse. Local vision scoring can now index deterministic embeddings plus quality scores, refresh near-duplicate pairs, and feed advisory sharpness/duplicate rationale into candidate ranking. Context question generation reuses explicit draft content plus folder/year descriptors before asking only targeted remaining gaps, such as an accepted freeform location that still needs an optional reviewed Meta Page tag. Schedule-window suggestions surface the existing scheduled queue before recommending another slot. Caption-style recommendations read accepted guided packages, active approvals, published snapshots, stored insight snapshots, and lightweight qualitative caption feedback to advise direction without rewriting saved copy. Stored Meta insights can now be retrained into deterministic per-bucket recommendation weights, with manual overrides that stay local and advisory:

```bash
.venv/bin/post-relay tunnel smoke --post-id 1 --provider cloudflared --json-out artifacts/tunnel-smoke.json --db data/post_relay.sqlite
.venv/bin/post-relay tunnel smoke-audit --post-id 1 --provider cloudflared --json-out artifacts/tunnel-smoke.json --db data/post_relay.sqlite
.venv/bin/post-relay acceptance bootstrap-local --project-root .
.venv/bin/post-relay acceptance seed-local-evidence --project-root .
.venv/bin/post-relay acceptance prepare-external-evidence --project-root . --artifact-root artifacts --env-file .env
.venv/bin/post-relay acceptance readiness-status --project-root .
.venv/bin/post-relay acceptance next-steps --project-root . --artifact-root artifacts
.venv/bin/post-relay acceptance evidence-status --artifact-root artifacts
.venv/bin/post-relay recommendations signals --db data/post_relay.sqlite
.venv/bin/post-relay media mark-used --path /path/to/already-posted.jpg --user-key YOUR_NAME --reason "posted before Post Relay" --db data/post_relay.sqlite
.venv/bin/post-relay media used-summary --user-key YOUR_NAME --db data/post_relay.sqlite
.venv/bin/post-relay vision status --db data/post_relay.sqlite
.venv/bin/post-relay vision setup --model vit_b_32 --config config/photo_sources.yaml
.venv/bin/post-relay vision index --model basic_local_v1 --db data/post_relay.sqlite
.venv/bin/post-relay vision benchmark --model vit_b_32 --sample-size 1000 --config config/photo_sources.yaml --json-out artifacts/vision-benchmark.json --db data/post_relay.sqlite
.venv/bin/post-relay vision benchmark-audit --model vit_b_32 --sample-size 1000 --config config/photo_sources.yaml --json-out artifacts/vision-benchmark.json --db data/post_relay.sqlite
.venv/bin/post-relay vision dedupe --candidate-id 1 --threshold 0.92 --db data/post_relay.sqlite
.venv/bin/post-relay recommendations candidates --limit 5 --db data/post_relay.sqlite
.venv/bin/post-relay recommendations candidates --limit 5 --include-used --db data/post_relay.sqlite
.venv/bin/post-relay recommendations retrain --db data/post_relay.sqlite
.venv/bin/post-relay recommendations weights show --db data/post_relay.sqlite
.venv/bin/post-relay recommendations weights override --signal hour_of_day --bucket 9 --weight 0.5 --note "manual override" --db data/post_relay.sqlite
.venv/bin/post-relay recommendations weights clear-override --signal hour_of_day --bucket 9 --db data/post_relay.sqlite
.venv/bin/post-relay recommendations schedule --limit 3 --db data/post_relay.sqlite
.venv/bin/post-relay recommendations caption-style --post-id 1 --db data/post_relay.sqlite
.venv/bin/post-relay recommendations caption-feedback --post-id 1 --sentiment positive --signal hook_first --note "Hook landed" --reviewed-by YOUR_NAME --db data/post_relay.sqlite
.venv/bin/post-relay drafts questions generate --post-id 1 --db data/post_relay.sqlite
.venv/bin/post-relay meta validate-reel-publish --post-id 1 --from-tunnel --dry-run --db data/post_relay.sqlite
```

`vision benchmark` now emits a stable benchmark run id plus both the requested device and the effective runtime device, so a captured AC5.2 artifact can prove whether the benchmark actually ran on MPS, CPU, or another accelerator.
`vision benchmark-audit` now writes a structured PASS/FAIL artifact even when the checkout lacks a large enough indexed photo corpus, so PRD 5 acceptance no longer stalls at a missing file.

The active goal artifact gives the agent a durable north star for proactive suggestions and question reduction:

```bash
.venv/bin/post-relay goals init --db data/post_relay.sqlite \
  --title "Travel account north star" \
  --statement "Grow with saveable city-guide carousels." \
  --target-audience "Travelers planning city walks." \
  --pillar "city guides" \
  --pillar "photo essays" \
  --cadence "2-3 posts per week" \
  --metric "saves" \
  --metric "shares" \
  --strategy-note "Recommend one best next post with rationale." \
  --constraint "avoid places not pictured" \
  --reviewed-by YOUR_NAME
.venv/bin/post-relay goals show --db data/post_relay.sqlite
.venv/bin/post-relay goals agent-brief --db data/post_relay.sqlite
```

Early recommendation milestones should stay advisory and deterministic: rank candidate groups, explain why a set is promising, suggest post type/caption angle/schedule windows, and reduce unnecessary context questions by reusing the active goal and prior accepted context. They should not mutate posts, approvals, schedules, Discord state, R2 staging, or Meta state; read-only Meta collection remains behind explicit analytics `--execute` commands and recommendation commands should consume stored local snapshots by default. Schedule recommendations must show already scheduled posts before proposing a new slot and must not schedule automatically.

## Optional R2 staging

R2 staging is optional and exists to provide public HTTPS media URLs for selected publish assets. For the first friend/beta round, users should bring their own Cloudflare R2 bucket; see `docs/byo-r2-bucket-setup.md` for the exact Cloudflare UI path and Post Relay config.

The current implementation supports self-managed R2 credentials. Managed staging for friends/beta users is designed in `docs/plans/managed-r2-staging-design.md`, but that direction is paused for now while Post Relay focuses on smarter agent behavior and recommendation-engine foundations. Do not revive managed staging unless Andrew explicitly reactivates it; it must still avoid exposing raw shared R2 credentials to users.

Configure non-secret bucket settings in `config/photo_sources.yaml` and secrets in `.env`:

```bash
POST_RELAY_R2_ACCOUNT_ID=YOUR_CLOUDFLARE_ACCOUNT_ID
POST_RELAY_R2_ACCESS_KEY_ID=YOUR_R2_ACCESS_KEY_ID
POST_RELAY_R2_SECRET_ACCESS_KEY=YOUR_R2_SECRET_ACCESS_KEY
```

Plan before upload:

```bash
.venv/bin/post-relay doctor --config config/photo_sources.yaml --db data/post_relay.sqlite --env-file .env
.venv/bin/post-relay drafts r2-stage-plan --post-id 1 --config config/photo_sources.yaml --db data/post_relay.sqlite
.venv/bin/post-relay drafts r2-stage-upload --post-id 1 --config config/photo_sources.yaml --db data/post_relay.sqlite
```

With `r2_staging.enabled`, `post-relay doctor` now performs a no-network R2 readiness check: bucket, S3 endpoint URL, public base URL, required env values, and the common mistake of using the S3 API endpoint as the public object URL base.

Execute only after inspecting the dry-run output:

```bash
.venv/bin/post-relay drafts r2-stage-upload --post-id 1 --config config/photo_sources.yaml --db data/post_relay.sqlite --execute
```

Cleanup is recorded-object scoped:

```bash
.venv/bin/post-relay drafts r2-cleanup --post-id 1 --config config/photo_sources.yaml --db data/post_relay.sqlite
.venv/bin/post-relay drafts r2-cleanup --post-id 1 --config config/photo_sources.yaml --db data/post_relay.sqlite --execute --reason "publish complete"
```

## Optional Discord workflow

The local DM harness can be used without live Discord:

```bash
.venv/bin/post-relay dm intake --message "start a post about Kyoto night market" --discord-channel-id local-test --db data/post_relay.sqlite
.venv/bin/post-relay dm next-action --discord-channel-id local-test --db data/post_relay.sqlite
```

Live Discord DM sends require a private bot token and explicit live-capable commands. Keep bot credentials in `.env`. If `dm next-action` is started before any active goal exists, it returns a local `goal_onboarding` prompt that asks the user to fill in the goal statement, audience, content pillars, cadence, success metrics, strategy notes, and constraints before the agent recommends a first post. Local `dm next-action` now also embeds advisory recommendation context: candidate rankings before intake when no post is active, and caption-style advice for post-scoped planning. This is still a no-send planning surface; it prints "No proactive Discord send was performed." For agent-initiated suggestions, use the explicit local setup path before any send: `post-relay opportunities proactive-setup --opportunity-id N --discord-channel-id <dm-channel-id> --db data/post_relay.sqlite`, then inspect `opportunities dm-plan`, perform any separately authorized send, and only then run `opportunities mark-dm-sent`.

## Review and publish workflow

Common local commands:

```bash
.venv/bin/post-relay drafts media-edit --post-id 1 --lead 3 --keep 1,3,5 --post-type carousel --db data/post_relay.sqlite
.venv/bin/post-relay drafts artifacts render --post-id 1 --stage crop --config config/photo_sources.yaml --db data/post_relay.sqlite
.venv/bin/post-relay drafts crop-feedback --post-id 1 --shift 3:B2 --center 5 --tighten 6 --db data/post_relay.sqlite
.venv/bin/post-relay drafts guided-package-plan --post-id 1 --location "Seoul, South Korea" --story-angle "night market alleys" --mood cinematic --audience-hook "food and light" --engine llm --style "more vivid sensory detail" --env-file .env --db data/post_relay.sqlite
.venv/bin/post-relay drafts guided-package-accept --post-id 1 --caption-index 1 --location "Seoul, South Korea" --story-angle "night market alleys" --mood cinematic --audience-hook "food and light" --db data/post_relay.sqlite
.venv/bin/post-relay drafts caption-history --post-id 1 --db data/post_relay.sqlite
.venv/bin/post-relay analytics llm-cost-summary --db data/post_relay.sqlite
.venv/bin/post-relay analytics llm-benchmark-report --db data/post_relay.sqlite
.venv/bin/post-relay analytics llm-benchmark-report --benchmark-run-id llm-benchmark-1-abc12345 --db data/post_relay.sqlite
.venv/bin/post-relay analytics llm-benchmark-run --post-id 1 --repeats 3 --location "Seoul, South Korea" --story-angle "night market alleys" --mood cinematic --audience-hook "food and light" --env-file .env --json-out artifacts/llm-benchmark.json --db data/post_relay.sqlite
.venv/bin/post-relay analytics llm-benchmark-audit --post-id 1 --env-file .env --json-out artifacts/llm-benchmark.json --db data/post_relay.sqlite
.venv/bin/post-relay drafts location-candidates --post-id 1 --query "Seoul South Korea" --db data/post_relay.sqlite --env-file .env
.venv/bin/post-relay drafts location-tag-set --post-id 1 --page-id FACEBOOK_PAGE_ID --name "Seoul, Korea" --db data/post_relay.sqlite
# Or explicitly bypass the Instagram location tag when you intend to publish without one:
.venv/bin/post-relay drafts location-tag-skip --post-id 1 --reason "No reliable Meta Page match" --db data/post_relay.sqlite
.venv/bin/post-relay drafts final-preview-artifact render --post-id 1 --config config/photo_sources.yaml --db data/post_relay.sqlite
.venv/bin/post-relay drafts publish-exports render --post-id 1 --profile feed_portrait_3x4 --config config/photo_sources.yaml --db data/post_relay.sqlite
.venv/bin/post-relay drafts submit --post-id 1 --db data/post_relay.sqlite
.venv/bin/post-relay drafts approve --post-id 1 --approved-by YOUR_NAME --notes "Content approved" --db data/post_relay.sqlite
.venv/bin/post-relay drafts schedule --post-id 1 --scheduled-for "2026-05-05T09:30:00-07:00" --db data/post_relay.sqlite
.venv/bin/post-relay drafts approve-publish --post-id 1 --approved-by YOUR_NAME --notes "Final approval" --db data/post_relay.sqlite
```

If `POST_RELAY_ANTHROPIC_API_KEY`, `ANTHROPIC_API_KEY`, `POST_RELAY_ANTHROPIC_AUTH_TOKEN`, or `ANTHROPIC_AUTH_TOKEN` is present in `.env` or the environment, `drafts guided-package-plan --engine llm` generates three hook-first caption options plus rationale from the active goal and recent published caption voice examples, then records the audit trail locally. The default LLM path now uses `claude-haiku-4-5` for lower-latency caption generation; pass `--model sonnet` when you explicitly want the higher-capability Sonnet path instead. If the credential is missing or the API fails, Post Relay warns once and falls back to the existing rule-based caption path. `POST_RELAY_LLM_DAILY_USD_CAP` can refuse new LLM generations once the local daily spend threshold is exceeded.

`analytics llm-benchmark-run` now records a session-scoped benchmark run id in the caption-generation audit rows and prints AC1 (`<8s p95`) plus AC2 (`>70%` repeated-prompt cache hits after the first repeat) directly for that run. Repeated identical benchmark prompts now reuse the first successful local result, so AC2 no longer depends on provider-side prompt caching to be observable. Use `analytics llm-benchmark-report --benchmark-run-id ...` to revisit one captured run without blending it with older history.
`analytics llm-benchmark-audit` now writes a structured PASS/FAIL artifact even when live prerequisites are missing, so PRD 1 acceptance no longer stalls at a missing file when the checkout lacks Anthropic credentials or a valid draft id.

Final publish preview and scheduled publish preflight from staged R2 media:

```bash
.venv/bin/post-relay meta final-publish-preview --post-id 1 --from-staged-r2 --config config/photo_sources.yaml --db data/post_relay.sqlite
.venv/bin/post-relay meta publish-scheduled --post-id 1 --from-staged-r2 --config config/photo_sources.yaml --db data/post_relay.sqlite
```

Execute live Meta publish only when due and explicitly authorized:

```bash
.venv/bin/post-relay meta publish-scheduled --post-id 1 --from-staged-r2 --config config/photo_sources.yaml --db data/post_relay.sqlite --env-file .env --execute
```

Tunnel-backed staging avoids R2 entirely when `cloudflared` is installed locally:

```bash
.venv/bin/post-relay tunnel start --db data/post_relay.sqlite
.venv/bin/post-relay drafts r2-stage-plan --post-id 1 --from-tunnel --db data/post_relay.sqlite
.venv/bin/post-relay meta publish-scheduled --post-id 1 --from-tunnel --db data/post_relay.sqlite
.venv/bin/post-relay meta publish-scheduled --post-id 1 --from-tunnel --db data/post_relay.sqlite --env-file .env --execute
.venv/bin/post-relay tunnel stop --db data/post_relay.sqlite
```

The tunnel path serves short-lived signed URLs from a local FastAPI server and is mutually exclusive with `--from-staged-r2`. If `cloudflared` is unavailable, Post Relay prints `brew install cloudflared`. Set `POST_RELAY_TUNNEL_PROVIDER=ngrok` only if you have a local `ngrok` binary and authtoken configured.

## Safety model

- Never commit secrets or tokens.
- Never paste tokens into chat, logs, docs, tests, or PRs.
- Keep source media immutable.
- Default to local/no-network/dry-run commands where available.
- Use official Meta/Facebook Graph routes only for Instagram publishing.
- Do not use browser automation, password scraping, or unofficial posting methods.
- Require content approval before final publish approval.
- Invalidate approvals after material edits.
- Create Meta containers only from guarded execute paths.
- Treat freeform location text, alt text, rationale, collaborators, music, and story/reel-only metadata as local/review-only unless a later milestone validates official support.
- If a post has freeform location context, choose a reviewed Meta/Facebook Page `location_id` with `drafts location-tag-set` or explicitly bypass it with `drafts location-tag-skip`; Post Relay will warn in final previews and scheduled publish plans when no publishable location tag will be sent.

## Development

Run tests with:

```bash
.venv/bin/python -m pytest -q
```

Future agents should read `AGENTS.md` and `docs/plans/current-agent-roadmap.md` before changing product behavior. Andrew-specific instance facts and live-operation handoff details belong in agent/operations docs, not in generic onboarding instructions.
`tunnel smoke` now emits a stable smoke run id plus both the requested provider and the actual provider used by the session, so a captured AC6.1 artifact is more traceable and easier to audit later.
`tunnel smoke-audit` now writes a structured PASS/FAIL artifact even when the checkout lacks `cloudflared`, an eligible draft, or a runnable tunnel session.
`acceptance bootstrap-local --project-root .` now creates the non-secret local prerequisites automatically: `.env` from `.env.example`, `config/photo_sources.yaml` from the example config, `data/post_relay.sqlite`, and `artifacts/`.
`acceptance seed-local-evidence --project-root .` now creates deterministic local fixture media, photo rows, candidate groups, and runnable drafts so PRD 1/5/6/8 audits can target real local state instead of an empty checkout.
`acceptance prepare-external-evidence --project-root . --artifact-root artifacts --env-file .env` now writes the remaining PRD 11/12 attestation templates plus a monitor-export template into `artifacts/`, so the external-proof steps start from concrete files. Those generated attestation templates are placeholders only; they do not satisfy PRD 11 or PRD 12 until a human fills them in with real external/runtime evidence.
`acceptance next-steps --project-root . --artifact-root artifacts` now turns the remaining readiness and evidence gaps into a prioritized operator checklist instead of forcing manual synthesis across multiple reports.
For PRD 12 specifically, `acceptance readiness-status` now distinguishes “plugin bundle installed” from “local Lightroom Classic host detected”. A machine that only has the cloud-based `Adobe Lightroom.app` installed is not PRD 12 runtime-ready.
When that host prerequisite is missing, `acceptance next-steps` now suppresses the usual PRD 12 runtime-attestation commands and instead points to the host/platform requirement first.
The same suppression now applies to PRD 1 and PRD 8 when live Anthropic or Meta credentials are missing: the checklist reports the blocking prerequisite first instead of emitting benchmark/publish commands that cannot succeed yet.
For PRD 6, if `artifacts/tunnel-smoke.json` already shows a Cloudflare quick-tunnel hostname resolution failure, `acceptance next-steps` now calls that out directly and recommends either a network where `*.trycloudflare.com` resolves or an ngrok fallback if `POST_RELAY_NGROK_AUTHTOKEN` is available.
`acceptance evidence-status --artifact-root artifacts` now audits the structured evidence files for the remaining live/external PRD criteria instead of relying on ad hoc manual inspection.

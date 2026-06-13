# Post Relay PRD Acceptance Audit

**Scope:** Audit the current repo against `davey-PRDS.md` PRD 1–12 acceptance criteria using current local code, tests, and docs.

**Audit date:** 2026-05-28

## Summary

The repo is **not fully complete** against all PRD acceptance criteria yet.

Current best evidence says:

- **Locally proved:** PRDs **2, 3, 4, 5, 7, 9, 10**
- **Substantially implemented but only partially proved:** PRDs **1, 6, 8, 11, 12**

The biggest remaining work falls into two buckets:

1. **Code-side completion gaps** where the current implementation does not yet fully satisfy the written acceptance criteria.
2. **External-proof gaps** where the current local test harness cannot honestly prove a criterion that requires live infrastructure, real third-party behavior, performance benchmarking, or platform validation.

The repo now also includes a structured external-evidence audit path via `acceptance evidence-status`; see `/Users/daveyranda/Projects/post-relay/docs/plans/external-evidence-runbook.md:1`.

## Recommended next implementation order

Based on current evidence, the highest-value remaining order is:

1. **PRD 1** — real-provider evidence gaps for cache/timing behavior
2. **PRD 8** — reel live/runtime proof gaps
3. **PRD 6** — tunnel live/runtime proof gaps
4. **PRD 12** — cross-platform/plugin validation gaps
5. **PRD 11** — external production/security proof gaps that cannot be honestly closed locally

This order keeps local/code-side completion ahead of criteria that require real production evidence.

## Matrix

### PRD 1 — LLM-Powered Caption Generation

**Audit result:** **Partially proved**

**Current evidence**

- Caption-generation data model in `/Users/daveyranda/Projects/post-relay/src/post_relay/db.py:401`
- Request building, voice-example loading, prompt hashing, cache-control block, audit rows, latency capture, session-scoped benchmark run ids, AC1/AC2 status rendering, historical benchmark summaries, and repeated-run benchmark execution in `/Users/daveyranda/Projects/post-relay/src/post_relay/caption_generation.py:84`
- Guided-draft LLM integration, fallback, validation failure handling, and cap enforcement in `/Users/daveyranda/Projects/post-relay/src/post_relay/guided_draft.py:91`
- CLI entrypoints in `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:1527` and `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:3067`
- Local tests for voice loading, cache header injection, live-generator latency capture, session-filtered benchmark reporting, repeated-run benchmark execution, benchmark summaries/artifacts, fallback, validation rejection, acceptance linking, and cost cap in `/Users/daveyranda/Projects/post-relay/tests/test_llm_caption_generation.py:123`
- The current checkout now produces an explicit failing PRD 1 artifact at `artifacts/llm-benchmark.json`, recording the real local blocker: no usable live Anthropic API credential for a real provider-backed benchmark run; OAuth-style auth tokens are now supported in the code path but can still be rejected at the organization level

**Why not fully proved**

- AC1 requires a real typical-draft latency claim (`<8s p95`), not just mocked local success.
- AC2 requires real prompt-cache hit-rate evidence from provider responses across repeated runs.
- The repo can now execute, record, summarize, and export session-scoped latency/cache benchmark evidence locally, but it still lacks the real-provider benchmark artifact that proves those thresholds on a real machine/session.

### PRD 2 — Lightroom-Native Ingest

**Audit result:** **Locally proved**

**Current evidence**

- Catalog discovery, lock refusal, collection sync, and raw detection in `/Users/daveyranda/Projects/post-relay/src/post_relay/lightroom.py:19`
- Lightroom photo persistence and candidate exclusion via `processed_status='processed'` in `/Users/daveyranda/Projects/post-relay/src/post_relay/repository.py:477` and `/Users/daveyranda/Projects/post-relay/src/post_relay/repository.py:620`
- CLI commands in `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:819` and `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:945`
- Fixture-backed catalog tests for discovery, connect, idempotent sync, removal, lock refusal, folder-ingest compatibility, and DNG exclusion in `/Users/daveyranda/Projects/post-relay/tests/test_lightroom.py:17`

### PRD 3 — Inline Terminal Contact Sheets

**Audit result:** **Locally proved**

**Current evidence**

- Terminal capability detection and protocol rendering in `/Users/daveyranda/Projects/post-relay/src/post_relay/terminal_images.py:19`
- CLI integration paths documented in `/Users/daveyranda/Projects/post-relay/README.md:154`
- Tests for non-TTY refusal, env override, tmux warning, iTerm rendering, and SSH note in `/Users/daveyranda/Projects/post-relay/tests/test_terminal_images.py:34`

### PRD 4 — Local Web UI for Crop & Order

**Audit result:** **Locally proved**

**Current evidence**

- Local-only FastAPI review server, token checks, WebSocket refreshes, and 127.0.0.1 binding in `/Users/daveyranda/Projects/post-relay/src/post_relay/web_review.py:56`
- CLI launch/status/stop in `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:2877`
- Tests for session auth, reorder persistence, lead invalidation, crop persistence, websocket refresh, CLI session control, and auto-shutdown after disconnect in `/Users/daveyranda/Projects/post-relay/tests/test_web_review.py:32`

### PRD 5 — Vision-Based Candidate Scoring

**Audit result:** **Locally proved**

**Current evidence**

- Deterministic local quality scoring, model-specific embedding dispatch, setup-manifest validation, benchmark run ids, effective-device reporting, and benchmark-report generation in `/Users/daveyranda/Projects/post-relay/src/post_relay/vision.py:1`
- CLI setup/index/reindex/benchmark wiring with config-based model cache handling in `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:1265`
- Tests for quality ordering, idempotent reindex, explicit embedding stability, downloaded-weight SHA256 verification, model-specific `vit_b_32` dispatch, benchmark run/device reporting, setup-cache wiring, missing-asset refusal, duplicate detection, ranking rationale, read-only status/dedupe, and config-based disablement in `/Users/daveyranda/Projects/post-relay/tests/test_vision_scoring.py:24`
- The current checkout now produces an explicit passing PRD 5 artifact at `artifacts/vision-benchmark.json`, recording a 1,000-photo local benchmark run that satisfies AC5.2 in this environment

**Why locally proved**

- The seeded local corpus plus `vision benchmark-audit` now provide direct structured evidence for AC5.2 in the current checkout.

### PRD 6 — Self-Hosted Public URL Gateway

**Audit result:** **Partially proved**

**Current evidence**

- Tunnel session serving, signed URL expiry, smoke-evidence execution, stable smoke run ids, provider-traceable JSON artifacts, cloudflared parsing, ngrok fallback, video MIME serving, and scheduled publish path in `/Users/daveyranda/Projects/post-relay/src/post_relay/tunnel_staging.py:37`
- CLI entrypoints in `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:836`
- Tests for signed media expiry (`410`), video MIME responses, cloudflared URL parse, ngrok URL parse, missing-binary exit code, mutual exclusion, signed plan rendering, smoke artifact generation with run/provider metadata, and mocked due-publish cleanup in `/Users/daveyranda/Projects/post-relay/tests/test_tunnel_staging.py:35`
- The current checkout now produces an explicit failing PRD 6 artifact at `artifacts/tunnel-smoke.json`, recording the real local blocker: `cloudflared` is not installed on `PATH`

**Why not fully proved**

- AC6.1 still needs a real cloudflared launch artifact, but the repo now contains `tunnel smoke` plus JSON export with run/provider metadata to capture that evidence directly.
- AC6.2 requires successful live Meta publish through a tunneled URL.
- Current evidence is strong local/mocked coverage, not live-network proof.

### PRD 7 — Insights-Driven Recommendation Retraining

**Audit result:** **Locally proved**

**Current evidence**

- Weight computation, priors fallback, overrides, and recency decay in `/Users/daveyranda/Projects/post-relay/src/post_relay/recommendations.py:127`
- CLI commands in `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:638`
- Focused tests for known correlations, small-sample fallback, override persistence, recency decay, rationale output, and CLI behavior in `/Users/daveyranda/Projects/post-relay/tests/test_recommendation_retraining.py:20`

### PRD 8 — Reels / Video Support

**Audit result:** **Partially proved**

**Current evidence**

- Mixed media indexing, reel validation, tunnel/R2-backed URL resolution, thumbnail extraction, publish validation, and structured reel-validation artifact export in `/Users/daveyranda/Projects/post-relay/src/post_relay/publishing.py:109` and `/Users/daveyranda/Projects/post-relay/src/post_relay/media_previews.py:11`
- Tests for mixed photo/video candidate typing, invalid metadata rejection, 120-second dry-run refusal, thumbnail extraction, explicit 5-minute poll tolerance, tunnel-backed dry-run validation, dry-run JSON artifact export, and mocked publish execution in `/Users/daveyranda/Projects/post-relay/tests/test_reel_support.py:36`
- The current checkout now produces an explicit failing PRD 8 artifact at `artifacts/reel-validation.json`, recording the real local blocker: missing live Meta publish credentials (`POST_RELAY_USER_ACCESS_TOKEN` or `META_ACCESS_TOKEN`, plus `POST_RELAY_INSTAGRAM_ACCOUNT_ID` or `INSTAGRAM_ACCOUNT_ID`)

**Why not fully proved**

- AC8.3 requires a spec-compliant reel to publish successfully via tunnel or R2 with live behavior.
- Current tests now prove the 5-minute poll-tolerance path locally, and the repo can export a durable reel-validation artifact, but AC8.3 still needs a real live publish artifact via tunnel or R2.

### PRD 9 — Multi-Destination Publishing

**Audit result:** **Locally proved**

**Current evidence**

- Destination planning, concurrent execution, caption/media adaptation, and per-destination status rendering in `/Users/daveyranda/Projects/post-relay/src/post_relay/publish_destinations.py:222`
- CLI commands in `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:3072`
- Tests for destination persistence/defaults, Meta public-URL blocking, caption truncation, partial-success recording, explicit parallel execution, Bluesky 1 MB auto-resize, and mocked transport coverage for Meta/Threads/Bluesky/Mastodon in `/Users/daveyranda/Projects/post-relay/tests/test_publish_destinations.py:81`

### PRD 10 — Agent-Driven Autonomous Mode

**Audit result:** **Locally proved**

**Current evidence**

- Autonomous config, decision logging, digest, override, weekly caps, and kill-switch handling in `/Users/daveyranda/Projects/post-relay/src/post_relay/autonomous.py:28`
- CLI commands in `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:307`
- Tests for weekly cap enforcement, logged decisions, digest rendering, disable behavior, no-live-publish posture, LLM cap escalation, kill switch, and idempotent ticks in `/Users/daveyranda/Projects/post-relay/tests/test_autonomous_mode.py:97`

### PRD 11 — SaaS Productization

**Audit result:** **Partially proved**

**Current evidence**

- Detailed hosted-path audit in `/Users/daveyranda/Projects/post-relay/docs/plans/prd11-acceptance-audit.md:1`
- Structured operator artifact commands now exist for the remaining code-side PRD 11 proof surfaces: `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:1236` for KMS rotation evidence, `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:1417` for CloudWatch source discovery, `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:1494` for 30-day uptime/SLO evidence, and `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:1573` for tenant-isolation evidence
- The current checkout now produces explicit PRD 11 artifacts instead of just missing ones: `artifacts/hosted-kms-audit.json` now passes with a real KMS-backed round-trip, while `artifacts/hosted-pen-test.json` still fails because external tenant-isolation attestation is absent and `artifacts/hosted-uptime-summary.json` still fails because there are no real 30-day health observations yet

**Why not fully proved**

- Remaining blockers are explicitly documented there: a confirmed hosted uptime source plus real 30-day uptime evidence, and external tenant-isolation attestation.

### PRD 12 — Lightroom Plugin

**Audit result:** **Partially proved**

**Current evidence**

- Local daemon, API-key auth, handshake protocol validation, ingest sessions, plugin installer, and bundle validator in `/Users/daveyranda/Projects/post-relay/src/post_relay/daemon.py:1`, `/Users/daveyranda/Projects/post-relay/src/post_relay/lightroom_plugin.py:1`
- CLI commands in `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:1048`
- Tests for handshake auth, protocol mismatch refusal, ingest candidate creation, re-publish dedup, plugin validation, installer idempotency, API key stability, and daemon lifecycle in `/Users/daveyranda/Projects/post-relay/tests/test_daemon.py:19`
- Structured Adobe plugin validation artifact support now exists via `/Users/daveyranda/Projects/post-relay/src/post_relay/lightroom_plugin.py:1` and `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:1120`, and the current checkout can produce `artifacts/adobe-plugin-validation.json` locally with `basic_validation_passed = true`
- Structured Lightroom runtime audit artifacts now also exist via `/Users/daveyranda/Projects/post-relay/src/post_relay/lightroom_plugin.py:1` and `/Users/daveyranda/Projects/post-relay/src/post_relay/cli.py:1147`; on the current checkout the bundle is now installed and valid in both the default macOS Modules path and the Windows-style Modules path used by the audit, so both runtime artifacts are narrowed to the remaining runtime-attestation gap instead of a missing-install gap

**Why not fully proved**

- AC12.1 and AC12.4 still require real Lightroom UI/runtime validation across Lightroom Classic versions and platforms, which are not locally proved by this repo.
- AC12.5 now has a local structured bundle-validation artifact path, but the current suite still does not prove full Lightroom runtime behavior on macOS and Windows.

## Current conclusion

The repo is now best described as:

- **All major PRD tracks: substantially implemented**
- **Several PRDs: locally proved**
- **Several PRDs: still missing either code-side acceptance closure or external/live proof**

The next best engineering move is to keep closing the remaining **live/external proof gaps**, starting with PRDs 1, 8, and 6, before spending more time polishing areas that are already locally proved but externally unprovable from this environment.

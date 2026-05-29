# PRD 11 Acceptance Audit

**Scope:** Audit the current local codebase against `davey-PRDS.md` PRD 11 acceptance criteria.

**Audit date:** 2026-05-28

## Summary

PRD 11 is **not complete**.

The current repo now has strong local evidence for most code-side PRD 11 requirements:

- hosted signup/login/account auth
- hosted email-verification token flow with configurable workflow enforcement plus a local-safe/provider-backed delivery foundation
- hosted Meta OAuth start/callback foundation with state validation and account discovery
- hosted media storage abstraction with a managed-object-storage provider path and per-tenant object keys
- hosted external-KMS-style token envelopes that can wrap per-token root keys without locally loaded key material
- env-driven hosted runtime loading plus a launchable `post-relay hosted serve` entrypoint
- env-driven hosted AWS-KMS runtime wiring for external Meta-token envelope mode
- standalone hosted bootstrap/init command for DB and managed-storage foundation
- standalone hosted operator commands for readiness checks and direct worker execution
- standalone hosted long-running worker loop for out-of-process polling execution
- local-safe hosted smoke command that exercises signup→connect→upload→draft→queue→worker publish with a fake executor
- checked-in `Dockerfile.hosted` and `docker-compose.hosted.yml` deployment foundation for API, worker, Postgres, Redis, and MinIO
- cookie-backed hosted browser shell for signup, dashboard, uploads, draft creation, and draft workflow actions
- tenant-scoped Meta connection storage
- encrypted Meta tokens with DEK versioning, explicit keyring-provider support, and per-account rotation history
- tenant-scoped media uploads, drafts, approvals, operator-authenticated lease-based queue claiming with stale-claim recovery, optional external publish-queue broker wiring, worker execution, exports, and deletion
- optional bounded background worker runtime with wake-on-queue behavior and operator runtime visibility
- hosted Postgres schema export/apply helpers, database-target parsing, and hosted runtime connection wiring
- concrete Redis-style publish-queue bootstrap and S3-compatible hosted object-store bootstrap
- Stripe webhook handling for subscription lifecycle events
- tier-cap enforcement for storage, publish volume, and Meta connection count
- health/readiness/SLO-observation groundwork

The main remaining gaps are **not** “missing tests around existing code.” They are acceptance items that require production or external evidence which the local test harness cannot honestly prove:

- **AC11.5** real 30-day `99.5%` uptime evidence
- the broader production stack implied by PRD 11 dependencies and effort notes (real Redis/cache deployment evidence, production-grade hosted deployment beyond the current local-safe browser/API shell, and external-launch proof)

## Acceptance matrix

### AC11.1

**Requirement:** “A new user can sign up, connect IG, upload 10 photos, draft a carousel, publish — under 10 minutes.”

**Current evidence**

- Hosted browser-shell auth and draft-page coverage in `tests/test_hosted_api.py:76`
- Hosted end-to-end smoke coverage in `tests/test_hosted_api.py:1232`
- Hosted runtime endpoints and workflow state transitions in `src/post_relay/hosted_api.py:527`, `src/post_relay/hosted_api.py:749`, `src/post_relay/hosted_api.py:796`

**Audit result:** **Locally proved**

**Reasoning:** The repo contains a direct hosted smoke path that exercises signup, Meta connect, 10-photo upload, carousel draft creation, approval flow, queueing, and worker publish within a measured time budget.

### AC11.2

**Requirement:** “Meta tokens encrypted at rest with per-tenant DEK; KMS rotated quarterly.”

**Current evidence**

- Token envelope encryption/decryption in `src/post_relay/hosted_api.py:3687`
- Explicit keyring provider bootstrap and active-version sync in `src/post_relay/hosted_api.py:365`, `src/post_relay/hosted_api.py:2178`
- Active DEK version selection and per-account rotation in `src/post_relay/hosted_api.py:1909`, `src/post_relay/hosted_api.py:1980`
- Per-token provider/key-reference persistence on hosted Meta connections in `src/post_relay/hosted_api.py:2372` and `src/post_relay/db.py:553`
- Persisted token-envelope algorithm metadata plus optional libsodium-style envelope support in `src/post_relay/hosted_api.py:4451` and `src/post_relay/db.py:553`
- DEK version / rotation tables in `src/post_relay/db.py:666`
- Quarterly compliance evaluation in `src/post_relay/hosted_api.py:2221`
- Rotation/provider tests in `tests/test_hosted_api.py:288`, `tests/test_hosted_api.py:531`, `tests/test_hosted_api.py:574`

**Audit result:** **Partially proved**

**Reasoning:** The current code now proves encrypted-at-rest tokens, per-account DEK version tracking, quarterly-rotation compliance status, and explicit per-version key material loaded through a hosted keyring provider instead of requiring every DEK version to be derived from a single local secret. It still does **not** prove a real external KMS-backed implementation with cloud-managed rotation policy and operational controls. So the code-side foundation is stronger, but the PRD wording still demands production KMS proof that this local harness cannot supply.

### AC11.3

**Requirement:** “Tenant isolation: pen-test confirms no cross-tenant data leakage.”

**Current evidence**

- Cross-tenant asset/draft protections in `tests/test_hosted_api.py:523`, `tests/test_hosted_api.py:722`
- Cross-tenant draft mutation 404 matrix in `tests/test_hosted_api.py:1440`
- Cross-tenant runtime/security isolation in `tests/test_hosted_api.py:1340`
- Tenant-scoped query helpers throughout `src/post_relay/hosted_api.py`

**Audit result:** **Partially proved**

**Reasoning:** The local suite now covers tenant isolation across read, list, runtime, security, and draft-mutation paths, including consistent `404` behavior when a second tenant targets another tenant’s draft. That is strong code-side evidence against ordinary cross-tenant leakage. It still does **not** equal an actual penetration test. So the code-side isolation story is stronger, but the PRD wording still demands external/security-review evidence.

### AC11.4

**Requirement:** “Stripe webhooks handle subscription start/cancel/payment-failed.”

**Current evidence**

- Webhook route in `src/post_relay/hosted_api.py:916`
- Billing handlers in `src/post_relay/hosted_api.py:2986`
- Tests in `tests/test_hosted_api.py:1748`, `tests/test_hosted_api.py:1787`

**Audit result:** **Locally proved**

### AC11.5

**Requirement:** “99.5% uptime SLO over 30 days post-launch.”

**Current evidence**

- Liveness/readiness endpoints in `src/post_relay/hosted_api.py:354`
- Recorded health observations and rolling summary in `src/post_relay/hosted_api.py:961`, `src/post_relay/hosted_api.py:1022`
- SLO-window tests in `tests/test_hosted_api.py:82`, `tests/test_hosted_api.py:108`, `tests/test_hosted_api.py:131`

**Audit result:** **Not proved**

**Reasoning:** The repo now has the instrumentation groundwork to observe uptime and summarize a 30-day window, but there is no real 30-day production run evidence in this workspace.

### AC11.6

**Requirement:** “Per-tier caps enforced; over-quota requests refused with upgrade prompt.”

**Current evidence**

- Storage cap enforcement in `src/post_relay/hosted_api.py:1763`
- Publish cap enforcement in `src/post_relay/hosted_api.py:3077`
- Meta connection cap enforcement in `src/post_relay/hosted_api.py:3102`
- Tests in `tests/test_hosted_api.py:214`, `tests/test_hosted_api.py:288`, `tests/test_hosted_api.py:1626`

**Audit result:** **Locally proved**

## Edge-case matrix

### Token revocation

**Current evidence**

- Worker failure marks Meta connection `reauth_required` in `src/post_relay/hosted_api.py:2477`
- Covered by `tests/test_hosted_api.py:1517`

**Audit result:** **Locally proved**

### Payment failure grace period

**Current evidence**

- Billing reconciliation in `src/post_relay/hosted_api.py:1280`
- Covered by `tests/test_hosted_api.py:1828`

**Audit result:** **Locally proved**

### Storage quota exceeded

**Current evidence**

- Upload quota checks in `src/post_relay/hosted_api.py:1763`
- Covered indirectly through cap tests and account-me usage surfaces

**Audit result:** **Locally proved**

### Tenant data export

**Current evidence**

- Export route in `src/post_relay/hosted_api.py:906`
- Export assembly in `src/post_relay/hosted_api.py:1418`
- Covered by `tests/test_hosted_api.py:1936`

**Audit result:** **Locally proved**

### Tenant deletion

**Current evidence**

- Delete route in `src/post_relay/hosted_api.py:911`
- Purge logic in `src/post_relay/hosted_api.py:1574`
- Covered by `tests/test_hosted_api.py:1973`

**Audit result:** **Locally proved**

## Remaining blockers to calling PRD 11 complete

These are the current blockers to an honest completion claim:

1. **AC11.5 external proof gap**
   - The repo now records uptime observations and summarizes SLO windows.
   - It still does not contain real post-launch 30-day availability evidence.

2. **AC11.2 production KMS gap**
   - The repo now tracks DEK versions, explicit keyring-backed active versions, rotations, and quarterly compliance.
   - It still does not prove an external KMS-managed deployment with real cloud rotation controls.

3. **AC11.3 external pen-test gap**
   - Local multi-tenant negative tests are strong and now include explicit cross-tenant mutation denial coverage.
   - They do not replace the explicit “pen-test confirms” wording in the PRD.

## Current conclusion

The current repo is best described as:

- **PRD 11 local-safe hosted foundation: substantially implemented**
- **PRD 11 acceptance criteria: partially proved**
- **PRD 11 full completion claim: not yet supportable**

Any future claim that PRD 11 is “done” should first update this audit with real evidence for:

- a 30-day uptime window
- external pen-test results
- production-grade key-management proof if the PRD wording remains KMS-oriented

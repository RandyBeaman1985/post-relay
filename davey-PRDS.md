# Post Relay — 12 Improvement PRDs (Detailed)

**Author:** Davey Randa
**Date:** 2026-05-27
**Status:** Detailed PRDs with gap analysis. Each PRD is buildable on its own; cross-dependencies are mapped at the bottom.

---

## How to read this doc

Each PRD has the same structure:

1. **Goal** — 1–2 sentences
2. **Scope / Non-Goals** — sharpened
3. **User Flows** — concrete step-by-step
4. **User Stories** — voiced from real personas
5. **Detailed Features** — sub-bulleted
6. **Data Model** — concrete schema additions
7. **CLI / API Contracts** — exact command shapes
8. **Configuration** — env vars and config keys
9. **Dependencies** — Python packages + system deps + external services
10. **Acceptance Criteria** — testable
11. **Edge Cases & Error Handling**
12. **Open Questions / Gaps** — ⚠️ decisions needed before build
13. **Risks** — what could go wrong
14. **Effort** — estimate with justification

The **Cross-PRD Dependency Map** and **Decision Queue** at the end pull together the questions you should answer before committing to a build order.

## Shared invariants

These apply to **every** PRD. Don't restate them per PRD; assume they hold.

- Source media is never mutated, moved, or deleted.
- Double approval (content → publish) is required before any live Meta call.
- Material edits invalidate prior approvals.
- Use official Meta/Instagram Graph routes only; no browser automation.
- No secrets in logs, commits, docs, or chat output.
- Local-first defaults; explicit `--execute` for network side effects.
- All new code follows the existing milestone branch / PR / TDD process in `docs/plans/current-agent-roadmap.md`.
- All new tables added through `db.py` migrations; existing tables only get additive column changes.

---

## Cross-cutting concerns (apply to multiple PRDs)

Before you commit to specific PRDs, decide on these once:

### C1. LLM provider strategy
- Single-provider (Anthropic only)? Multi-provider with abstraction? Affects PRDs 1, 10.
- Default model tier (Sonnet for speed, Opus for quality)?
- Monthly cost ceiling?

### C2. External tool installation expectations
- Are users expected to have `ffmpeg`, `cloudflared`, vision model weights, etc., pre-installed? Or does Post Relay auto-install via `brew`/`pip`/download-on-first-use? Affects PRDs 5, 6, 8.

### C3. Multi-tenancy intent
- Is the product becoming SaaS (PRD 11), staying personal, or living somewhere in between (e.g., "self-hosted multi-user")? This shapes auth/storage decisions in PRDs 4, 6, 11.

### C4. Lightroom integration philosophy
- Catalog reader (PRD 2) and Plugin (PRD 12) are alternative interaction models, not mutually exclusive. Decide whether to build one, the other, or both.

### C5. Vision/AI scope creep
- PRD 5 (vision scoring) is "advisory only" per Andy's current design. Are we keeping that constraint, or are we OK letting vision *gate* candidates (e.g., auto-exclude blurry shots)? Affects PRDs 5, 10.

---

# PRD 1: LLM-Powered Caption Generation

## Goal
Replace the rule-based hook/caption generator in `guided_draft.py` with Claude-written caption options that match the user's voice, while preserving the existing approval, invalidation, and capability-matrix safety model.

## Scope
- Generate **3 hook-first caption options + 1 rationale** per draft.
- Use Anthropic SDK with **prompt caching** for the few-shot block.
- Read user voice from `published_post_snapshots` (last N approved captions).
- Respect the active goal artifact (`user_goals.py`) — pillars, audience, cadence.
- Output flows through existing `drafts guided-package-plan` → `drafts guided-package-accept` lifecycle.
- Fallback to rule-based generator when API key missing or API call fails.

## Non-Goals
- Auto-approving generated captions (still requires explicit `guided-package-accept`).
- LLM-generated hashtags in v1 (keep rule-based; hashtag risk is different).
- LLM use during indexing/ranking (only at draft time to control cost).
- Streaming output (one synchronous response per generation).
- Fine-tuning a custom model on user voice.

## User Flows

**Happy path:**
1. User runs `drafts guided-package-plan --engine llm --post-id 5 --location "Kyoto" --story-angle "night market alleys"`.
2. CLI reads draft media descriptors, accepted location/story/mood/hook fields, active goal pillars, and last 10 approved captions.
3. CLI builds prompt: system prompt (style guide derived from goal) + cached few-shot block (last 10 captions) + user prompt (this draft's specifics).
4. Anthropic API returns 3 captions + rationale in <8s.
5. CLI displays options, writes audit row to `caption_generations`.
6. User runs `drafts guided-package-accept --post-id 5 --caption-index 2`.
7. Selected caption persisted via existing accept flow; `caption_generations.acceptance_id` linked.

**Fallback path:**
1. User runs the same command with no `POST_RELAY_ANTHROPIC_API_KEY` in env.
2. CLI prints `LLM engine unavailable: ANTHROPIC API key missing. Falling back to rule-based generator.`
3. Rule-based generator runs as today; no behavior change for existing users.

**Error path:**
1. API key present but call fails (rate limit, network, timeout).
2. CLI prints sanitized error + falls back to rule-based with a warning.
3. Audit row written with `status='api_error'` and sanitized error code.

## User Stories
- As Davey, I want captions that sound like *me*, generated from my approved history, so I don't have to write from scratch.
- As a careful publisher, I want all LLM outputs to flow through the same approval gates so nothing autoposts.
- As a cost-conscious user, I want to see token usage and cost-per-generation in the audit log.
- As a multi-style user, I want to override the style (e.g., "more playful") via a CLI flag.

## Detailed Features
- **Engine selection**: `--engine rule_based | llm` (default = `llm` if API key set, else `rule_based`).
- **Model selection**: `--model sonnet | opus | haiku` (default sonnet-4-6).
- **Voice few-shot**: last 10 approved captions from `published_post_snapshots`, ordered by `published_at` desc, deduplicated.
- **Prompt caching**: few-shot block tagged with `cache_control: {type: "ephemeral"}` so identical few-shots across drafts hit the cache.
- **Style override**: `--style "more playful and witty"` appends to system prompt.
- **Length target**: `--max-chars 300` enforced before display.
- **Output validation**: rejects any option containing banned strings (URLs, @mentions outside of known collaborators, hashtags inside caption body).
- **Audit log**: every generation writes a row to `caption_generations` with model, tokens, cost, latency, prompt hash.
- **Idempotent re-runs**: same draft + same inputs + same model = same prompt hash, surfaced for "regenerate (cached)" vs "regenerate fresh".
- **Cost cap (optional)**: `POST_RELAY_LLM_DAILY_USD_CAP=5.00` — refuses generation when daily spend exceeded.

## Data Model

New table `caption_generations`:
```sql
CREATE TABLE caption_generations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  post_id INTEGER NOT NULL REFERENCES drafts(id),
  generated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  model TEXT NOT NULL,
  prompt_hash TEXT NOT NULL,
  input_tokens INTEGER NOT NULL,
  output_tokens INTEGER NOT NULL,
  cached_input_tokens INTEGER NOT NULL DEFAULT 0,
  latency_ms INTEGER NOT NULL,
  cost_usd REAL NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('success', 'api_error', 'validation_failed', 'cost_capped')),
  error_message TEXT,
  rationale TEXT,
  option_1 TEXT,
  option_2 TEXT,
  option_3 TEXT,
  selected_option INTEGER,
  acceptance_id INTEGER REFERENCES guided_package_acceptances(id)
);
CREATE INDEX idx_caption_gen_post ON caption_generations(post_id);
CREATE INDEX idx_caption_gen_hash ON caption_generations(prompt_hash);
```

## CLI / API Contracts

```bash
# Generate with LLM
.venv/bin/post-relay drafts guided-package-plan \
  --post-id 5 \
  --engine llm \
  --model sonnet \
  --style "more vivid sensory details" \
  --max-chars 280 \
  --db data/post_relay.sqlite

# Show audit log for a draft
.venv/bin/post-relay drafts caption-history --post-id 5 --db data/post_relay.sqlite

# Daily cost summary
.venv/bin/post-relay analytics llm-cost-summary --db data/post_relay.sqlite
```

## Configuration

New `.env` keys:
```
POST_RELAY_ANTHROPIC_API_KEY=sk-ant-...
POST_RELAY_LLM_DEFAULT_MODEL=claude-sonnet-4-6
POST_RELAY_LLM_DAILY_USD_CAP=5.00
POST_RELAY_LLM_TIMEOUT_SECONDS=15
```

## Dependencies
- `anthropic>=0.40.0` (Python SDK)
- No new system deps

## Acceptance Criteria
- AC1: `drafts guided-package-plan --engine llm --post-id N` returns 3 distinct hook-first options + rationale in <8s p95 for a typical draft (10 photos, 10-shot voice few-shot).
- AC2: Prompt cache hit rate >70% across the 2nd+ generation per session (verify via API response cached_input_tokens field).
- AC3: No caption is written to a draft without explicit `drafts guided-package-accept`.
- AC4: With no API key set, the `--engine llm` flag silently falls back to rule-based with a one-line warning.
- AC5: API error during generation falls back to rule-based and writes an `api_error` audit row.
- AC6: Daily cost cap, when set, refuses generation and exits with code 3 once exceeded.
- AC7: Caption options containing URLs, @-mentions, or in-body hashtags are filtered before display.
- AC8: Full pytest suite green; new tests cover: voice few-shot loading, cache header injection, fallback paths, validator rejections, cost cap, audit row.

## Edge Cases & Error Handling
- **No approved captions yet**: skip few-shot block, use system-only prompt with goal pillars. Note in rationale: "voice few-shot unavailable; generating from style guide only."
- **All approved captions are identical**: dedupe in few-shot loader; if <2 unique, treat as no-voice case.
- **API returns malformed JSON**: retry once with `response_format` hint, then fall back.
- **Generated caption exceeds Meta's 2200-char limit**: truncate at sentence boundary + ellipsis, warn.
- **Network down**: timeout per `POST_RELAY_LLM_TIMEOUT_SECONDS`, fall back to rule-based.
- **Cost cap hit mid-day**: print remaining cap and time-until-reset; subsequent calls refused.

## Open Questions / Gaps ⚠️
- **G1.1**: Do we have enough approved captions to use as voice few-shot? Andy has 200+ IG posts but only some via Post Relay. For Davey, this starts at zero — bootstrap question.
- **G1.2**: Should `--style` overrides be saved per-user as defaults? Or always one-off?
- **G1.3**: How do we handle multi-language captions? Detect or require user to set locale?
- **G1.4**: Temperature exposure — keep hidden (default 0.7), or expose `--temperature`?
- **G1.5**: Should we offer a "regenerate option 2 only" command, or always all 3?
- **G1.6**: What's the cost-vs-quality tradeoff for the default model? Sonnet 4.6 likely fine; Opus 4.7 for premium accounts.
- **G1.7**: Hashtag generation is rule-based now, but should it move to LLM in v2? (Risk: shadowbans from bad hashtags.)
- **G1.8**: Does the user's location data influence caption tone (e.g., "vacation mood" vs "business travel")? Likely yes; how to encode?

## Risks
- **R1.1**: Cost overrun if no cap set + bug causes loop. Mitigation: default cap on first run.
- **R1.2**: Voice drift — generated captions slowly drift from user's actual style as users accept more LLM-generated ones, creating a feedback loop. Mitigation: prefer user-edited (not just accepted) captions in few-shot.
- **R1.3**: Anthropic API outage breaks workflow. Mitigation: fallback ensures workflow doesn't block.
- **R1.4**: Prompt cache invalidation when few-shot changes (any new approved post). Cost rises. Mitigation: bucket few-shot updates weekly.

## Effort
**1–2 days** for a working version with prompt caching, audit, fallback, and tests. Justified by: SDK is well-documented (claude-api skill exists), DB migration is small, existing `guided_draft.py` provides the integration point.

---

# PRD 2: Lightroom-Native Ingest

## Goal
Read photos directly from a Lightroom Classic catalog's Smart Collection (or regular Collection) instead of requiring the user to manually export to a watched folder.

## Scope
- Lightroom Classic on macOS + Windows (single Python module works on both).
- Read-only access to the `.lrcat` SQLite file.
- Support Smart Collections (dynamic) and regular Collections (manual list).
- Resolve LR's internal image IDs to absolute file paths on disk.
- Respect Lightroom's write lock; refuse to read while LR holds the catalog open.
- One named Collection per Post Relay setup (configurable).

## Non-Goals
- Writing to the catalog (no rating/flag changes back to LR).
- Lightroom CC (cloud-only) support.
- Capture One, DxO, Bridge, Apple Photos integration.
- Importing LR's develop settings (we use the exported pixel data only).
- Supporting virtual copies in v1 (skip them).
- Following stacks beyond the top photo in v1.

## User Flows

**Connect a catalog:**
1. User runs `post-relay lightroom catalogs list` — auto-detects catalogs in `~/Pictures/Lightroom/` and `~/Documents/Lightroom/`, prints paths.
2. User runs `post-relay lightroom connect --catalog ~/Pictures/Lightroom/Main.lrcat --collection "IG-Queue"`.
3. CLI verifies catalog exists, opens read-only, lists collections, confirms "IG-Queue" exists.
4. Connection persisted in `lightroom_connections` table.

**Sync (manual):**
1. User runs `post-relay lightroom sync`.
2. CLI checks for `Main.lrcat.lock` — if present, exits with "Lightroom is open; close it or use auto-sync mode (PRD 12 plugin)."
3. CLI opens catalog read-only, queries collection contents.
4. For each photo: resolve `Adobe_images.id_local` → `AgLibraryFile` → absolute path.
5. Photo is indexed via existing `indexer.py` flow, tagged with LR catalog ID + collection ID.
6. Candidates auto-built per existing logic.

**Sync (auto, optional):**
1. User runs `post-relay lightroom watch --interval 60`.
2. Daemon polls catalog every 60s when LR is closed.
3. When changes detected (new photos in collection, removed photos), update local index.

## User Stories
- As a Lightroom user, I want to flag a photo in LR and have it appear in Post Relay automatically without exporting.
- As a power user, I want to pick which Smart Collection feeds Post Relay so I can keep edits in LR's native flow.
- As a safety-conscious user, I want Post Relay to refuse to read the catalog while LR has it locked.
- As a multi-catalog user, I want to connect multiple catalogs (e.g., 2025 catalog + 2026 catalog).

## Detailed Features
- **Catalog auto-detect**: scan common LR locations (`~/Pictures/Lightroom/`, `~/Documents/Lightroom/`, `~/Lightroom/`), find `*.lrcat` files.
- **Schema version check**: read `Adobe_variablesTable.value` for `lastInputCatalogVersion`; reject if outside tested range (LR 11–14 supported).
- **Lock detection**: check for `*.lrcat.lock` file presence AND attempt SQLite write-mode open (which fails immediately if locked) — both signals required for "definitely safe to read."
- **Collection query**: join `AgLibraryCollection` + `AgLibraryCollectionImage` + `Adobe_images` + `AgLibraryFile` + `AgLibraryFolder` for absolute path resolution.
- **Smart Collection support**: Smart Collections are queries; we read the materialized membership table (`AgLibraryCollectionImage`).
- **DNG handling**: index but flag `needs_export: true`; can't send raw DNG to Meta — user must export to JPEG via LR first OR (later) we use Pillow/imageio to convert.
- **Virtual copy / snapshot handling**: skip with warning.
- **Stack handling**: only the top of stack is included.
- **Removed-from-collection detection**: sync diff marks candidates as `lr_removed=true` (not deleted, just flagged).
- **Multiple catalog support**: each `lightroom_connections` row is a (catalog_path, collection_name) pair.

## Data Model

New table:
```sql
CREATE TABLE lightroom_connections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  catalog_path TEXT NOT NULL,
  catalog_schema_version TEXT,
  collection_name TEXT NOT NULL,
  collection_id_local INTEGER,
  connected_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_sync_at DATETIME,
  status TEXT NOT NULL CHECK (status IN ('active', 'paused', 'disconnected')),
  UNIQUE (catalog_path, collection_name)
);
```

New columns on `indexed_photos`:
```sql
ALTER TABLE indexed_photos ADD COLUMN lightroom_connection_id INTEGER REFERENCES lightroom_connections(id);
ALTER TABLE indexed_photos ADD COLUMN lightroom_image_id_local INTEGER;
ALTER TABLE indexed_photos ADD COLUMN lightroom_last_seen_at DATETIME;
ALTER TABLE indexed_photos ADD COLUMN lr_removed BOOLEAN NOT NULL DEFAULT 0;
```

## CLI / API Contracts

```bash
# Discover catalogs
.venv/bin/post-relay lightroom catalogs list

# Connect
.venv/bin/post-relay lightroom connect \
  --catalog ~/Pictures/Lightroom/Main.lrcat \
  --collection "IG-Queue" \
  --db data/post_relay.sqlite

# Sync once
.venv/bin/post-relay lightroom sync --db data/post_relay.sqlite

# Watch (background daemon)
.venv/bin/post-relay lightroom watch --interval 60 --db data/post_relay.sqlite

# Show status
.venv/bin/post-relay lightroom status --db data/post_relay.sqlite

# Disconnect
.venv/bin/post-relay lightroom disconnect --connection-id 1 --db data/post_relay.sqlite
```

## Configuration

`config/photo_sources.yaml` additions:
```yaml
lightroom:
  default_catalog: ~/Pictures/Lightroom/Main.lrcat
  default_collection: "IG-Queue"
  watch_interval_seconds: 60
  allow_locked_catalog_read: false  # safety: refuse when LR is open
```

## Dependencies
- `sqlite3` (stdlib, already used)
- No new external deps
- System: Lightroom Classic 11.0+ installed (only for users who want this; not a hard dep)

## Acceptance Criteria
- AC2.1: `lightroom catalogs list` finds catalogs in common locations and prints absolute paths.
- AC2.2: `lightroom connect` against a fresh catalog with one collection of 10 photos creates `lightroom_connections` row and 10 indexed photos.
- AC2.3: Running `lightroom sync` again is idempotent — no duplicate photos, no duplicate candidates.
- AC2.4: Removing a photo from the LR Collection and re-syncing sets `lr_removed=true` on the corresponding `indexed_photos` row.
- AC2.5: With LR open holding the catalog lock, `lightroom sync` exits with code 2 and a clear message; no partial reads.
- AC2.6: Existing folder-based ingest still works unchanged.
- AC2.7: Tests use a committed small fixture `.lrcat` file (build one for tests).
- AC2.8: DNG-only photos are indexed with `media_type='raw'` and `needs_export=true`, excluded from candidates.

## Edge Cases & Error Handling
- **Catalog moved/deleted**: `lightroom_connections.status='disconnected'`; sync exits with clear message.
- **Schema version unsupported**: warn, refuse to sync, prompt user to file an issue with schema version.
- **Multiple catalogs with same name**: support, use absolute path for disambiguation.
- **Collection renamed in LR**: detect by `collection_id_local` match, auto-update name.
- **Photo deleted in LR but still in collection**: defensive — file path may not exist; mark `file_missing=true`.
- **WAL mode interactions**: LR uses WAL; we open read-only with `PRAGMA query_only=ON`.
- **Network/external drive paths**: LR allows external volumes; sync respects mount state.

## Open Questions / Gaps ⚠️
- **G2.1**: Lightroom Classic schema varies across versions (LR 11–14 minor differences). Which versions do we test? Need access to multiple LR versions or a community-sourced schema diff.
- **G2.2**: Adobe's stance on third-party catalog reading. It's just SQLite — users own their data — but worth confirming no ToS issue.
- **G2.3**: Should we support reading LR's *Develop* settings (crop, exposure) to derive a pre-cropped preview? Significant scope creep — defer to v2.
- **G2.4**: What if user has both folder source AND LR source — same physical photo shows up twice. Dedup by file path hash; document behavior.
- **G2.5**: Smart Collection rules can be complex. Do we just read membership (simpler) or evaluate rules ourselves (more accurate when LR isn't open)? Recommend: membership only, accept staleness.
- **G2.6**: How does this interact with PRD 12 (Lightroom plugin)? Plugin pushes; this pulls. Are these two modes complementary or duplicative?
- **G2.7**: Adobe's catalog schema is undocumented officially — what's our remediation if Adobe changes it in LR 15+?

## Risks
- **R2.1**: LR schema change breaks parser. Mitigation: schema version check + tested ranges.
- **R2.2**: User runs sync while LR is open in WAL mode + we miss the lock check → corrupted read. Mitigation: belt-and-suspenders lock detection.
- **R2.3**: Path resolution fails for external volumes that aren't mounted. Mitigation: clear error, skip photo, don't crash.

## Effort
**2–3 days** for connect/sync/lock detection/tests. Watch mode adds ~1 day. Total: **~3–4 days.**

---

# PRD 3: Inline Terminal Contact Sheets

## Goal
Render contact sheets, thumbnails, and selection previews directly in the terminal (iTerm2 / kitty / Ghostty / WezTerm image protocols) instead of writing PNGs to disk and requiring the user to open Finder.

## Scope
- Detect terminal image-protocol support at runtime.
- Render inline for: `drafts artifacts render`, `drafts media-plan`, `drafts discord-selection-preview`, `drafts final-preview-artifact render`.
- Fallback to file-path printing (current behavior) when unsupported.
- Honor `POST_RELAY_NO_INLINE=1` escape hatch.
- Honor `--no-inline` flag on relevant commands.

## Non-Goals
- ASCII art / sixel rendering (low quality, low value).
- Replacing the contact-sheet PNG generation (keep PNGs for Discord delivery and external review).
- Tmux passthrough configuration help (document, don't implement).
- VS Code terminal image support (none available — fallback path is fine).

## User Flows

**Inline (supported terminal):**
1. User runs `drafts artifacts render --post-id 1 --stage select` in iTerm2.
2. CLI generates PNG (existing behavior).
3. CLI detects iTerm2 via `TERM_PROGRAM=iTerm.app`.
4. CLI reads PNG, base64-encodes, emits OSC 1337 escape sequence.
5. Image appears inline in the terminal scrollback; file path also printed.

**Fallback (no support):**
1. User runs same command in `bash` inside Docker.
2. CLI generates PNG.
3. CLI detects no supported protocol.
4. CLI prints file path only — existing behavior preserved.

**Forced fallback:**
1. User runs `POST_RELAY_NO_INLINE=1 drafts artifacts render ...` or adds `--no-inline`.
2. CLI skips inline rendering even in supported terminal.

## User Stories
- As a reviewer in iTerm2, I want to see my contact sheet in the terminal so I don't have to switch to Finder.
- As a scripted/CI user, I want inline rendering to disable automatically when no TTY is attached.
- As a tmux user, I want a clear note about tmux passthrough requirements when my terminal supports inline but tmux is in the way.

## Detailed Features
- **Detection module** `src/post_relay/terminal_images.py`:
  - Check `os.isatty(1)` first — if false, never render inline.
  - Check `POST_RELAY_NO_INLINE` env var.
  - Check `TERM_PROGRAM` env var (iTerm2 = `iTerm.app`, Ghostty = `ghostty`).
  - Check `KITTY_WINDOW_ID` env var (kitty).
  - Check `WEZTERM_PANE` env var (WezTerm).
  - Optional: terminal capability probe via `\033[c` device-attributes query (skip for v1).
- **iTerm2 protocol**: OSC 1337 with base64 PNG payload, inline mode.
- **kitty/Ghostty protocol**: APC graphics protocol with chunked transmission.
- **WezTerm protocol**: iTerm2-compatible OSC 1337.
- **Image sizing**: downscale to max 1024px width before encoding to keep terminal happy.
- **Tmux detection**: if `TMUX` env var set, prepend the `DCS ptty p` escape wrapper OR warn user to enable `set -g allow-passthrough on`.
- **SSH detection**: `SSH_CONNECTION` env var present → still try inline but warn that latency may be high.

## Data Model
None. This is purely a rendering layer.

## CLI / API Contracts

```bash
# Default behavior: inline if supported
.venv/bin/post-relay drafts artifacts render --post-id 1 --stage select

# Force off
.venv/bin/post-relay drafts artifacts render --post-id 1 --stage select --no-inline

# Env var off
POST_RELAY_NO_INLINE=1 .venv/bin/post-relay drafts artifacts render --post-id 1 --stage select
```

## Configuration
Env var: `POST_RELAY_NO_INLINE=1`

## Dependencies
- No new packages. Pillow already used for image generation; base64 is stdlib.

## Acceptance Criteria
- AC3.1: In iTerm2, running `drafts artifacts render --post-id 1 --stage select` displays the contact sheet inline AND prints the file path.
- AC3.2: In a non-graphical bash session (no TTY), the same command prints file path only with no escape sequences.
- AC3.3: `POST_RELAY_NO_INLINE=1` disables inline everywhere it's used.
- AC3.4: `--no-inline` flag overrides env detection for that command.
- AC3.5: Tmux detection prints a one-line warning when tmux is detected without passthrough configured.
- AC3.6: Tests cover: TTY-absent, env-var override, supported-terminal detection (mocked env vars).

## Edge Cases & Error Handling
- **Massive image (e.g., 50MB PNG)**: downscale before encoding; if downscale fails, fall back to file path.
- **Tmux without passthrough**: image data spews garbage characters → detect tmux, refuse inline unless passthrough confirmed.
- **SSH session**: works, but high-latency; print warning.
- **Pipe redirect (`| less`)**: not a TTY, fall back automatically.

## Open Questions / Gaps ⚠️
- **G3.1**: Should we expose explicit `--image-protocol iterm|kitty|none`? Useful for testing, but bloats UI.
- **G3.2**: Tmux passthrough config is non-trivial — do we document or auto-configure? Recommend: document only.
- **G3.3**: Some terminals (Alacritty) have no image protocol at all — they're popular dev terminals. Should we render text-mode "[image: contact-sheet-1.png]" prominently?
- **G3.4**: Image size limit for inline: iTerm2 is generous, kitty has chunk limits. Test against ~5MB contact sheets.
- **G3.5**: Color profile handling for inline display — display profile vs sRGB. Probably ignore for v1.

## Risks
- **R3.1**: A bad escape sequence in an unsupported terminal could mess up the user's display (need newline reset). Mitigation: only emit when protocol confirmed.
- **R3.2**: Users might miss the file path because the image dominates the output. Mitigation: print path on a separate line, both before and after image.

## Effort
**1 day** — small, contained, well-understood protocols. Most time goes to writing tests that mock env vars and verify escape sequences.

---

# PRD 4: Local Web UI for Crop & Order

## Goal
Replace text-based crop commands (`drafts crop-feedback --shift 3:B2 --tighten 6`) with a local browser-based UI on `localhost:<port>` for stage 2 (crop / order / lead) review.

## Scope
- Single-page app served by a local FastAPI backend.
- Surfaces: media grid with drag-to-reorder, lead toggle, per-photo crop box (4:5 / 1:1 / 16:9 / freeform).
- Shares state with the CLI through the same SQLite tables.
- Auto-opens browser; auto-shuts-down when tab closes.
- Auth: HMAC-signed session token printed in terminal at startup; user-supplied to UI.

## Non-Goals
- Replacing the full CLI (CLI stays as primary surface).
- Hosting publicly or for multiple users in v1 (PRD 11 covers SaaS).
- Mobile-responsive design (desktop browser only).
- Full caption editing in UI (later PR).
- Multi-draft workspace UI (one draft at a time).

## User Flows

**Open & review:**
1. User runs `post-relay drafts review --post-id 5 --web`.
2. CLI starts FastAPI server on a random port (8000–9000 range), writes pid + port to `data/web_ui.lock`.
3. CLI prints session token + URL: `http://127.0.0.1:8743/?token=abc123`.
4. CLI opens default browser to that URL.
5. UI authenticates via token, loads draft 5's media.
6. User reorders, sets lead, adjusts crops.
7. UI saves on each change via API.
8. User closes tab.
9. Server detects WebSocket disconnect, waits 5s, shuts down.

**CLI / UI concurrent edits:**
1. User has UI open, drags photo 3 to position 1.
2. Separately, another CLI session runs `drafts media-edit --post-id 5 --remove 2`.
3. UI WebSocket receives update event; refreshes media grid.
4. If conflict: UI shows "Draft updated externally; reloading."

## User Stories
- As a visual editor, I want to drag photos into order instead of typing numbers.
- As a cropper, I want to drag a 4:5 frame over my photo and save it.
- As a fast reviewer, I want to flip through a draft in 30 seconds, not 5 CLI commands.
- As a security-aware user, I want the UI bound only to localhost and require a session token.

## Detailed Features
- **Backend**: FastAPI on `127.0.0.1:<random>`, single-process, single-worker.
- **Frontend stack**: HTMX + Alpine.js + Cropper.js, served from `src/post_relay/web_review/static/`. Vanilla, no build step.
- **Auth**: Random 32-byte session token generated at startup, embedded in URL on auto-open, validated on every API call.
- **State**: Reuses `media_selection.py`, `review_artifacts.py`, `repository.py` — no logic duplication.
- **Live updates**: WebSocket `/ws/drafts/{id}` pushes changes when CLI updates the same draft.
- **Crop persistence**: new `media_crop` rows store per-photo crop coordinates as normalized (0–1) bounding box.
- **Shutdown**: server self-shuts when WebSocket disconnects and no API call for 5 seconds.
- **Approval invalidation**: any media change through UI invalidates active draft approval via existing rule.
- **Static bundling**: shipped inside the Python wheel via `importlib.resources`.

## Data Model

New table:
```sql
CREATE TABLE media_crops (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  draft_id INTEGER NOT NULL REFERENCES drafts(id),
  photo_id INTEGER NOT NULL REFERENCES indexed_photos(id),
  aspect_ratio TEXT NOT NULL,  -- '4:5', '1:1', '16:9', 'freeform'
  x REAL NOT NULL,  -- normalized 0-1
  y REAL NOT NULL,
  width REAL NOT NULL,
  height REAL NOT NULL,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE (draft_id, photo_id)
);
```

## CLI / API Contracts

CLI:
```bash
# Open UI for one draft
.venv/bin/post-relay drafts review --post-id 5 --web --db data/post_relay.sqlite

# Open with explicit port
.venv/bin/post-relay drafts review --post-id 5 --web --port 8765

# Server status (debug)
.venv/bin/post-relay web status
.venv/bin/post-relay web stop
```

HTTP endpoints:
```
GET  /                     → SPA shell
GET  /api/drafts/{id}      → full draft state JSON
POST /api/drafts/{id}/reorder  → {photo_ids: [3,1,2,4]}
POST /api/drafts/{id}/lead     → {photo_id: 3}
POST /api/drafts/{id}/include  → {photo_id: 5, included: false}
POST /api/drafts/{id}/crop     → {photo_id: 3, aspect: '4:5', x:0.1, y:0.05, w:0.8, h:1.0}
POST /api/drafts/{id}/submit   → submit for content approval
WS   /ws/drafts/{id}       → live updates
```

## Configuration

`config/photo_sources.yaml`:
```yaml
web_ui:
  default_port_range: [8000, 9000]
  shutdown_grace_seconds: 5
  session_token_ttl_minutes: 30
```

## Dependencies
- `fastapi>=0.110`
- `uvicorn>=0.27`
- `websockets>=12`
- Cropper.js, HTMX, Alpine.js (vendored static files)

## Acceptance Criteria
- AC4.1: `drafts review --post-id 5 --web` launches server, opens browser, displays draft 5's media grid.
- AC4.2: Drag-reordering photos updates SQLite immediately; CLI `drafts media-plan --post-id 5` reflects the new order.
- AC4.3: Setting a new lead photo invalidates the active draft approval (per existing rule).
- AC4.4: Saving a crop box writes to `media_crops` and the next render of the final preview uses it.
- AC4.5: Closing the browser tab shuts down the server within 10 seconds.
- AC4.6: Server binds only to `127.0.0.1` — external network requests refused.
- AC4.7: API calls without valid session token return 401.
- AC4.8: Concurrent CLI edit triggers WebSocket update; UI shows refreshed state within 2s.
- AC4.9: API tests cover all endpoints; E2E smoke test uses Playwright (skipped if not installed).

## Edge Cases & Error Handling
- **Port range exhausted**: try random selection 20 times, then exit with clear error.
- **Stale lock file**: detect via pid check; clean up and proceed.
- **Browser doesn't open**: print URL and continue; user opens manually.
- **Multiple `--web` sessions**: refuse second start unless `--force` (kill prior).
- **Crop on rotated EXIF**: apply EXIF orientation before rendering; store crop in display orientation.
- **Very large draft (200+ photos)**: paginate to 50 per page in UI; reorder still works.

## Open Questions / Gaps ⚠️
- **G4.1**: Frontend stack choice — HTMX + Alpine is low-ceremony but old-feeling; SvelteKit/Next.js is modern but adds build step + node dependency. Recommend HTMX for v1.
- **G4.2**: Cropper.js handles most aspect ratios well; freeform mode needed?
- **G4.3**: Multi-tab concurrency on same draft — single owner or last-write-wins? Recommend: token-bound, second tab read-only.
- **G4.4**: Image serving — local file paths or a `/media/{photo_id}` endpoint that streams? Endpoint is safer (no path leakage) but slower.
- **G4.5**: Hot reload during development — Uvicorn `--reload` vs explicit restart? Doesn't matter for prod.
- **G4.6**: Should the UI also do guided package (caption) editing, or strictly crop/order? Recommend: strictly crop/order in v1; caption editing in v2.
- **G4.7**: Mobile browser support — say "desktop only" or test on Safari iOS? Safari iOS works fine with HTMX but touch reorder needs care.

## Risks
- **R4.1**: Browser auto-open fails on minimal Linux installs. Mitigation: print URL prominently.
- **R4.2**: HMAC token leaks via shell history or screenshot. Mitigation: short TTL, rotation on shutdown.
- **R4.3**: A Python crash leaves zombie server. Mitigation: PID lockfile with stale detection.
- **R4.4**: Cropper.js is now legacy (active maintenance question). Alternatives: react-easy-crop (requires React), filerobot-image-editor.

## Effort
**1–2 weeks**. Backend ~3 days, frontend ~5 days (single page is fast), tests + polish ~2 days, integration testing ~2 days.

---

# PRD 5: Vision-Based Candidate Scoring

## Goal
Use a local vision model (CLIP variant) to add real image-quality and content-clustering signals to the recommendation engine, replacing text-only descriptors.

## Scope
- Local inference on Apple Silicon (Mac Studio target).
- Signals: image quality (sharpness, exposure), semantic embeddings (scene), near-duplicate detection.
- Feed scores into existing `recommendations/candidates` ranking (advisory only per current design).
- One-time index pass + incremental re-index on new photos.

## Non-Goals
- Cloud inference (privacy + latency + cost).
- Replacing user judgment in v1 (signals are advisory, not gates).
- Auto-cropping based on saliency (separate PRD if pursued).
- Object detection / face recognition (privacy + scope creep).
- Captioning images (PRD 1 handles captions from approved history; not from image content).

## User Flows

**First-time index:**
1. User runs `post-relay vision setup` — downloads CLIP weights (~350MB) to `~/.cache/post-relay/models/`.
2. User runs `post-relay vision index --db data/post_relay.sqlite`.
3. CLI iterates all indexed photos, computes embedding + quality scores, writes to DB.
4. Progress bar shows photos/sec; resumable on Ctrl-C.

**Recommendations with vision:**
1. User runs `post-relay recommendations candidates --limit 5 --db ...`.
2. Ranker reads `media_embeddings` + `media_quality_scores` for each candidate's photos.
3. Output rationale mentions vision signals: "Avg sharpness: 0.84 (above your account median 0.71). 2 near-duplicate pairs flagged."

**Near-dup detection:**
1. User runs `post-relay vision dedupe --candidate-id 12 --threshold 0.92`.
2. CLI lists pairs above similarity threshold within the candidate.
3. User decides which to exclude via existing `drafts media-edit`.

## User Stories
- As a creator with 200 unsorted Kyoto shots, I want the system to surface the 5 likely-best ones.
- As a curator, I want similar shots flagged so I don't put 4 near-identical photos in one carousel.
- As a recommendation consumer, I want to see vision-derived scores in the rationale.
- As a Mac Studio owner, I want inference to run fast (>50 photos/sec) on Apple Silicon.

## Detailed Features
- **Model selection**: `open-clip` ViT-B/32 (laion2b_s34b_b79k) by default — 350MB, ~50ms per image on M2 Max with MPS.
- **Optional larger model**: ViT-L/14 (~890MB) via `--model vit_l_14` for higher quality.
- **Quality scoring**:
  - Sharpness: Laplacian variance on grayscale.
  - Exposure: histogram entropy + clipping check.
  - Composition: optional NIMA model (deferred to v1.1).
- **Near-duplicate detection**: cosine similarity on CLIP embeddings, default threshold 0.92.
- **Embedding storage**: SQLite BLOB (numpy `.tobytes()`); ~2KB per ViT-B/32 embedding.
- **Optional**: `sqlite-vec` extension for fast nearest-neighbor when corpus grows.
- **Re-indexing**: file mtime + size hash check; re-index only if changed.
- **Apple Silicon acceleration**: torch with MPS backend; optional Core ML conversion for further speedup.
- **Soft scene labels**: optional `--describe` flag uses CLIP text similarity against a fixed label set (sunset, night-market, mountain, food, etc.) to add descriptors to candidates.

## Data Model

```sql
CREATE TABLE media_embeddings (
  photo_id INTEGER PRIMARY KEY REFERENCES indexed_photos(id),
  model_id TEXT NOT NULL,
  embedding BLOB NOT NULL,
  embedding_dim INTEGER NOT NULL,
  computed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  source_mtime DATETIME NOT NULL,
  source_size INTEGER NOT NULL
);

CREATE TABLE media_quality_scores (
  photo_id INTEGER PRIMARY KEY REFERENCES indexed_photos(id),
  sharpness REAL NOT NULL,
  exposure REAL NOT NULL,
  composition REAL,
  overall REAL NOT NULL,
  computed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE near_duplicate_pairs (
  photo_a INTEGER NOT NULL REFERENCES indexed_photos(id),
  photo_b INTEGER NOT NULL REFERENCES indexed_photos(id),
  similarity REAL NOT NULL,
  detected_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (photo_a, photo_b),
  CHECK (photo_a < photo_b)
);
```

## CLI / API Contracts

```bash
# Download model weights
.venv/bin/post-relay vision setup --model vit_b_32

# Index photos (one-time + incremental)
.venv/bin/post-relay vision index --db data/post_relay.sqlite

# Show coverage
.venv/bin/post-relay vision status --db data/post_relay.sqlite

# Near-dup within a candidate
.venv/bin/post-relay vision dedupe --candidate-id 12 --threshold 0.92 --db ...

# Soft scene labels for a photo
.venv/bin/post-relay vision describe --photo-id 42 --db ...

# Force re-index
.venv/bin/post-relay vision reindex --db ... --photo-id 42
```

## Configuration

`config/photo_sources.yaml`:
```yaml
vision:
  enabled: true
  default_model: vit_b_32
  batch_size: 32
  device: auto  # auto | cpu | mps | cuda
  near_dup_threshold: 0.92
  model_cache_dir: ~/.cache/post-relay/models
```

## Dependencies
- `open-clip-torch>=2.24` (Apache 2.0)
- `torch>=2.2` (with MPS support)
- `Pillow` (already used)
- `numpy`
- Optional: `coremltools` for Apple Silicon
- Optional: `sqlite-vec` (post Postgres if exists)

## Acceptance Criteria
- AC5.1: `vision setup` downloads ViT-B/32 weights and verifies SHA256.
- AC5.2: `vision index` processes 1,000 photos in <5 minutes on M2 Max with MPS.
- AC5.3: Re-running `vision index` is idempotent — unchanged photos skipped.
- AC5.4: `recommendations candidates --post-id N` rationale includes vision signal lines.
- AC5.5: Vision indexing never writes to source files (validate via integration test).
- AC5.6: Tests cover: quality scoring on fixture images, near-dup detection on known similar pair, embedding stability across runs, mtime change triggers re-index.
- AC5.7: With vision disabled (config flag), `recommendations candidates` returns same output as today.
- AC5.8: Vision-derived scores are advisory only — no candidate is auto-excluded from candidates.

## Edge Cases & Error Handling
- **Model not downloaded**: `vision index` prompts user to run `vision setup`.
- **Disk full during index**: graceful interrupt, resumable on next run.
- **Corrupt/unreadable photo**: skip with logged warning; don't crash batch.
- **HEIC/RAW formats**: rely on Pillow + pillow-heif (already a dep); skip unsupported formats.
- **GPU/MPS unavailable**: fall back to CPU with warning ("expect 5–10x slower").
- **Out of memory**: reduce batch size automatically.

## Open Questions / Gaps ⚠️
- **G5.1**: ViT-B/32 vs ViT-L/14 vs SigLIP vs DINOv2 — which gives best quality signal for travel photography? Need empirical test on a curated 100-photo set.
- **G5.2**: Quality model: laplacian variance is crude. NIMA gives better composition scores but adds another 100MB model. Worth it?
- **G5.3**: Near-dup threshold 0.92 is a guess. Need calibration on a held-out set.
- **G5.4**: Should vision *gate* candidates (auto-exclude < 0.3 quality) or only rank? Andy's design says rank only. Davey?
- **G5.5**: Apple Silicon acceleration — torch MPS works but is sometimes slower than CPU due to overhead. Worth Core ML conversion (~1 day) or accept MPS?
- **G5.6**: Bundling vs download-on-first-run for 350MB+ model. Download-on-first-run is friendlier but requires network at setup.
- **G5.7**: Embedding storage growth — 100k photos × 2KB = 200MB SQLite bloat. Move to `sqlite-vec` or separate file?
- **G5.8**: Privacy: embeddings are computed locally, stored locally. Confirm no telemetry.
- **G5.9**: Future: should vision signals feed PRD 7 (insights retraining)? E.g., "your high-saved posts have median quality 0.85; this candidate is 0.62."

## Risks
- **R5.1**: Cold start on 10k photos = 30+ min. Mitigation: progress bar, resumable, run during initial setup.
- **R5.2**: Model weights binary becomes load-bearing for repo. Mitigation: download-on-first-run, not committed.
- **R5.3**: Future model deprecation (CLIP weights URL changes). Mitigation: support multiple model URLs, fallback list.
- **R5.4**: User disagrees with quality scores → loses trust. Mitigation: explainable signals, advisory only, easy override.

## Effort
**2–3 weeks**. Model integration + scoring ~5 days. Near-dup + scene labels ~3 days. CLI surface + tests ~3 days. Recommendation integration ~2 days. Tuning + docs ~3 days.

---

# PRD 6: Self-Hosted Public URL Gateway (kill R2 setup)

## Goal
Eliminate the BYO-R2 setup burden by replacing R2 staging with a Cloudflare Tunnel wrapping a local FastAPI server that serves staged media via short-lived HMAC-signed URLs.

## Scope
- Tunnel runs ephemerally during publish flow.
- Media URLs expire after publish or N minutes (default 10).
- Compatible with existing Meta publish flow.
- Cloudflared (TryCloudflare or named tunnel) by default; ngrok fallback.

## Non-Goals
- Removing R2 support (keep as option for users who want stable URLs).
- Building a custom tunnel implementation.
- Supporting environments without outbound HTTPS.
- Production-grade SLA (this is a personal tool path; SaaS path is PRD 11).

## User Flows

**First publish with tunnel:**
1. User runs `post-relay tunnel start`.
2. CLI checks for `cloudflared` binary; offers `brew install cloudflared` instructions if missing.
3. CLI launches `cloudflared tunnel --url http://localhost:<port>`.
4. CLI parses cloudflared stdout for public URL (e.g., `https://abc123.trycloudflare.com`).
5. CLI starts FastAPI media server on `<port>`.
6. CLI prints public URL prefix.
7. User runs `post-relay drafts r2-stage-plan --from-tunnel --post-id 5` (note: same `r2-stage-plan` command, new `--from-tunnel` flag, no R2 needed).
8. Plan shows planned signed URLs.
9. User runs `post-relay meta publish-scheduled --from-tunnel --post-id 5 --execute`.
10. Meta fetches each signed URL once, publishes.
11. After publish success, tunnel auto-shuts down within 30 seconds.

## User Stories
- As a new user, I want to publish my first post without creating a Cloudflare account.
- As a privacy-conscious user, I want my media URLs to die 10 minutes after publish.
- As an existing R2 user, I want to keep using R2 without disruption.
- As a cost-conscious user, I want tunnel uptime to be 5 minutes per publish, not 24/7.

## Detailed Features
- **Tunnel launcher** `src/post_relay/tunnel_staging.py`:
  - Spawn `cloudflared tunnel --url http://localhost:<port>` subprocess.
  - Parse stdout for "Your quick Tunnel has been created!" line and extract URL.
  - Timeout 30s, error if URL not found.
- **Signed URL scheme**: `/media/{photo_id}/{expiry_timestamp}/{hmac}.jpg` where HMAC = `sha256(secret + photo_id + expiry)`.
- **Server**: FastAPI on `127.0.0.1:<random>`, single endpoint `/media/...`, returns image bytes.
- **HMAC secret**: random 32 bytes generated at tunnel start, kept in memory only.
- **Auto-shutdown**: tunnel + server shut down 30s after publish succeeds OR after 15 min timeout.
- **Cleanup**: no records persisted (in-memory only); contrast with R2 records.
- **Fallback to ngrok**: if cloudflared missing and `POST_RELAY_NGROK_AUTHTOKEN` set, use ngrok.
- **Mutually exclusive with R2**: `--from-tunnel` and `--from-staged-r2` cannot be combined.

## Data Model

In-memory only. Optional audit table:
```sql
CREATE TABLE tunnel_publish_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  started_at DATETIME NOT NULL,
  ended_at DATETIME,
  public_url_prefix TEXT NOT NULL,
  post_id INTEGER REFERENCES drafts(id),
  served_count INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL CHECK (status IN ('active', 'success', 'failed', 'timeout'))
);
```

## CLI / API Contracts

```bash
# Start tunnel manually (kept open until stop or timeout)
.venv/bin/post-relay tunnel start --db data/post_relay.sqlite

# Status
.venv/bin/post-relay tunnel status

# Stop
.venv/bin/post-relay tunnel stop

# Stage + publish in one go (tunnel auto-managed)
.venv/bin/post-relay meta publish-scheduled \
  --post-id 5 \
  --from-tunnel \
  --execute \
  --db data/post_relay.sqlite \
  --env-file .env
```

## Configuration

`.env`:
```
POST_RELAY_TUNNEL_PROVIDER=cloudflared  # or 'ngrok'
POST_RELAY_NGROK_AUTHTOKEN=...
POST_RELAY_TUNNEL_URL_TTL_SECONDS=600
POST_RELAY_TUNNEL_IDLE_SHUTDOWN_SECONDS=30
```

## Dependencies
- `fastapi`, `uvicorn` (also used by PRD 4)
- `cloudflared` binary (system; `brew install cloudflared` on macOS)
- Optional: ngrok account + binary

## Acceptance Criteria
- AC6.1: `tunnel start` launches cloudflared, captures public URL within 30s.
- AC6.2: `meta publish-scheduled --from-tunnel --execute` publishes successfully to IG using a tunneled URL.
- AC6.3: Signed URLs expire after `POST_RELAY_TUNNEL_URL_TTL_SECONDS`; post-expiry returns 410 Gone.
- AC6.4: Tunnel auto-shuts within `POST_RELAY_TUNNEL_IDLE_SHUTDOWN_SECONDS` after publish completion.
- AC6.5: If cloudflared isn't installed, CLI prints install instructions and exits with code 4.
- AC6.6: Existing R2 flow is untouched and tests still pass.
- AC6.7: `--from-tunnel` and `--from-staged-r2` are mutually exclusive.

## Edge Cases & Error Handling
- **cloudflared rate-limited (TryCloudflare)**: detect 429 in stdout, suggest using named tunnel or wait.
- **Meta fails to fetch URL**: tunnel server logs the request count; helps debug.
- **Publish takes longer than TTL**: refresh TTL on each Meta GET (sliding window).
- **Tunnel dies mid-publish**: publish fails; clear error message.
- **Multiple simultaneous publishes**: refuse second `--from-tunnel` while one active.
- **Network drops during publish**: existing Meta retry logic handles; URL still valid.

## Open Questions / Gaps ⚠️
- **G6.1**: TryCloudflare has sustained rate limits (~1 req/sec). Is that enough for Meta? Each publish needs ~N URL fetches where N = carousel photo count. Probably fine for <10 photos.
- **G6.2**: TryCloudflare subdomain rotates per session — does Meta cache the URL between create container and publish? Empirical: no caching observed, but worth a smoke test.
- **G6.3**: Outbound HTTPS requirement — corporate firewalls block. Mitigation: document, fall back to R2.
- **G6.4**: Should we offer a "warm tunnel" mode that stays up across publishes? Trade-off: convenience vs running tunnel 24/7.
- **G6.5**: HMAC secret lifetime — per-tunnel-session vs per-publish? Recommend: per-session.
- **G6.6**: Cloudflared install: brew on macOS, what about other platforms? Document Windows + Linux install paths.
- **G6.7**: Does Meta retry fetch on transient failures? If yes, our short TTL might bite. Test with deliberately-flaky tunnel.

## Risks
- **R6.1**: TryCloudflare service changes or shuts down. Mitigation: ngrok fallback, document named-tunnel path.
- **R6.2**: HMAC secret leak (mid-session). Mitigation: short TTL, secret rotation on tunnel restart.
- **R6.3**: Anyone with a leaked URL can fetch the photo for the TTL window. Mitigation: short TTL, single-use option.
- **R6.4**: Cloudflared subprocess management — orphaned processes on crash. Mitigation: PID lockfile, cleanup on next start.

## Effort
**1 week**. Tunnel subprocess management + URL parsing ~2 days, FastAPI server + HMAC ~2 days, Meta publish integration ~1 day, tests + docs ~2 days.

---

# PRD 7: Insights-Driven Recommendation Retraining

## Goal
Turn collected Meta insights (`media_insight_snapshots`, `account_metric_snapshots`) into deterministic recommendation weights that actually influence next-post suggestions, instead of being purely advisory readouts.

## Scope
- Deterministic, explainable scoring model — no ML black-box.
- Signals: post type, hour of day, day of week, hashtag count, caption length, has-location-tag, has-emoji-prefix, lead-photo orientation.
- Weights computed by `recommendations retrain` command; consumed by existing recommendations commands.
- Per-signal override via CLI.
- Recency-weighted (recent posts count more).

## Non-Goals
- Black-box ML (must be explainable).
- Cross-account learning (single-account by design).
- Real-time online learning.
- Causal inference (acknowledge confounders, don't try to control for them).

## User Flows

**Retrain after a sync:**
1. User runs `post-relay analytics insights-fetch --execute --db ...`.
2. User runs `post-relay recommendations retrain --db ...`.
3. CLI computes per-signal weights based on `saves`, `shares`, `follower_delta`, sample sizes per bucket.
4. Output: signal table with weight, confidence, sample size.

**Override:**
1. User disagrees with computed weight ("system says hour 9 is bad but I know it's because I posted bad photos at 9").
2. User runs `post-relay recommendations weights override --signal hour_of_day --bucket 9 --weight 0.5 --note "good slot; bad data so far"`.
3. Future recommendations use the override.

**Recommendation with weights:**
1. User runs `post-relay recommendations candidates --post-id N`.
2. Ranker reads `recommendation_weights`, applies to candidate scoring.
3. Output rationale cites weights: "carousel posts: +1.4 weight (n=12, confidence 0.7)."

## User Stories
- As a creator, I want my best-performing post types to bubble up in candidate rankings.
- As a recommendation consumer, I want to see signal weight + sample size so I know how much to trust it.
- As an analyst, I want to override learned weights when sample size is too small or data is biased.
- As a new account, I want fallback to deterministic priors when I don't have enough data yet.

## Detailed Features
- **Signal types** (extensible registry):
  - `post_type`: categorical (single_image, carousel, reel)
  - `hour_of_day`: 24 buckets
  - `day_of_week`: 7 buckets
  - `hashtag_count_bucket`: 0, 1–5, 6–15, 16–30, 31+
  - `caption_length_bucket`: <50, 50–150, 150–500, 500+
  - `has_location_tag`: bool
  - `lead_photo_orientation`: portrait, landscape, square
- **Weight computation**:
  - For each signal × bucket: compute mean target metric (saves+shares) within bucket vs overall.
  - Weight = z-score, capped at ±2.
  - Confidence = `sample_size / threshold_n` (default threshold_n=10), capped at 1.0.
- **Recency**: exponential decay weight by `exp(-age_days / half_life)`, half_life=90 days.
- **Target metric**: configurable — `saves`, `shares`, `saves+shares`, `follower_delta`.
- **Fallback**: when total sample <10, fall back to deterministic priors (current behavior).
- **Override**: CLI sets `is_override=1`, `overridden_by=user_name`, persists until cleared.
- **Cite in output**: every recommendation lists relevant signals + weights + sample sizes.

## Data Model

```sql
CREATE TABLE recommendation_weights (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  signal TEXT NOT NULL,
  bucket TEXT NOT NULL,
  weight REAL NOT NULL,
  confidence REAL NOT NULL,
  sample_size INTEGER NOT NULL,
  target_metric TEXT NOT NULL,
  computed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  is_override BOOLEAN NOT NULL DEFAULT 0,
  overridden_by TEXT,
  notes TEXT,
  UNIQUE (signal, bucket, target_metric)
);
```

## CLI / API Contracts

```bash
# Retrain
.venv/bin/post-relay recommendations retrain --db ...
.venv/bin/post-relay recommendations retrain --target-metric saves --half-life-days 60 --db ...

# Show
.venv/bin/post-relay recommendations weights show --db ...
.venv/bin/post-relay recommendations weights show --signal post_type --db ...

# Override
.venv/bin/post-relay recommendations weights override \
  --signal hour_of_day --bucket 9 --weight 0.5 --note "manual override" --db ...

# Clear override
.venv/bin/post-relay recommendations weights clear-override \
  --signal hour_of_day --bucket 9 --db ...
```

## Configuration

```yaml
recommendations:
  retrain:
    target_metric: saves_plus_shares
    half_life_days: 90
    min_total_samples: 10
    confidence_threshold_n: 10
```

## Dependencies
- `numpy` (already used)
- No new external deps

## Acceptance Criteria
- AC7.1: With 20+ published posts of insight data, `retrain` produces non-trivial weights (>0 for at least 3 signals).
- AC7.2: With <10 posts, `retrain` emits "sample too small" warning and falls back to priors.
- AC7.3: `recommendations candidates --post-id N` rationale cites weights when present.
- AC7.4: User override persists across retrains until explicitly cleared.
- AC7.5: Recency decay: posts >180 days old contribute <25% of recent posts.
- AC7.6: Tests cover: weight computation on synthetic data with known correlations, fallback on small samples, override persistence, recency decay.

## Edge Cases & Error Handling
- **No insight data**: fall back to priors silently with one-line note.
- **All posts at same hour**: no signal in hour_of_day; mark as "insufficient variance."
- **Missing target metric**: choose next-best (saves → shares → follower_delta).
- **NaN / inf weights**: clip to ±2.
- **Stale data warning**: weights computed >30 days ago — suggest re-running.

## Open Questions / Gaps ⚠️
- **G7.1**: Confounders are real: posting time correlates with content quality (we post our best at 9am). How honest should the rationale be about this?
- **G7.2**: Should we expose individual post-level performance (e.g., "this caption length matches your best post") or stay at bucket level?
- **G7.3**: Time-of-day for follower-growth signal needs account-level data, not post-level. Different data shape.
- **G7.4**: Caption WORDS vs caption LENGTH — should we extract word-level features (e.g., "starts with question")? Probably yes in v2.
- **G7.5**: Multicollinearity (carousel × portrait × long-caption all correlate). v1 ignores; should v2 do regression?
- **G7.6**: How often to retrain — manual via CLI, or auto after each insight sync? Recommend: manual for explicit control.
- **G7.7**: Does the user understand what "z-score" means? UI hides; rationale uses plain language.

## Risks
- **R7.1**: Small samples give wild weights → bad recommendations → user loses trust. Mitigation: confidence-weighted application, conservative cap, explicit "low confidence" labels.
- **R7.2**: User over-trusts model → posts at sub-optimal time because algorithm said so. Mitigation: cite sample sizes loudly.
- **R7.3**: Insight metrics from Meta change (deprecated metrics, new ones). Mitigation: retrain handles missing metrics gracefully.

## Effort
**1–2 weeks**. Signal feature engineering ~3 days, weight computation + recency ~2 days, CLI + override ~2 days, integration with existing `recommendations.py` ~2 days, tests ~3 days.

---

# PRD 8: Reels / Video Support

## Goal
Extend the publish pipeline to support Instagram Reels (single video clips, MP4/MOV) through the validated Meta Graph route.

## Scope
- Single-clip reels in v1 (no multi-clip stitching).
- Video pre-flight validation against Meta's constraints.
- Same double-approval + R2/tunnel staging flow as images.
- Thumbnail generation via ffmpeg.

## Non-Goals
- Video editing inside Post Relay (assume finished clip).
- Stories (separate Meta API surface).
- Music overlay / Reels audio (Meta API restricted).
- Multi-clip / reel templates.

## User Flows

**Reel publish:**
1. User exports a 30s clip from Premiere/LR to `~/Pictures/IG-Exports/clip.mp4`.
2. User runs `post-relay index scan` — clip indexed with `media_type='video'`, duration, codec.
3. User runs `post-relay candidates build` — single-clip candidate auto-typed as `reel`.
4. User runs `post-relay drafts create --candidate-id N`.
5. User runs `post-relay meta validate-reel-publish --post-id N --dry-run` — pre-flight checks codec/duration/aspect/size.
6. If valid, user proceeds through guided package, approval, scheduling.
7. `post-relay meta validate-reel-publish --post-id N --execute --from-tunnel` publishes.
8. Meta processes video (15–60s); CLI polls container status.
9. On success, draft moves to `posted`.

## User Stories
- As a creator, I want to publish a 30-second travel reel through the same approval workflow as a carousel.
- As a careful publisher, I want pre-flight validation that catches format issues before R2/tunnel upload.
- As a reviewer, I want a thumbnail + duration in my contact sheet so I can preview the reel.

## Detailed Features
- **Video detection in indexer**: extension match + ffprobe metadata extraction.
- **Metadata extracted**: duration, codec, resolution, bitrate, frame rate, has_audio.
- **Validation module** `src/post_relay/video_validation.py`:
  - Duration: 3–90s
  - Aspect ratio: 9:16 preferred, 1:1 and 4:5 allowed
  - Codec: H.264 + AAC audio
  - Container: MP4 (or MOV with H.264)
  - Resolution: ≥720p height
  - File size: ≤1GB
  - Bitrate: ≤25Mbps
- **Thumbnail generation**: ffmpeg extracts frame at 1s, saves to `data/review_artifacts/reel_thumbs/`.
- **Capability matrix update**: add reel-specific fields (`share_to_feed`, `cover_url`, `thumb_offset`).
- **Async publishing**: Meta processes video before publishing; poll container status every 5s up to 5 minutes.
- **Container types**: REELS (Reels API), MEDIA_TYPE='VIDEO' (for legacy feed video, deprecated).

## Data Model

Extend `indexed_photos`:
```sql
ALTER TABLE indexed_photos ADD COLUMN media_type TEXT NOT NULL DEFAULT 'image';  -- 'image' | 'video' | 'raw'
ALTER TABLE indexed_photos ADD COLUMN duration_ms INTEGER;
ALTER TABLE indexed_photos ADD COLUMN codec TEXT;
ALTER TABLE indexed_photos ADD COLUMN bitrate INTEGER;
ALTER TABLE indexed_photos ADD COLUMN frame_rate REAL;
ALTER TABLE indexed_photos ADD COLUMN has_audio BOOLEAN;
ALTER TABLE indexed_photos ADD COLUMN aspect_ratio TEXT;
```

## CLI / API Contracts

```bash
# Validate reel constraints
.venv/bin/post-relay meta validate-reel-publish --post-id N --dry-run --db ...

# Publish reel (via tunnel or R2)
.venv/bin/post-relay meta validate-reel-publish --post-id N --from-tunnel --execute --db ...

# Generate thumbnail at custom offset
.venv/bin/post-relay drafts reel-thumbnail --post-id N --offset-seconds 3.5
```

## Configuration

```yaml
video:
  ffmpeg_path: ffmpeg  # or absolute path
  thumbnail_default_offset_seconds: 1.0
  max_size_bytes: 1073741824  # 1GB
  reel_polling_interval_seconds: 5
  reel_polling_max_seconds: 300
```

## Dependencies
- `ffmpeg-python` (Python binding)
- `ffmpeg` (system binary — homebrew install)

## Acceptance Criteria
- AC8.1: Indexing a folder with mixed photos and videos creates correct candidate types.
- AC8.2: `validate-reel-publish --dry-run` rejects a 120s clip with a clear error before any upload.
- AC8.3: A spec-compliant reel publishes successfully via tunnel/R2.
- AC8.4: Thumbnails extracted to correct location, sized appropriately.
- AC8.5: Reel polling tolerates Meta's variable processing time (up to 5 min).
- AC8.6: Tests cover: format validation on fixture videos (compliant + 4 non-compliant), publish path mocked.

## Edge Cases & Error Handling
- **ffmpeg missing**: clear error with install instructions.
- **Video file unreadable**: log error, skip, don't crash.
- **Variable frame rate**: detect, warn (may cause Meta issues).
- **HDR video**: detect, warn (Meta strips HDR).
- **9:16 vs 16:9 confusion**: validate height > width for 9:16.
- **Meta video processing fails post-upload**: capture error, move draft to `failed` with reason.

## Open Questions / Gaps ⚠️
- **G8.1**: Meta's Reels API constraints change. Test against current API and document tested-against date.
- **G8.2**: ffmpeg dependency is large — most photographers don't have it. Document install or bundle? Recommend: document brew install.
- **G8.3**: Async polling timeout (5 min default) — what if Meta takes longer? Increase or fail?
- **G8.4**: Cover image: pick a frame or require explicit `--cover-url`?
- **G8.5**: Captions for reels — 2200 char same as feed? Confirm.
- **G8.6**: Audio attribution — Meta has restrictions on copyrighted music. We can't enforce; document caveat.
- **G8.7**: "Share to feed" toggle — default on or off? Most users want on.
- **G8.8**: Reels show up in different parts of IG vs feed posts. Insights data shape differs. Affects PRD 7.

## Risks
- **R8.1**: Meta changes Reels API requirements without notice. Mitigation: validation table is data-driven; can update without code change.
- **R8.2**: Long upload time (large video over slow connection) — staging tunnel times out. Mitigation: extend TTL or use R2.
- **R8.3**: ffmpeg version differences break parsing. Mitigation: pin minimum version, test against multiple.

## Effort
**2 weeks**. Video indexing ~3 days, validation module ~2 days, thumbnail generation ~1 day, Meta publish path ~3 days, tests ~3 days.

---

# PRD 9: Multi-Destination Publishing

## Goal
Publish the same approved post to multiple platforms (Instagram, Threads, Bluesky, Mastodon) from a single approval, with per-platform adapters that respect each platform's constraints.

## Scope
- Adapter pattern: each destination = module implementing common `Publisher` protocol.
- Per-platform credentials in `.env`.
- Per-destination publish results stored separately.
- User picks destinations per draft (default: IG only).
- Parallel publishing; one failure doesn't block others.

## Non-Goals
- Per-platform caption variants in v1 (same caption, truncated where required).
- TikTok (no public publish API).
- LinkedIn, Twitter/X (low signal for travel accounts; separate work).
- Cross-posting policy enforcement (Threads/IG sister apps — surface warning, don't block).

## User Flows

**Enable Threads + Bluesky for an account:**
1. User configures `.env` with Threads token (same Meta Graph as IG) + Bluesky app password.
2. User runs `post-relay destinations test --destinations meta,threads,bluesky` — validates creds.
3. User runs `post-relay drafts destinations set --post-id N --destinations meta,threads,bluesky`.
4. Existing approval flow continues.
5. `post-relay publish destinations --post-id N --execute` publishes to all three in parallel.
6. Results table shows per-destination URL + status.

## User Stories
- As a multi-platform creator, I want one approval to publish to IG + Threads + Bluesky simultaneously.
- As a multi-platform user, I want per-platform publish status and per-destination error handling.
- As an IG-only user, I want default behavior unchanged.

## Detailed Features
- **Adapter interface**:
  ```python
  class Publisher(Protocol):
      name: str
      def validate(self, draft: Draft) -> ValidationResult: ...
      def publish(self, draft: Draft, dry_run: bool) -> PublishResult: ...
      def caption_adapter(self, caption: str) -> str: ...
  ```
- **Per-platform constraints**:
  - **Meta (IG)**: 2200 chars, carousel up to 10, image/video.
  - **Threads**: 500 chars, image/video, single or limited carousel (verify against current API).
  - **Bluesky**: 300 chars, max 4 images per post, 1MB per image, video allowed.
  - **Mastodon**: configurable per instance (default 500), 4 images, no carousel concept.
- **Caption adaptation**: smart-truncate at sentence boundary + ellipsis (e.g., for Bluesky).
- **Image resizing**: auto-resize for Bluesky 1MB limit (high-quality JPEG re-encode).
- **Per-destination scheduling**: same time for all destinations in v1; offset in v2.
- **Parallel publish**: `asyncio.gather` across adapters.
- **Result aggregation**: per-destination row in `publish_attempts` with `destination` column.

## Data Model

```sql
CREATE TABLE publish_destinations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  post_id INTEGER NOT NULL REFERENCES drafts(id),
  destination TEXT NOT NULL CHECK (destination IN ('meta', 'threads', 'bluesky', 'mastodon')),
  enabled BOOLEAN NOT NULL DEFAULT 1,
  platform_specific_config_json TEXT,
  UNIQUE (post_id, destination)
);

ALTER TABLE publish_attempts ADD COLUMN destination TEXT NOT NULL DEFAULT 'meta';
```

## CLI / API Contracts

```bash
# Test credentials for all configured destinations
.venv/bin/post-relay destinations test --db ...

# Set destinations on a draft
.venv/bin/post-relay drafts destinations set --post-id N --destinations meta,threads,bluesky --db ...

# Publish to all destinations
.venv/bin/post-relay publish destinations --post-id N --execute --db ...

# Per-destination status
.venv/bin/post-relay publish status --post-id N --db ...
```

## Configuration

`.env`:
```
POST_RELAY_USER_ACCESS_TOKEN=...                    # Meta + Threads share
POST_RELAY_THREADS_USER_ID=...
POST_RELAY_BLUESKY_HANDLE=davey.bsky.social
POST_RELAY_BLUESKY_APP_PASSWORD=...
POST_RELAY_MASTODON_INSTANCE=https://mastodon.social
POST_RELAY_MASTODON_ACCESS_TOKEN=...
```

## Dependencies
- `atproto>=0.0.50` (Bluesky)
- `mastodon.py>=1.8`
- Existing httpx for Meta/Threads

## Acceptance Criteria
- AC9.1: Setting destinations on a draft persists; CLI shows enabled list.
- AC9.2: `publish destinations --execute` publishes to all enabled destinations in parallel.
- AC9.3: Failure on one platform does not block others (audit log records each).
- AC9.4: Each destination's published URL/ID is stored in `publish_attempts`.
- AC9.5: Default behavior (no destinations set) remains IG-only.
- AC9.6: Caption truncation respects sentence boundaries; ellipsis added.
- AC9.7: Bluesky 1MB image limit triggers auto-resize.
- AC9.8: Tests: each adapter has unit tests with mocked HTTP; integration test with `fake` destination.

## Edge Cases & Error Handling
- **All destinations fail**: draft moves to `failed`, sanitized errors per destination.
- **Partial success**: draft moves to `posted` with note about which failed.
- **Caption too long for Bluesky after truncation**: refuse, ask user to shorten.
- **Bluesky rate-limited**: retry with backoff (atproto handles some).
- **Threads not yet enabled on account**: clear error, suggest enabling via Meta UI.

## Open Questions / Gaps ⚠️
- **G9.1**: Threads carousel API status — last verified late 2025. Need to confirm against current API.
- **G9.2**: Bluesky has no scheduled-publish API; we'd need a local cron or keep app open. Acceptable?
- **G9.3**: Mastodon: which instance does the user pick? Self-host? Generic?
- **G9.4**: Cross-posting IG → Threads risks sister-app duplicate flag. Surface warning vs block?
- **G9.5**: Different platforms reward different hashtag counts (IG: 5–30, Bluesky: 0–3). Adapt per-platform or one-set-fits-all?
- **G9.6**: Caption adaptation might lose context — e.g., "more in carousel" loses meaning on Bluesky. Manual override per destination?
- **G9.7**: Scheduling offset — same time everywhere or stagger? Stagger feels nicer.

## Risks
- **R9.1**: Each platform's API changes. Mitigation: adapter pattern isolates.
- **R9.2**: Bluesky 1MB image resize degrades quality noticeably. Mitigation: warn, show preview.
- **R9.3**: User accidentally floods all platforms with the same post → spam-like behavior. Mitigation: confirm count before publish.

## Effort
**2–3 weeks**. Adapter abstraction + Meta refactor ~3 days, Threads adapter ~3 days (similar to Meta), Bluesky adapter ~3 days, Mastodon ~2 days, caption adaptation ~2 days, tests + polish ~3 days.

---

# PRD 10: Agent-Driven Autonomous Mode

## Goal
Add an opt-in "trust mode" where an agent drafts, self-reviews against a style guide, and only escalates edge cases to the human — collapsing the multi-step approval flow into a single oversight checkpoint per week.

## Scope
- Autonomous mode is **opt-in per draft** or per-cadence.
- Agent does: select media → write caption → choose schedule → stage → request final approval via DM.
- Hard caps: max N autonomous posts per week, max LLM cost per week, kill switch.
- Final publish-approval gate still required (preserves invariant).

## Non-Goals
- Removing publish-approval gate.
- Multi-agent orchestration in v1 (single deterministic loop).
- Learning across multiple users.
- Replacing the existing recommendation engine — *consumes* it.

## User Flows

**Enable autonomous mode:**
1. User runs `post-relay auto enable --weekly-cap 3 --escalate-on low_confidence,near_dup,missing_goal --db ...`.
2. CLI persists config; verifies API key, kill switch path.
3. CLI prints "Autonomous mode active. Run `auto status` to inspect."

**Autonomous draft creation (cron / background):**
1. Scheduled trigger (e.g., daily 8am via cron or watch loop).
2. Agent loop checks: any active goal? recent posts < weekly cap? unscheduled candidates?
3. If yes: pick top candidate via `recommendations candidates`.
4. Generate caption via PRD 1.
5. Score confidence: media quality (PRD 5) + recommendation confidence + caption-style match.
6. If confidence < threshold: escalate to human (Discord DM with rationale + override options).
7. If confident: create draft, accept guided package, mark content-approved (still no publish).
8. Schedule for next slot via `recommendations schedule`.
9. Stage via tunnel/R2.
10. DM human: "Post #47 staged for 9am tomorrow. Approve to publish? [link to preview]."

**Human override:**
1. Human replies "no — that caption is too long; try shorter" or "reject and try again with a different photo set."
2. Agent reads override, retries or skips.

**Kill switch:**
1. User runs `post-relay auto disable`.
2. Loop exits within 60s; in-flight drafts left in current state.

## User Stories
- As a busy creator, I want to wake up to "Post #47 is staged for 9am, here's the preview — approve?" instead of 7 CLI commands.
- As a trust-but-verify operator, I want a weekly digest of agent activity for audit.
- As a safety-first user, I want a single command to disable auto mode immediately.
- As a cost-conscious user, I want a weekly LLM budget cap that the agent respects.

## Detailed Features
- **Trust modes**:
  - `manual` (default): no autonomous actions.
  - `draft_only`: agent drafts but doesn't schedule.
  - `draft_and_schedule`: agent drafts AND schedules; human approves publish.
  - `full`: agent does everything except final publish click.
- **Caps**:
  - `--weekly-cap N`: max autonomous drafts per week.
  - `--weekly-llm-cost-usd-cap X`: max LLM spend.
  - `--max-concurrent N`: max in-flight drafts.
- **Escalation triggers** (configurable):
  - `low_confidence`: recommendation confidence < 0.7.
  - `low_quality`: avg media quality < 0.5 (requires PRD 5).
  - `near_dup_in_set`: any pair > 0.92 similarity.
  - `missing_goal`: no active goal artifact.
  - `cost_cap_warning`: 80% of cap reached.
  - `meta_api_error`: any Meta call fails.
- **Decision logging**: every autonomous decision logged with rationale, model, tokens, cost, confidence.
- **Digest**: `post-relay auto digest --since 7d` renders a human-readable summary.
- **Concurrent safety**: autonomous loop checks for human edits since last decision; defers to human.

## Data Model

```sql
CREATE TABLE autonomous_config (
  id INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),  -- singleton
  trust_mode TEXT NOT NULL DEFAULT 'manual',
  weekly_cap INTEGER NOT NULL DEFAULT 0,
  weekly_llm_cost_usd_cap REAL,
  escalation_triggers_json TEXT NOT NULL DEFAULT '[]',
  enabled_at DATETIME,
  disabled_at DATETIME
);

CREATE TABLE autonomous_decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  post_id INTEGER REFERENCES drafts(id),
  decision_type TEXT NOT NULL,  -- 'draft_create', 'media_select', 'caption_choose', 'schedule_set', etc.
  rationale TEXT NOT NULL,
  confidence REAL NOT NULL,
  escalated BOOLEAN NOT NULL DEFAULT 0,
  human_overrode BOOLEAN,
  override_reason TEXT,
  llm_model TEXT,
  input_tokens INTEGER,
  output_tokens INTEGER,
  cost_usd REAL,
  decided_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);
```

## CLI / API Contracts

```bash
# Enable
.venv/bin/post-relay auto enable \
  --trust-mode draft_and_schedule \
  --weekly-cap 3 \
  --weekly-llm-cost-usd-cap 10 \
  --escalate-on low_confidence,near_dup,missing_goal \
  --db ...

# Status
.venv/bin/post-relay auto status --db ...

# Disable
.venv/bin/post-relay auto disable --db ...

# Manual trigger one cycle
.venv/bin/post-relay auto tick --db ...

# Digest
.venv/bin/post-relay auto digest --since 7d --db ...

# Override an autonomous decision
.venv/bin/post-relay auto override --decision-id N --reason "wrong caption tone" --db ...
```

## Configuration

```yaml
autonomous:
  default_trust_mode: manual
  tick_interval_seconds: 3600
  escalation_channel: discord_dm  # or 'email', 'none'
  kill_switch_file: data/auto.killswitch
```

## Dependencies
- Anthropic SDK (per PRD 1)
- Existing recommendation, draft, scheduling modules
- Optional: `croniter` for cron-style scheduling

## Acceptance Criteria
- AC10.1: `auto enable --weekly-cap 3` lets the agent draft up to 3 posts per week.
- AC10.2: Every autonomous decision is logged in `autonomous_decisions`.
- AC10.3: `auto digest` produces readable summary of recent actions.
- AC10.4: `auto disable` halts loop within 60s; in-flight drafts unchanged.
- AC10.5: No autonomous action calls Meta `--execute` without human final approval.
- AC10.6: Weekly LLM cost cap enforced; cap-hit triggers escalation.
- AC10.7: Kill-switch file presence stops loop immediately on next tick.
- AC10.8: Tests: cost cap enforcement, escalation triggers, kill switch, idempotency on tick.

## Edge Cases & Error Handling
- **Loop crashes**: PID file ensures only one instance; on next start, resume from last decision.
- **Meta API down**: pause autonomous publishing; manual still works.
- **All candidates excluded by quality threshold**: skip cycle, log "no candidates met threshold."
- **Conflicting human edit during agent cycle**: agent backs off, marks draft `human_in_progress`.
- **LLM cost spikes mid-week**: pre-cap warnings; hard stop at cap.

## Open Questions / Gaps ⚠️
- **G10.1**: How is "trust" measured for tuning over time? Track human override rate per decision type?
- **G10.2**: Notification fatigue — daily digest vs immediate per-decision? Default to daily.
- **G10.3**: Single point of failure if loop crashes — should scheduled posts still publish via separate cron? Recommend: yes, decouple scheduled publish from autonomous loop.
- **G10.4**: Anthropic API key — separate from PRD 1's or shared? Recommend: shared.
- **G10.5**: Audit log retention — forever or 90-day rolling? Forever for now (it's small).
- **G10.6**: Multi-account future — single shared agent or per-account loop? Probably per-account.
- **G10.7**: Should the agent ever DM the user proactively (not just on escalation)? E.g., "I'm going to draft post #47 in 1 hour." Recommend: opt-in heads-up mode.
- **G10.8**: How does this coexist with the existing `dm-operating-loop.py` proactive setup? Reuse or replace?
- **G10.9**: What if Andy strongly disagrees with this direction (he explicitly designed for human-in-loop)? Fork-only feature? Or upstream-friendly opt-in?

## Risks
- **R10.1**: Bug in agent loop produces a bad post → user upset. Mitigation: publish gate is still human-controlled.
- **R10.2**: Cost overrun via runaway LLM calls. Mitigation: hard cap.
- **R10.3**: Over-reliance — user stops paying attention, agent drifts. Mitigation: weekly digest forces review.
- **R10.4**: Concurrent edits (human + agent) corrupt state. Mitigation: lock + version checks.
- **R10.5**: Anthropic API outage breaks loop. Mitigation: graceful pause, no fallback to rule-based for autonomous decisions (too low-quality).

## Effort
**3–4 weeks**. Loop framework + state machine ~5 days, decision logging + cost tracking ~3 days, escalation/notification ~3 days, integration with PRDs 1, 5, 7 ~5 days, tests + safety nets ~5 days.

---

# PRD 11: SaaS Productization

## Goal
Turn Post Relay into a hosted multi-tenant product for traveling photographers, with managed staging, web UI, BYO Meta credentials, per-user isolation, and a subscription business model.

## Scope
- Multi-tenant DB (Postgres replaces SQLite).
- Hosted web UI (extends PRD 4).
- Managed staging (extends PRD 6 / replaces R2 setup).
- Per-user Meta credentials (encrypted at rest).
- Stripe billing.
- Onboarding flow (Meta OAuth + LR plugin per PRD 12 OR manual upload).

## Non-Goals
- Selling under Andy's brand (this is a fork + rebrand).
- Replacing the local-first CLI (CLI stays as power-user surface).
- Enterprise SSO, SOC2 in v1.
- White-label / agency tier in v1.

## User Flows

**New user signup:**
1. User lands on marketing site, signs up with email + password.
2. Email verification.
3. Connect Meta: OAuth flow → callback → encrypted token storage.
4. Onboarding wizard: pick goal pillars, audience, cadence, success metrics (same as `goals init`).
5. Upload first photos: web upload OR install Lightroom plugin (PRD 12) OR mobile photo picker (deferred).
6. Build first candidate, draft, review, schedule, publish — all via web UI.

**Subscription:**
1. After 5 published posts (trial), payment paywall.
2. Pick Hobby ($9), Pro ($29), or Studio ($79) tier.
3. Stripe Checkout.
4. Webhook activates subscription.

## User Stories
- As a non-technical photographer, I want to sign up, connect IG, upload photos, approve drafts via web UI — no terminal.
- As a privacy-conscious user, I want my Meta tokens encrypted and photos auto-deleted after publish.
- As a paying customer, I want a $15–30/mo subscription with sensible usage caps.

## Detailed Features
- **Stack**: Next.js or SvelteKit (web frontend), FastAPI/Django (API), Postgres, Redis (queue/cache), S3-compatible storage (Cloudflare R2 under the hood, abstracted from user).
- **Auth**: Clerk or Auth.js (managed); Stripe Customer ID linked.
- **Multi-tenancy**: row-level via `account_id` on every table.
- **Per-tenant encryption**: Meta token encrypted with libsodium + per-tenant DEK derived from KMS-stored master key.
- **Managed staging**: app uploads media to per-tenant R2 prefix; signed URLs with short TTL.
- **Upload methods**: web upload (HTML5 multi-file), LR plugin (per PRD 12), API (for advanced users).
- **Billing tiers**:
  - Hobby ($9/mo): 10 posts/mo, single account, 5GB storage.
  - Pro ($29/mo): 50 posts/mo, 3 accounts, 25GB storage, multi-destination (PRD 9).
  - Studio ($79/mo): unlimited posts, 10 accounts, 100GB storage, autonomous mode (PRD 10).
- **Admin dashboard**: support tools, observability (Grafana/Datadog).
- **Email notifications**: Postmark or Resend.

## Data Model

Major schema migration from SQLite to Postgres. All existing tables get `account_id` column. New tables:
```sql
CREATE TABLE accounts (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  email TEXT NOT NULL UNIQUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  stripe_customer_id TEXT UNIQUE,
  tier TEXT NOT NULL DEFAULT 'trial' CHECK (tier IN ('trial', 'hobby', 'pro', 'studio', 'churned')),
  trial_ends_at TIMESTAMPTZ
);

CREATE TABLE meta_connections (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  account_id UUID NOT NULL REFERENCES accounts(id),
  encrypted_token BYTEA NOT NULL,
  encryption_dek_version INTEGER NOT NULL,
  page_id TEXT NOT NULL,
  instagram_account_id TEXT NOT NULL,
  connected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  status TEXT NOT NULL
);
```

## CLI / API Contracts

Web app (Next.js):
- `GET  /api/account/me`
- `POST /api/connect/meta` (OAuth callback)
- `POST /api/drafts` (create from uploaded media)
- `GET  /api/drafts/{id}`
- `POST /api/drafts/{id}/publish`
- ... (full REST surface)

CLI continues to exist for local/self-hosted users; SaaS users mostly use web.

## Configuration

Cloud secrets (not in repo): Stripe keys, KMS, SMTP, R2 master credentials.

## Dependencies
- Next.js + React (web)
- FastAPI or Django (API)
- Postgres + alembic
- Redis
- Stripe SDK
- Clerk SDK
- Libsodium
- Cloudflare R2 + Workers KV

## Acceptance Criteria
- AC11.1: A new user can sign up, connect IG, upload 10 photos, draft a carousel, publish — under 10 minutes.
- AC11.2: Meta tokens encrypted at rest with per-tenant DEK; KMS rotated quarterly.
- AC11.3: Tenant isolation: pen-test confirms no cross-tenant data leakage.
- AC11.4: Stripe webhooks handle subscription start/cancel/payment-failed.
- AC11.5: 99.5% uptime SLO over 30 days post-launch.
- AC11.6: Per-tier caps enforced; over-quota requests refused with upgrade prompt.

## Edge Cases & Error Handling
- **Token revocation**: Meta token revoked externally — clear error in UI, re-auth flow.
- **Payment failure**: 3-day grace period before downgrade to trial.
- **Storage quota exceeded**: refuse upload with clear quota meter.
- **Tenant data export**: GDPR-mandated export endpoint.
- **Tenant deletion**: 30-day soft-delete then hard delete.

## Open Questions / Gaps ⚠️
- **G11.1**: **Meta App Review** — required for `instagram_content_publish` outside dev mode. ~2-month process, requires actual app review video, ToS, privacy policy. Hard blocker to public launch.
- **G11.2**: Shared Meta app vs per-user app — shared is simpler for users but requires App Review under our org name. Per-user requires users to create their own dev app. Recommend: shared, with App Review.
- **G11.3**: Legal: ToS, Privacy Policy, DPA, GDPR, CCPA. Need lawyer.
- **G11.4**: Pricing — travel photographers are price-sensitive; what's the right ceiling? Recommend: free trial, then $9/29/79 tiers. Validate via landing-page test.
- **G11.5**: Per-account staging storage at scale — could be expensive (R2 egress free, but CPU/operations costs).
- **G11.6**: Customer support burden — at scale, ticketing system, knowledge base, possibly support hire.
- **G11.7**: Marketing positioning vs Later, Buffer, Planoly — what's our angle? Recommend: "designed for travel photographers" (vertical focus).
- **G11.8**: Mobile app — table stakes for IG creator tools or skippable in v1? Skip in v1, build if traction.
- **G11.9**: Multi-account per user (e.g., personal + business IG) — required by Pro/Studio tiers.
- **G11.10**: Lightroom integration story — plugin is differentiator; Mobile users have no LR. How do we onboard mobile-first creators?

## Risks
- **R11.1**: Meta App Review rejection delays launch by months. Mitigation: start App Review process before code is done.
- **R11.2**: Customer acquisition cost too high to be profitable. Mitigation: niche down hard ("travel only"), content marketing.
- **R11.3**: Andy doesn't endorse the fork. Mitigation: open communication; respect the upstream license.
- **R11.4**: Single-developer SaaS fatigue — multi-month commitment. Mitigation: only pursue if Davey actually wants this; don't do "for fun."
- **R11.5**: Meta API changes break production. Mitigation: monitoring + incident response plan.

## Effort
**3–6 months**. This is a real product, not a feature. Breakdown:
- Month 1: Postgres migration, multi-tenant data layer, auth.
- Month 2: Web UI for full workflow.
- Month 3: Stripe + onboarding + Meta App Review start.
- Month 4: Beta with 10–20 friends.
- Month 5: Polish + App Review completion.
- Month 6: Public launch + support.

---

# PRD 12: Lightroom Plugin

## Goal
Build a Lightroom Classic plugin (Lua) that registers as a Publish Service inside Lightroom — the export panel shows "Post Relay" alongside "Hard Drive" / "Flickr," and selected photos flow into the queue automatically via a local daemon.

## Scope
- Lightroom Classic 12+ on macOS + Windows.
- Adobe's Publish Service API (gives queue + republish semantics).
- Talks to a local Post Relay daemon over HTTP (`localhost:8765`).
- Honors LR export settings (resolution, sharpening, color space).
- Installer command installs plugin to user's LR modules dir.

## Non-Goals
- Lightroom CC (cloud) — different API surface.
- Standalone export plugin without publish service (lower value).
- Cross-platform GUI inside LR (LR plugin UI is constrained; live with it).
- Adobe Marketplace distribution in v1 (manual install).

## User Flows

**Install:**
1. User runs `post-relay lightroom install-plugin`.
2. Installer copies `post-relay.lrdevplugin/` to `~/Library/Application Support/Adobe/Lightroom/Modules/` (macOS) or equivalent on Windows.
3. Installer prompts user to restart Lightroom.

**First publish:**
1. User opens Lightroom, sees "Post Relay" in Publish Services panel.
2. User configures: server URL (default `http://localhost:8765`), API key (generated by daemon).
3. User drags 5 photos onto Post Relay publish collection.
4. User clicks Publish.
5. LR exports photos to temp dir per export settings.
6. Plugin POSTs paths to `http://localhost:8765/lightroom/ingest`.
7. Daemon (must be running) creates/updates candidates.
8. Plugin updates published status in LR.

**Republish:**
1. User re-edits a photo in LR (changes crop or develop settings).
2. LR marks it as "modified — needs republish."
3. User clicks Publish again.
4. Plugin re-exports + POSTs.
5. Daemon updates existing draft media instead of duplicating.

## User Stories
- As a Lightroom-native photographer, I want to right-click a photo → Publish → Post Relay → it appears in my draft queue.
- As an export-conscious user, I want my LR export preset (1080x1350, sRGB, sharpening for screen) honored.
- As a publish-service user, I want re-edits to update existing drafts, not create duplicates.

## Detailed Features
- **Lua plugin** in `lightroom-plugin/post-relay.lrdevplugin/`:
  - `Info.lua` — metadata, version, supported LR versions.
  - `PostRelayPublishServiceProvider.lua` — main entry.
  - `PostRelayPublishSettings.lua` — settings UI.
  - `PostRelayHttp.lua` — HTTP client.
- **Local daemon** `src/post_relay/daemon.py`:
  - FastAPI on `127.0.0.1:8765` (configurable).
  - Endpoints: `/lightroom/ingest`, `/lightroom/status`, `/lightroom/handshake`.
  - PID lockfile.
  - Auto-start on system boot (optional).
- **API key authentication**: daemon generates a key on first start; plugin requires it.
- **Re-publish dedup**: match by `lightroom_image_id_local` (when PRD 2 is built) OR by source-file-hash.
- **Export settings respected**: LR exports per its own preset; plugin reads exported files.
- **Installer**: `post-relay lightroom install-plugin` copies files; `--uninstall` removes them.

## Data Model

Reuses PRD 2's `lightroom_connections`. New table for daemon ingest sessions:
```sql
CREATE TABLE lightroom_ingest_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL UNIQUE,
  started_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  ended_at DATETIME,
  photo_count INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL
);
```

## CLI / API Contracts

CLI:
```bash
# Install plugin into LR
.venv/bin/post-relay lightroom install-plugin
.venv/bin/post-relay lightroom uninstall-plugin

# Start/stop daemon
.venv/bin/post-relay daemon start
.venv/bin/post-relay daemon stop
.venv/bin/post-relay daemon status

# Show API key
.venv/bin/post-relay daemon api-key
```

HTTP endpoints (daemon):
```
POST /lightroom/handshake → returns daemon version, capabilities
POST /lightroom/ingest    → {session_id, photos: [{path, lr_image_id, ...}]}
GET  /lightroom/status?session_id=...  → ingest progress
```

## Configuration

`.env`:
```
POST_RELAY_DAEMON_PORT=8765
POST_RELAY_DAEMON_API_KEY=<generated>
```

LR plugin settings panel: server URL, API key.

## Dependencies
- FastAPI, uvicorn (daemon)
- Lua: Adobe Lightroom SDK (bundled with LR, free)

## Acceptance Criteria
- AC12.1: After install + restart, LR shows "Post Relay" in Publish Services.
- AC12.2: Publishing 5 photos creates a candidate group with 5 included media.
- AC12.3: Re-publishing a re-edited photo updates the existing draft media, not duplicates.
- AC12.4: Plugin works on LR Classic 12+ on macOS and Windows.
- AC12.5: Plugin code passes Adobe's basic plugin validation.
- AC12.6: Installer is idempotent and prints next steps.
- AC12.7: API key authentication prevents unauthorized ingest.

## Edge Cases & Error Handling
- **Daemon not running**: plugin shows clear "Daemon offline — run `post-relay daemon start`" error.
- **API key mismatch**: 401 with clear message.
- **Plugin / daemon version mismatch**: handshake refuses with upgrade prompt.
- **LR exports to non-default location**: plugin reads from LR's reported export path.
- **Photo deleted in LR after publish**: existing draft stays; orphan handling later.

## Open Questions / Gaps ⚠️
- **G12.1**: Plugin code signing — Adobe doesn't require for personal use, but Marketplace listing requires partnership. Distribute via GitHub Releases? Document install steps?
- **G12.2**: Cross-platform Lua path handling — test on Windows; LR's path conventions differ.
- **G12.3**: Daemon lifecycle: auto-start at boot (launchd/systemd) or on-demand? Recommend: on-demand for v1, document boot install for power users.
- **G12.4**: Plugin / daemon version compatibility — handshake protocol from day 1.
- **G12.5**: LR Classic 11 has some publish API differences from 12+. Drop LR 11 support? Recommend: yes, 12+.
- **G12.6**: How does this interact with PRD 2 (catalog reader)? Plugin pushes; catalog reader pulls. Are these complementary modes?
- **G12.7**: LR publish service collection deletion behavior — what happens to associated drafts?
- **G12.8**: What if user has multiple LR catalogs? Plugin runs per-catalog; daemon doesn't care.

## Risks
- **R12.1**: Adobe changes plugin SDK in future LR versions. Mitigation: pin tested versions in plugin Info.lua.
- **R12.2**: Plugin distribution friction — manual install discourages adoption. Mitigation: clean installer + screencast walkthrough.
- **R12.3**: Daemon must be running for publish to work. UX gotcha. Mitigation: clear messaging + optional auto-start.
- **R12.4**: LR's HTTP client (LrHttp) has timeout limits. Mitigation: chunk large publishes.

## Effort
**2–3 weeks**. Lua plugin ~5 days, daemon ~3 days, ingest path ~2 days, installer ~2 days, tests (Lua + Python) ~3 days, docs + screencast ~2 days.

---

# Cross-PRD Dependency Map

| PRD | Hard dependencies | Soft dependencies (better with) | Conflicts with |
|---|---|---|---|
| 1 LLM Captions | — | PRD 5 (vision for image context); PRD 7 (caption signals) | — |
| 2 Lightroom Native | — | — | — |
| 3 Terminal Inline | — | — | — |
| 4 Web UI | — | PRD 5 (vision scores in UI) | — |
| 5 Vision Scoring | — | PRD 7 (vision-as-signal); PRD 10 (escalation triggers) | — |
| 6 Tunnel | — | — | PRD 11 (SaaS subsumes) |
| 7 Insights Retrain | (insight data already collected) | PRD 5 (more signals) | — |
| 8 Reels | — | PRD 6 or R2 (need staging) | — |
| 9 Multi-destination | — | PRD 7 (per-platform learning) | — |
| 10 Autonomous | **PRD 1** (LLM), **PRD 7** (confidence) | PRD 5 (quality gates) | — |
| 11 SaaS | **PRD 4** (web UI), **PRD 12 or 2** (LR ingest), **PRD 6 or R2** (managed staging), **PRD 8** (reels common) | PRDs 1, 5, 7, 9, 10 (feature differentiators) | Pure local-first ethos |
| 12 LR Plugin | (daemon) | PRD 2 (shares LR metadata) | — |

**Reading**: Hard dependencies must ship first. Soft dependencies are quality-of-life multipliers. Conflicts indicate philosophical or scope tension.

---

# Decision Queue

**Before committing to a build order, you (Davey) should answer these.** Each affects multiple PRDs.

### Strategic
1. **Personal tool, friends, or SaaS?** Drives PRDs 11 + 6 + 4.
2. **How much fork-vs-upstream tension are you OK with?** Andy's design explicitly rejects PRD 10 (autonomous). PRD 11 (SaaS) requires major rebrand.
3. **Monthly LLM budget ceiling?** Drives PRDs 1, 10.
4. **Mac Studio idle compute use — yes/no?** Drives PRD 5 specifically.

### Technical
5. **LLM provider: Anthropic only, or multi-provider abstraction?** Drives PRD 1.
6. **Lightroom integration philosophy: catalog reader (PRD 2), plugin (PRD 12), or both?**
7. **Web UI framework preference: HTMX/Alpine (low ceremony) or React/Svelte (modern)?** Drives PRD 4 + 11.
8. **External binary deps acceptable: cloudflared, ffmpeg?** Drives PRDs 6, 8.
9. **Vision model: download-on-first-use (350MB+) or bundle?** Drives PRD 5.

### Product
10. **Multi-destination priority: Threads, Bluesky, Mastodon — all 3 or just one?** Drives PRD 9.
11. **Vision scoring: advisory only, or allowed to gate candidates?** Drives PRD 5 (and indirectly PRD 10).
12. **Autonomous mode: do you actually want it, or is human-in-loop fine?** Drives PRD 10.
13. **Reels: priority for content, or stay photos-first?** Drives PRD 8.

### Operational
14. **Comfortable maintaining a Lightroom plugin (Lua + Python) long-term?** Drives PRD 12.
15. **Do you have 200+ approved IG captions to bootstrap LLM voice few-shot?** Drives PRD 1 quality.
16. **What's your appetite for a 3-6 month SaaS build?** Drives PRD 11 entirely.

---

# Recommended Build Order (revised based on dependency map)

**If personal tool only:**
1. PRD 1 (LLM Captions) — 1–2 days, immediate quality lift.
2. PRD 3 (Terminal Inline) — 1 day, immediate UX lift.
3. PRD 6 (Tunnel) — 1 week, kills setup friction.
4. PRD 5 (Vision Scoring) — 2–3 weeks, the real differentiator.
5. PRD 7 (Insights Retraining) — 1–2 weeks, makes recommendations real.
6. PRD 4 (Web UI) — 1–2 weeks, big UX leap.
7. PRD 2 OR PRD 12 (Lightroom integration) — 3–4 days or 2–3 weeks.
8. PRD 8 (Reels) — 2 weeks, content unlock.
9. PRD 9 (Multi-destination) — 2–3 weeks, scope expansion.
10. PRD 10 (Autonomous) — 3–4 weeks, the ambitious play.

**Total for "personal tool with everything": ~3–4 months part-time.**

**If SaaS direction:**
- PRD 4 first (must have web UI for SaaS).
- PRD 11 (SaaS shell) as the long-running track.
- PRDs 1, 6, 8 in parallel as features for paid tiers.
- PRDs 5, 7, 9, 10 as differentiators / higher tier features.

**Total for SaaS launch: 3–6 months full focus.**

---

# Gaps that block building

These are the questions to answer **first** before any code:

1. **G1.1** — Davey's caption history: do you have enough approved IG captions to bootstrap LLM voice? If no, defer PRD 1 quality or seed with Andy's captions (if he agrees).
2. **G5.5** — Apple Silicon acceleration choice: torch MPS vs Core ML. Affects PRD 5 timeline.
3. **G6.2** — Cloudflare TryCloudflare URL stability across Meta polling. Smoke-test before committing to PRD 6.
4. **G11.1** — Meta App Review timing. If pursuing PRD 11, start review process immediately.
5. **G12.1** — Lightroom plugin distribution path. Marketplace requires Adobe partnership; GitHub Releases is OK for self-install.
6. **C1** — LLM provider lock-in. Affects PRDs 1, 10 architecture.
7. **C3** — Multi-tenancy intent. Affects PRDs 4, 6, 11 design from day 1.
8. **G10.9** — Is Andy on board with autonomous direction, or is PRD 10 fork-only?

Resolve these before deep design / build. They are decision-shape, not estimation-shape.

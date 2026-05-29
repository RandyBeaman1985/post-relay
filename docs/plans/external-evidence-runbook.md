# External Evidence Runbook

Use this runbook for the PRD criteria that cannot be honestly closed by local unit/integration tests alone.

## Artifact root

Default root: `artifacts/`

Bootstrap the non-secret local prerequisites first:

```bash
.venv/bin/post-relay acceptance bootstrap-local --project-root .
.venv/bin/post-relay acceptance readiness-status --project-root .
.venv/bin/post-relay acceptance next-steps --project-root . --artifact-root artifacts
```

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
```

Required fields:

- `ac1_status = PASS`
- `ac2_status = PASS`

### PRD 5

- `artifacts/vision-benchmark.json`
- Produced by:

```bash
.venv/bin/post-relay vision benchmark --model vit_b_32 --sample-size 1000 --config config/photo_sources.yaml --json-out artifacts/vision-benchmark.json --db data/post_relay.sqlite
```

Required fields:

- `ac5_2_status = PASS`

### PRD 6

- `artifacts/tunnel-smoke.json`
- Produced by:

```bash
.venv/bin/post-relay tunnel smoke --post-id 1 --provider cloudflared --json-out artifacts/tunnel-smoke.json --db data/post_relay.sqlite
```

Required fields:

- `ac6_1_status = PASS`

### PRD 8

- `artifacts/reel-validation.json`
- Produced by:

```bash
.venv/bin/post-relay meta validate-reel-publish --post-id 1 --from-tunnel --env-file .env --execute --json-out artifacts/reel-validation.json --db data/post_relay.sqlite
```

Required fields:

- `status = published`
- `meta_called = true`

### PRD 11

Structured external evidence expected:

- `artifacts/hosted-kms-audit.json`
- `artifacts/hosted-pen-test.json`
- `artifacts/hosted-uptime-summary.json`

Required fields:

- `ac11_2_status = PASS`
- `ac11_3_status = PASS`
- `ac11_5_status = PASS`

### PRD 12

Structured external evidence expected:

- `artifacts/lightroom-validation-macos.json`
- `artifacts/lightroom-validation-windows.json`
- `artifacts/adobe-plugin-validation.json`

Produced locally by:

```bash
.venv/bin/post-relay lightroom validate-plugin --json-out artifacts/adobe-plugin-validation.json
```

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

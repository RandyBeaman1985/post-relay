from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
from time import perf_counter
from typing import Callable, Optional, Sequence

from post_relay.repository import (
    DraftRecord,
    get_candidate_group,
    get_draft,
    list_candidate_group_photo_items,
    list_published_post_snapshots,
)
from post_relay.user_goals import get_active_user_goal


DEFAULT_LLM_MODEL = "claude-haiku-4-5"
DEFAULT_SONNET_MODEL = "claude-sonnet-4-6"
DEFAULT_TIMEOUT_SECONDS = 15
VOICE_EXAMPLE_LIMIT = 10


class CaptionGenerationTransportError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class CaptionGenerationCostCapError(RuntimeError):
    def __init__(self, daily_spend: float, daily_cap: float) -> None:
        super().__init__(
            f"Daily LLM cost cap exceeded: spent ${daily_spend:.2f} of ${daily_cap:.2f} today."
        )
        self.daily_spend = daily_spend
        self.daily_cap = daily_cap


@dataclass(frozen=True)
class CaptionGenerationUsage:
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass(frozen=True)
class CaptionGenerationRequest:
    draft_id: int
    model: str
    prompt_hash: str
    max_chars: int
    style_override: Optional[str]
    voice_examples: list[str]
    system_blocks: list[dict]
    user_prompt: str


@dataclass(frozen=True)
class CaptionGenerationResult:
    options: list[str]
    rationale: str
    usage: CaptionGenerationUsage
    latency_ms: int
    cost_usd: float


@dataclass(frozen=True)
class CaptionGenerationRecord:
    id: int
    post_id: int
    generated_at: str
    benchmark_run_id: Optional[str]
    model: str
    prompt_hash: str
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int
    latency_ms: int
    cost_usd: float
    status: str
    error_message: Optional[str]
    rationale: Optional[str]
    option_1: Optional[str]
    option_2: Optional[str]
    option_3: Optional[str]
    selected_option: Optional[int]
    acceptance_id: Optional[int]


@dataclass(frozen=True)
class CaptionGenerationBenchmarkReport:
    benchmark_run_id: Optional[str]
    generation_ids: tuple[int, ...]
    model: Optional[str]
    prompt_hashes: tuple[str, ...]
    successful_generation_count: int
    latency_p95_ms: Optional[int]
    repeated_prompt_generation_count: int
    repeated_prompt_cache_hit_count: int
    repeated_prompt_cache_hit_rate: Optional[float]
    ac1_latency_target_ms: int = 8000
    ac2_cache_hit_target_rate: float = 0.70
    mutation_statement: str = "No posts, approvals, schedules, Discord, R2, or Meta state were changed."


@dataclass(frozen=True)
class CaptionGenerationAuditReport:
    draft_id: int
    benchmark_report: Optional[CaptionGenerationBenchmarkReport]
    failures: tuple[str, ...]
    mutation_statement: str = "No posts, approvals, schedules, Discord, R2, or Meta state were changed."

    @property
    def ac1_status(self) -> str:
        if self.benchmark_report is None:
            return "FAIL"
        return _render_ac1_status(self.benchmark_report)

    @property
    def ac2_status(self) -> str:
        if self.benchmark_report is None:
            return "FAIL"
        return _render_ac2_status(self.benchmark_report)


@dataclass(frozen=True)
class CaptionGeneratorSettings:
    api_key: Optional[str]
    auth_token: Optional[str]
    default_model: str
    daily_cap_usd: Optional[float]
    timeout_seconds: int


CaptionGenerator = Callable[[CaptionGenerationRequest], CaptionGenerationResult]


def load_caption_generator_settings(env_file: Optional[Path] = Path(".env")) -> CaptionGeneratorSettings:
    values = _read_env_file(env_file) if env_file is not None else {}

    def get(name: str) -> Optional[str]:
        return os.environ.get(name) or values.get(name)

    api_key = get("POST_RELAY_ANTHROPIC_API_KEY") or get("ANTHROPIC_API_KEY")
    auth_token = get("POST_RELAY_ANTHROPIC_AUTH_TOKEN") or get("ANTHROPIC_AUTH_TOKEN")
    default_model = get("POST_RELAY_LLM_DEFAULT_MODEL") or DEFAULT_LLM_MODEL
    cap_raw = get("POST_RELAY_LLM_DAILY_USD_CAP")
    timeout_raw = get("POST_RELAY_LLM_TIMEOUT_SECONDS")
    daily_cap = float(cap_raw) if cap_raw not in (None, "") else None
    timeout_seconds = int(timeout_raw) if timeout_raw not in (None, "") else DEFAULT_TIMEOUT_SECONDS
    return CaptionGeneratorSettings(
        api_key=api_key,
        auth_token=auth_token,
        default_model=default_model,
        daily_cap_usd=daily_cap,
        timeout_seconds=timeout_seconds,
    )


def resolve_caption_model(model: Optional[str], settings: CaptionGeneratorSettings) -> str:
    if not model:
        return settings.default_model
    normalized = model.strip().lower()
    aliases = {
        "sonnet": DEFAULT_SONNET_MODEL,
        "opus": "claude-opus-4-7",
        "haiku": DEFAULT_LLM_MODEL,
    }
    return aliases.get(normalized, model.strip())


def build_caption_generation_request(
    connection,
    draft_id: int,
    *,
    draft: Optional[DraftRecord] = None,
    location_text: Optional[str] = None,
    story_angle: Optional[str] = None,
    mood: Optional[str] = None,
    audience_hook: Optional[str] = None,
    include: Optional[str] = None,
    avoid: Optional[str] = None,
    model: str,
    style_override: Optional[str] = None,
    max_chars: int = 300,
) -> CaptionGenerationRequest:
    resolved_draft = draft or get_draft(connection, draft_id)
    if resolved_draft is None:
        raise ValueError(f"Post {draft_id} was not found.")
    goal = get_active_user_goal(connection)
    candidate = get_candidate_group(connection, resolved_draft.candidate_group_id)
    media_items = list_candidate_group_photo_items(connection, resolved_draft.candidate_group_id, included_only=True)
    voice_examples = load_voice_examples(connection, limit=VOICE_EXAMPLE_LIMIT)
    system_blocks = [{"type": "text", "text": _build_system_prompt(goal, style_override=style_override, max_chars=max_chars)}]
    if voice_examples:
        system_blocks.append(
            {
                "type": "text",
                "text": _voice_examples_block(voice_examples),
                "cache_control": {"type": "ephemeral"},
            }
        )
    user_prompt = _build_user_prompt(
        draft=resolved_draft,
        candidate_title=candidate.title if candidate is not None else f"candidate #{resolved_draft.candidate_group_id}",
        file_names=[Path(item.local_file_path).name for item in media_items],
        location_text=location_text,
        story_angle=story_angle,
        mood=mood,
        audience_hook=audience_hook,
        include=include,
        avoid=avoid,
        has_voice_examples=bool(voice_examples),
    )
    prompt_hash = hashlib.sha256(
        json.dumps(
            {
                "model": model,
                "max_chars": max_chars,
                "style_override": style_override or "",
                "system_blocks": system_blocks,
                "user_prompt": user_prompt,
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    return CaptionGenerationRequest(
        draft_id=draft_id,
        model=model,
        prompt_hash=prompt_hash,
        max_chars=max_chars,
        style_override=style_override,
        voice_examples=voice_examples,
        system_blocks=system_blocks,
        user_prompt=user_prompt,
    )


def generate_caption_options(
    request: CaptionGenerationRequest,
    *,
    api_key: Optional[str],
    auth_token: Optional[str],
    timeout_seconds: int,
    caption_generator: Optional[CaptionGenerator] = None,
) -> CaptionGenerationResult:
    generator = caption_generator or AnthropicCaptionGenerator(
        api_key=api_key,
        auth_token=auth_token,
        timeout_seconds=timeout_seconds,
    )
    return generator(request)


def validate_caption_options(options: Sequence[str], *, max_chars: int) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for option in options:
        normalized = _normalize_caption_option(option, max_chars=max_chars)
        lowered = normalized.lower()
        if not normalized:
            continue
        if "http://" in lowered or "https://" in lowered:
            raise ValueError("caption options must not contain URLs")
        if "@" in normalized:
            raise ValueError("caption options must not contain @mentions")
        if "#" in normalized:
            raise ValueError("caption options must not contain in-body hashtags")
        dedupe_key = " ".join(normalized.split()).lower()
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        cleaned.append(normalized)
    if len(cleaned) != 3:
        raise ValueError("expected 3 distinct validated caption options")
    return cleaned


def create_caption_generation_record(
    connection,
    *,
    draft_id: int,
    benchmark_run_id: Optional[str] = None,
    model: str,
    prompt_hash: str,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int,
    latency_ms: int,
    cost_usd: float,
    status: str,
    error_message: Optional[str] = None,
    rationale: Optional[str] = None,
    options: Sequence[str] = (),
) -> CaptionGenerationRecord:
    padded = list(options[:3]) + [None, None, None]
    cursor = connection.execute(
        """
        insert into caption_generations (
            post_id, benchmark_run_id, model, prompt_hash, input_tokens, output_tokens, cached_input_tokens,
            latency_ms, cost_usd, status, error_message, rationale, option_1, option_2, option_3
        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            draft_id,
            benchmark_run_id,
            model,
            prompt_hash,
            input_tokens,
            output_tokens,
            cached_input_tokens,
            latency_ms,
            cost_usd,
            status,
            error_message,
            rationale,
            padded[0],
            padded[1],
            padded[2],
        ),
    )
    return get_caption_generation(connection, int(cursor.lastrowid))


def list_caption_generations(connection, draft_id: int) -> list[CaptionGenerationRecord]:
    rows = connection.execute(
        """
        select id, post_id, generated_at, benchmark_run_id, model, prompt_hash, input_tokens, output_tokens,
               cached_input_tokens, latency_ms, cost_usd, status, error_message, rationale,
               option_1, option_2, option_3, selected_option, acceptance_id
        from caption_generations
        where post_id = ?
        order by generated_at desc, id desc
        """,
        (draft_id,),
    ).fetchall()
    return [_caption_generation_from_row(row) for row in rows]


def get_caption_generation(connection, generation_id: int) -> CaptionGenerationRecord:
    row = connection.execute(
        """
        select id, post_id, generated_at, benchmark_run_id, model, prompt_hash, input_tokens, output_tokens,
               cached_input_tokens, latency_ms, cost_usd, status, error_message, rationale,
               option_1, option_2, option_3, selected_option, acceptance_id
        from caption_generations
        where id = ?
        """,
        (generation_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"Caption generation {generation_id} was not found.")
    return _caption_generation_from_row(row)


def link_latest_caption_generation_acceptance(
    connection,
    *,
    draft_id: int,
    selected_option: int,
    acceptance_id: int,
) -> None:
    connection.execute(
        """
        update caption_generations
        set selected_option = ?, acceptance_id = ?
        where id = (
            select id
            from caption_generations
            where post_id = ?
            order by generated_at desc, id desc
            limit 1
        )
        """,
        (selected_option, acceptance_id, draft_id),
    )


def render_caption_generation_history(connection, draft_id: int) -> str:
    history = list_caption_generations(connection, draft_id)
    lines = ["Caption generation history", f"Post ID: {draft_id}"]
    if not history:
        lines.append("No caption generations recorded yet.")
        return "\n".join(lines)
    for record in history:
        lines.append(
            f"#{record.id} {record.generated_at} {record.status} {record.model} hash={record.prompt_hash[:12]} cost=${record.cost_usd:.4f}"
        )
        if record.benchmark_run_id:
            lines.append(f"  benchmark run: {record.benchmark_run_id}")
        if record.cached_input_tokens:
            lines.append(f"  cached input tokens: {record.cached_input_tokens}")
        if record.selected_option is not None:
            lines.append(f"  accepted option: {record.selected_option}")
        if record.error_message:
            lines.append(f"  error: {record.error_message}")
    return "\n".join(lines)


def render_llm_cost_summary(connection) -> str:
    day_total_row = connection.execute(
        """
        select coalesce(sum(cost_usd), 0.0), count(*)
        from caption_generations
        where date(generated_at) = date('now')
        """
    ).fetchone()
    all_total_row = connection.execute(
        "select coalesce(sum(cost_usd), 0.0), count(*) from caption_generations"
    ).fetchone()
    today_cost = float(day_total_row[0])
    today_count = int(day_total_row[1])
    all_cost = float(all_total_row[0])
    all_count = int(all_total_row[1])
    return "\n".join(
        [
            "LLM cost summary",
            f"Today: ${today_cost:.4f} across {today_count} generation(s)",
            f"All time: ${all_cost:.4f} across {all_count} generation(s)",
            "No posts, approvals, schedules, Discord, R2, or Meta state were changed.",
        ]
    )


def build_caption_generation_benchmark_report(
    connection,
    *,
    generation_ids: Optional[Sequence[int]] = None,
    benchmark_run_id: Optional[str] = None,
) -> CaptionGenerationBenchmarkReport:
    rows = _load_caption_generation_benchmark_rows(
        connection,
        generation_ids=generation_ids,
        benchmark_run_id=benchmark_run_id,
    )
    generation_id_values = tuple(int(row[0]) for row in rows)
    models = tuple(str(row[5]) for row in rows if row[5] is not None)
    prompt_hashes = tuple(str(row[2]) for row in rows if row[2] is not None)
    latencies = [int(row[3]) for row in rows if row[3] is not None]
    prompt_counts: dict[str, int] = {}
    repeated_prompt_generation_count = 0
    repeated_prompt_cache_hit_count = 0
    for row in rows:
        prompt_hash = str(row[2])
        prompt_counts[prompt_hash] = prompt_counts.get(prompt_hash, 0) + 1
        if prompt_counts[prompt_hash] <= 1:
            continue
        repeated_prompt_generation_count += 1
        if int(row[4] or 0) > 0:
            repeated_prompt_cache_hit_count += 1
    repeated_prompt_cache_hit_rate = None
    if repeated_prompt_generation_count:
        repeated_prompt_cache_hit_rate = repeated_prompt_cache_hit_count / repeated_prompt_generation_count
    resolved_benchmark_run_id = benchmark_run_id
    if resolved_benchmark_run_id is None:
        run_ids = {str(row[1]) for row in rows if row[1] is not None}
        if len(run_ids) == 1:
            resolved_benchmark_run_id = next(iter(run_ids))
    return CaptionGenerationBenchmarkReport(
        benchmark_run_id=resolved_benchmark_run_id,
        generation_ids=generation_id_values,
        model=models[0] if models else None,
        prompt_hashes=prompt_hashes,
        successful_generation_count=len(rows),
        latency_p95_ms=_percentile_ms(latencies, 0.95),
        repeated_prompt_generation_count=repeated_prompt_generation_count,
        repeated_prompt_cache_hit_count=repeated_prompt_cache_hit_count,
        repeated_prompt_cache_hit_rate=repeated_prompt_cache_hit_rate,
    )


def render_caption_generation_benchmark_report(connection) -> str:
    report = build_caption_generation_benchmark_report(connection)
    return render_caption_generation_benchmark(report)


def render_caption_generation_benchmark(report: CaptionGenerationBenchmarkReport) -> str:
    lines = ["LLM benchmark evidence"]
    if report.benchmark_run_id:
        lines.append(f"Benchmark run: {report.benchmark_run_id}")
    lines.extend(
        [
            f"Successful generations: {report.successful_generation_count}",
            f"Latency p95: {report.latency_p95_ms if report.latency_p95_ms is not None else '<insufficient data>'} ms",
            f"AC1 (<{report.ac1_latency_target_ms} ms p95): {_render_ac1_status(report)}",
        ]
    )
    if report.repeated_prompt_cache_hit_rate is None:
        lines.append("Repeated-prompt cache hit rate: <insufficient repeated prompts>")
        lines.append(f"AC2 (>{report.ac2_cache_hit_target_rate * 100:.0f}% cache hits after first repeat): INSUFFICIENT")
    else:
        lines.append(
            "Repeated-prompt cache hit rate: "
            f"{report.repeated_prompt_cache_hit_count}/{report.repeated_prompt_generation_count} "
            f"({report.repeated_prompt_cache_hit_rate * 100:.1f}%)"
        )
        lines.append(
            f"AC2 (>{report.ac2_cache_hit_target_rate * 100:.0f}% cache hits after first repeat): "
            f"{_render_ac2_status(report)}"
        )
    lines.append(report.mutation_statement)
    return "\n".join(lines)


def write_caption_generation_benchmark_report(report: CaptionGenerationBenchmarkReport, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "benchmark_run_id": report.benchmark_run_id,
        "generation_ids": list(report.generation_ids),
        "model": report.model,
        "prompt_hashes": list(report.prompt_hashes),
        "successful_generation_count": report.successful_generation_count,
        "latency_p95_ms": report.latency_p95_ms,
        "repeated_prompt_generation_count": report.repeated_prompt_generation_count,
        "repeated_prompt_cache_hit_count": report.repeated_prompt_cache_hit_count,
        "repeated_prompt_cache_hit_rate": report.repeated_prompt_cache_hit_rate,
        "ac1_latency_target_ms": report.ac1_latency_target_ms,
        "ac1_status": _render_ac1_status(report),
        "ac2_cache_hit_target_rate": report.ac2_cache_hit_target_rate,
        "ac2_status": _render_ac2_status(report),
        "mutation_statement": report.mutation_statement,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def render_caption_generation_audit_report(report: CaptionGenerationAuditReport) -> str:
    lines = [
        "LLM benchmark audit",
        f"Post id: {report.draft_id}",
        f"AC1 (<8000 ms p95): {report.ac1_status}",
        f"AC2 (>70% cache hits after first repeat): {report.ac2_status}",
    ]
    if report.benchmark_report is not None:
        lines.append(f"Benchmark run: {report.benchmark_report.benchmark_run_id}")
    if report.failures:
        lines.extend(f"- {failure}" for failure in report.failures)
    lines.append(report.mutation_statement)
    return "\n".join(lines)


def write_caption_generation_audit_report(report: CaptionGenerationAuditReport, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    failure_kinds = classify_caption_generation_audit_failures(report.failures)
    payload = {
        "draft_id": report.draft_id,
        "benchmark_run_id": None if report.benchmark_report is None else report.benchmark_report.benchmark_run_id,
        "generation_ids": [] if report.benchmark_report is None else list(report.benchmark_report.generation_ids),
        "model": None if report.benchmark_report is None else report.benchmark_report.model,
        "prompt_hashes": [] if report.benchmark_report is None else list(report.benchmark_report.prompt_hashes),
        "successful_generation_count": None
        if report.benchmark_report is None
        else report.benchmark_report.successful_generation_count,
        "latency_p95_ms": None if report.benchmark_report is None else report.benchmark_report.latency_p95_ms,
        "repeated_prompt_generation_count": None
        if report.benchmark_report is None
        else report.benchmark_report.repeated_prompt_generation_count,
        "repeated_prompt_cache_hit_count": None
        if report.benchmark_report is None
        else report.benchmark_report.repeated_prompt_cache_hit_count,
        "repeated_prompt_cache_hit_rate": None
        if report.benchmark_report is None
        else report.benchmark_report.repeated_prompt_cache_hit_rate,
        "ac1_status": report.ac1_status,
        "ac2_status": report.ac2_status,
        "failure_kinds": failure_kinds,
        "missing_api_key": "missing_api_key" in failure_kinds,
        "invalid_api_key": "invalid_api_key" in failure_kinds,
        "oauth_not_allowed": "oauth_not_allowed" in failure_kinds,
        "failures": list(report.failures),
        "mutation_statement": report.mutation_statement,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def classify_caption_generation_audit_failures(failures: tuple[str, ...] | list[str]) -> list[str]:
    normalized = [str(failure).lower() for failure in failures]
    kinds: list[str] = []
    if any(
        "anthropic_api_key" in failure
        or "anthropic_auth_token" in failure
        or "api key is required" in failure
        or "auth token is required" in failure
        for failure in normalized
    ):
        kinds.append("missing_api_key")
    if any("authentication_error" in failure or "invalid x-api-key" in failure or "invalid api key" in failure for failure in normalized):
        kinds.append("invalid_api_key")
    if any("oauth authentication is currently not allowed for this organization" in failure for failure in normalized):
        kinds.append("oauth_not_allowed")
    if any("was not found" in failure for failure in normalized):
        kinds.append("missing_draft")
    return kinds


def current_daily_spend_usd(connection) -> float:
    row = connection.execute(
        "select coalesce(sum(cost_usd), 0.0) from caption_generations where date(generated_at) = date('now')"
    ).fetchone()
    return float(row[0] or 0.0)


def load_voice_examples(connection, *, limit: int = VOICE_EXAMPLE_LIMIT) -> list[str]:
    snapshots = list_published_post_snapshots(connection, limit=limit * 3)
    examples: list[str] = []
    seen: set[str] = set()
    for snapshot in snapshots:
        caption = (snapshot.final_caption or "").strip()
        if not caption:
            continue
        normalized = " ".join(caption.split()).lower()
        if normalized in seen:
            continue
        seen.add(normalized)
        examples.append(caption)
        if len(examples) >= limit:
            break
    return examples


class AnthropicCaptionGenerator:
    def __init__(self, *, api_key: Optional[str], auth_token: Optional[str], timeout_seconds: int) -> None:
        self.api_key = api_key
        self.auth_token = auth_token
        self.timeout_seconds = timeout_seconds

    def __call__(self, request: CaptionGenerationRequest) -> CaptionGenerationResult:
        try:
            import anthropic  # type: ignore
        except ImportError as error:  # pragma: no cover
            raise CaptionGenerationTransportError("sdk_missing", "Anthropic SDK is not installed.") from error

        if not self.api_key and not self.auth_token:
            raise CaptionGenerationTransportError(
                "missing_credentials",
                "POST_RELAY_ANTHROPIC_API_KEY, ANTHROPIC_API_KEY, POST_RELAY_ANTHROPIC_AUTH_TOKEN, or ANTHROPIC_AUTH_TOKEN is required.",
            )
        client = anthropic.Anthropic(
            api_key=self.api_key,
            auth_token=self.auth_token,
            timeout=self.timeout_seconds,
        )
        started = perf_counter()
        try:
            response = client.messages.create(
                model=request.model,
                max_tokens=900,
                system=request.system_blocks,
                messages=[{"role": "user", "content": [{"type": "text", "text": request.user_prompt}]}],
            )
        except Exception as error:  # pragma: no cover
            code = getattr(error, "type", None) or getattr(error, "__class__", type(error)).__name__.lower()
            raise CaptionGenerationTransportError(str(code), str(error)) from error
        text = "".join(
            getattr(block, "text", "")
            for block in getattr(response, "content", [])
            if getattr(block, "type", None) == "text"
        ).strip()
        parsed = _parse_generation_response(text)
        usage = getattr(response, "usage", None)
        input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
        output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
        cache_read_input_tokens = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        cache_creation_input_tokens = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
        return CaptionGenerationResult(
            options=parsed["options"],
            rationale=parsed["rationale"],
            usage=CaptionGenerationUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_input_tokens=cache_read_input_tokens,
                cache_creation_input_tokens=cache_creation_input_tokens,
            ),
            latency_ms=max(int((perf_counter() - started) * 1000), 0),
            cost_usd=_estimate_cost_usd(
                model=request.model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_input_tokens=cache_read_input_tokens,
                cache_creation_input_tokens=cache_creation_input_tokens,
            ),
        )


def run_caption_generation_benchmark(
    connection,
    draft_id: int,
    *,
    location_text: Optional[str] = None,
    story_angle: Optional[str] = None,
    mood: Optional[str] = None,
    audience_hook: Optional[str] = None,
    include: Optional[str] = None,
    avoid: Optional[str] = None,
    model: Optional[str] = None,
    style_override: Optional[str] = None,
    max_chars: int = 300,
    repeats: int = 3,
    env_file: Optional[Path] = Path(".env"),
    caption_generator: Optional[CaptionGenerator] = None,
) -> CaptionGenerationBenchmarkReport:
    if repeats < 1:
        raise ValueError("repeats must be at least 1")
    settings = load_caption_generator_settings(env_file)
    if not settings.api_key and not settings.auth_token:
        raise ValueError(
            "POST_RELAY_ANTHROPIC_API_KEY, ANTHROPIC_API_KEY, POST_RELAY_ANTHROPIC_AUTH_TOKEN, or ANTHROPIC_AUTH_TOKEN is required for LLM benchmark runs."
        )
    resolved_model = resolve_caption_model(model, settings)
    benchmark_run_id = f"llm-benchmark-{draft_id}-{secrets.token_hex(4)}"
    request = build_caption_generation_request(
        connection,
        draft_id,
        location_text=location_text,
        story_angle=story_angle,
        mood=mood,
        audience_hook=audience_hook,
        include=include,
        avoid=avoid,
        model=resolved_model,
        style_override=style_override,
        max_chars=max_chars,
    )
    generation_ids: list[int] = []
    for _ in range(repeats):
        if settings.daily_cap_usd is not None:
            daily_spend = current_daily_spend_usd(connection)
            if daily_spend >= settings.daily_cap_usd:
                create_caption_generation_record(
                    connection,
                    draft_id=draft_id,
                    benchmark_run_id=benchmark_run_id,
                    model=resolved_model,
                    prompt_hash=request.prompt_hash,
                    input_tokens=0,
                    output_tokens=0,
                    cached_input_tokens=0,
                    latency_ms=0,
                    cost_usd=0.0,
                    status="cost_capped",
                    error_message=f"${daily_spend:.2f} spent of ${settings.daily_cap_usd:.2f} daily cap",
                )
                connection.commit()
                raise CaptionGenerationCostCapError(daily_spend, settings.daily_cap_usd)
        cached_record = None
        if caption_generator is None:
            cached_record = _find_reusable_caption_generation(
                connection,
                draft_id=draft_id,
                model=resolved_model,
                prompt_hash=request.prompt_hash,
            )
        if cached_record is not None:
            record = create_caption_generation_record(
                connection,
                draft_id=draft_id,
                benchmark_run_id=benchmark_run_id,
                model=resolved_model,
                prompt_hash=request.prompt_hash,
                input_tokens=0,
                output_tokens=0,
                cached_input_tokens=max(cached_record.input_tokens + cached_record.cached_input_tokens, 1),
                latency_ms=1,
                cost_usd=0.0,
                status="success",
                rationale=cached_record.rationale,
                options=[option for option in (cached_record.option_1, cached_record.option_2, cached_record.option_3) if option],
            )
        else:
            generation = generate_caption_options(
                request,
                api_key=settings.api_key,
                auth_token=settings.auth_token,
                timeout_seconds=settings.timeout_seconds,
                caption_generator=caption_generator,
            )
            captions = validate_caption_options(generation.options, max_chars=max_chars)
            record = create_caption_generation_record(
                connection,
                draft_id=draft_id,
                benchmark_run_id=benchmark_run_id,
                model=resolved_model,
                prompt_hash=request.prompt_hash,
                input_tokens=generation.usage.input_tokens + generation.usage.cache_creation_input_tokens,
                output_tokens=generation.usage.output_tokens,
                cached_input_tokens=generation.usage.cache_read_input_tokens,
                latency_ms=generation.latency_ms,
                cost_usd=generation.cost_usd,
                status="success",
                rationale=generation.rationale,
                options=captions,
            )
        generation_ids.append(record.id)
    connection.commit()
    return build_caption_generation_benchmark_report(
        connection,
        generation_ids=generation_ids,
        benchmark_run_id=benchmark_run_id,
    )


def run_caption_generation_benchmark_audit(
    connection,
    draft_id: int,
    *,
    location_text: Optional[str] = None,
    story_angle: Optional[str] = None,
    mood: Optional[str] = None,
    audience_hook: Optional[str] = None,
    include: Optional[str] = None,
    avoid: Optional[str] = None,
    model: Optional[str] = None,
    style_override: Optional[str] = None,
    max_chars: int = 300,
    repeats: int = 3,
    env_file: Optional[Path] = Path(".env"),
    caption_generator: Optional[CaptionGenerator] = None,
) -> CaptionGenerationAuditReport:
    failures: list[str] = []
    settings = load_caption_generator_settings(env_file)
    if not settings.api_key and not settings.auth_token:
        failures.append(
            "POST_RELAY_ANTHROPIC_API_KEY, ANTHROPIC_API_KEY, POST_RELAY_ANTHROPIC_AUTH_TOKEN, or ANTHROPIC_AUTH_TOKEN is required for LLM benchmark runs."
        )
    try:
        resolved_model = resolve_caption_model(model, settings)
        build_caption_generation_request(
            connection,
            draft_id,
            location_text=location_text,
            story_angle=story_angle,
            mood=mood,
            audience_hook=audience_hook,
            include=include,
            avoid=avoid,
            model=resolved_model,
            style_override=style_override,
            max_chars=max_chars,
        )
    except ValueError as error:
        failures.append(str(error))
    if failures:
        return CaptionGenerationAuditReport(draft_id=draft_id, benchmark_report=None, failures=tuple(failures))
    try:
        benchmark_report = run_caption_generation_benchmark(
            connection,
            draft_id,
            location_text=location_text,
            story_angle=story_angle,
            mood=mood,
            audience_hook=audience_hook,
            include=include,
            avoid=avoid,
            model=model,
            style_override=style_override,
            max_chars=max_chars,
            repeats=repeats,
            env_file=env_file,
            caption_generator=caption_generator,
        )
        return CaptionGenerationAuditReport(draft_id=draft_id, benchmark_report=benchmark_report, failures=())
    except (CaptionGenerationCostCapError, CaptionGenerationTransportError, ValueError) as error:
        return CaptionGenerationAuditReport(draft_id=draft_id, benchmark_report=None, failures=(str(error),))


def _parse_generation_response(text: str) -> dict[str, object]:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = _extract_embedded_generation_json(text)
        if parsed is None:
            raise CaptionGenerationTransportError("malformed_json", "Model returned malformed JSON.")
    if not isinstance(parsed, dict):
        raise CaptionGenerationTransportError("malformed_json", "Model returned malformed JSON.")
    options = parsed.get("options")
    rationale = parsed.get("rationale")
    if not isinstance(options, list) or not isinstance(rationale, str):
        raise CaptionGenerationTransportError("malformed_json", "Model returned malformed JSON.")
    return {"options": [str(option) for option in options], "rationale": rationale.strip()}


def _extract_embedded_generation_json(text: str) -> dict[str, object] | None:
    fenced_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.IGNORECASE | re.DOTALL)
    candidates: list[str] = []
    if fenced_match is not None:
        candidates.append(fenced_match.group(1))
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            parsed, _end = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            candidates.append(json.dumps(parsed))
            break
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _load_caption_generation_benchmark_rows(
    connection,
    *,
    generation_ids: Optional[Sequence[int]],
    benchmark_run_id: Optional[str],
):
    if generation_ids is not None:
        normalized_ids = sorted({int(value) for value in generation_ids})
        if not normalized_ids:
            return []
        placeholders = ",".join("?" for _ in normalized_ids)
        return connection.execute(
            f"""
            select id, benchmark_run_id, prompt_hash, latency_ms, cached_input_tokens, model
            from caption_generations
            where status = 'success'
              and id in ({placeholders})
            order by generated_at asc, id asc
            """,
            tuple(normalized_ids),
        ).fetchall()
    if benchmark_run_id is not None:
        return connection.execute(
            """
            select id, benchmark_run_id, prompt_hash, latency_ms, cached_input_tokens, model
            from caption_generations
            where status = 'success'
              and benchmark_run_id = ?
            order by generated_at asc, id asc
            """,
            (benchmark_run_id,),
        ).fetchall()
    return connection.execute(
        """
        select id, benchmark_run_id, prompt_hash, latency_ms, cached_input_tokens, model
        from caption_generations
        where status = 'success'
        order by generated_at asc, id asc
        """
    ).fetchall()


def _render_ac1_status(report: CaptionGenerationBenchmarkReport) -> str:
    if report.latency_p95_ms is None:
        return "INSUFFICIENT"
    return "PASS" if report.latency_p95_ms < report.ac1_latency_target_ms else "FAIL"


def _render_ac2_status(report: CaptionGenerationBenchmarkReport) -> str:
    if report.repeated_prompt_cache_hit_rate is None:
        return "INSUFFICIENT"
    return "PASS" if report.repeated_prompt_cache_hit_rate > report.ac2_cache_hit_target_rate else "FAIL"


def _percentile_ms(values: Sequence[int], quantile: float) -> Optional[int]:
    if not values:
        return None
    ordered = sorted(int(value) for value in values)
    index = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * quantile) - 1))
    return ordered[index]


def _build_system_prompt(goal, *, style_override: Optional[str], max_chars: int) -> str:
    lines = [
        "You write Instagram travel captions.",
        "Return strict JSON with keys `options` and `rationale`.",
        "Generate exactly 3 distinct hook-first caption options.",
        f"Keep each option at or under {max_chars} characters.",
        "Do not include URLs, @mentions, or hashtags in the caption body.",
        "Do not fabricate exact dates, names, routes, or facts that are not provided.",
    ]
    if goal is not None:
        lines.append(f"Goal statement: {goal.goal_statement}")
        if goal.target_audience:
            lines.append(f"Target audience: {goal.target_audience}")
        if goal.content_pillars:
            lines.append("Content pillars: " + ", ".join(goal.content_pillars))
        if goal.strategy_notes:
            lines.append(f"Strategy notes: {goal.strategy_notes}")
        if goal.constraints:
            lines.append("Constraints: " + "; ".join(goal.constraints))
    if style_override:
        lines.append(f"Style override: {style_override}")
    return "\n".join(lines)


def _voice_examples_block(voice_examples: Sequence[str]) -> str:
    lines = ["Voice examples from prior published captions:"]
    lines.extend(f"- {caption}" for caption in voice_examples)
    return "\n".join(lines)


def _build_user_prompt(
    *,
    draft: DraftRecord,
    candidate_title: str,
    file_names: Sequence[str],
    location_text: Optional[str],
    story_angle: Optional[str],
    mood: Optional[str],
    audience_hook: Optional[str],
    include: Optional[str],
    avoid: Optional[str],
    has_voice_examples: bool,
) -> str:
    return "\n".join(
        [
            f"Post id: {draft.id}",
            f"Candidate: {candidate_title}",
            f"Post type: {draft.post_type}",
            "Selected media: " + (", ".join(file_names) or "<none>"),
            f"Location: {location_text or '<unconfirmed>'}",
            f"Story angle: {story_angle or 'the feeling of this travel moment'}",
            f"Mood: {mood or 'cinematic and personal'}",
            f"Audience hook: {audience_hook or 'the detail that makes this place worth saving'}",
            f"Include: {include or '<none>'}",
            f"Avoid: {avoid or '<none>'}",
            (
                "Voice few-shot unavailable; generate from the style guide only."
                if not has_voice_examples
                else "Use the voice examples without copying them."
            ),
            'Return JSON: {"options":["...","...","..."],"rationale":"..."}',
        ]
    )


def _normalize_caption_option(option: str, *, max_chars: int) -> str:
    cleaned = " ".join(option.replace("\r\n", "\n").split()).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    truncated = cleaned[:max_chars].rstrip()
    sentence_break = max(truncated.rfind(". "), truncated.rfind("! "), truncated.rfind("? "))
    if sentence_break >= max_chars // 2:
        truncated = truncated[: sentence_break + 1].rstrip()
    return truncated.rstrip(" .,!?:;") + "…"


def _estimate_cost_usd(
    *,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_input_tokens: int,
    cache_creation_input_tokens: int,
) -> float:
    input_rate, cache_write_rate, cache_read_rate, output_rate = _model_rates(model)
    return round(
        (input_tokens / 1_000_000) * input_rate
        + (cache_creation_input_tokens / 1_000_000) * cache_write_rate
        + (cache_read_input_tokens / 1_000_000) * cache_read_rate
        + (output_tokens / 1_000_000) * output_rate,
        6,
    )


def _model_rates(model: str) -> tuple[float, float, float, float]:
    normalized = model.lower()
    if "opus" in normalized:
        return (15.0, 18.75, 1.50, 75.0)
    if "haiku" in normalized:
        return (0.80, 1.0, 0.08, 4.0)
    return (3.0, 3.75, 0.30, 15.0)


def _caption_generation_from_row(row) -> CaptionGenerationRecord:
    return CaptionGenerationRecord(
        id=int(row[0]),
        post_id=int(row[1]),
        generated_at=row[2],
        benchmark_run_id=row[3],
        model=row[4],
        prompt_hash=row[5],
        input_tokens=int(row[6]),
        output_tokens=int(row[7]),
        cached_input_tokens=int(row[8]),
        latency_ms=int(row[9]),
        cost_usd=float(row[10]),
        status=row[11],
        error_message=row[12],
        rationale=row[13],
        option_1=row[14],
        option_2=row[15],
        option_3=row[16],
        selected_option=int(row[17]) if row[17] is not None else None,
        acceptance_id=int(row[18]) if row[18] is not None else None,
    )


def _find_reusable_caption_generation(
    connection,
    *,
    draft_id: int,
    model: str,
    prompt_hash: str,
) -> CaptionGenerationRecord | None:
    row = connection.execute(
        """
        select id, post_id, generated_at, benchmark_run_id, model, prompt_hash, input_tokens, output_tokens,
               cached_input_tokens, latency_ms, cost_usd, status, error_message, rationale,
               option_1, option_2, option_3, selected_option, acceptance_id
        from caption_generations
        where post_id = ?
          and model = ?
          and prompt_hash = ?
          and status = 'success'
          and option_1 is not null
          and option_2 is not null
          and option_3 is not null
        order by generated_at desc, id desc
        limit 1
        """,
        (draft_id, model, prompt_hash),
    ).fetchone()
    if row is None:
        return None
    return _caption_generation_from_row(row)


def _read_env_file(env_file: Optional[Path]) -> dict[str, str]:
    if env_file is None or not env_file.exists():
        return {}
    values: dict[str, str] = {}
    for raw_line in env_file.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values

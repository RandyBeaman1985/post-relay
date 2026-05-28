from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
import re
import time
from typing import Optional, Protocol, Sequence

from post_relay.repository import (
    CaptionGenerationRecord,
    CandidateGroupPhotoItemRecord,
    DraftRecord,
    create_caption_generation,
    list_published_post_snapshots,
    sum_caption_generation_cost_today,
)
from post_relay.user_goals import get_active_user_goal


DEFAULT_LLM_MODEL = "claude-sonnet-4-6"
MODEL_ALIASES = {
    "sonnet": DEFAULT_LLM_MODEL,
    "opus": "claude-opus-4-7",
    "haiku": "claude-haiku-4-5",
}
MODEL_PRICING_PER_MILLION = {
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-opus-4-7": (15.0, 75.0),
    "claude-haiku-4-5": (0.8, 4.0),
}

URL_RE = re.compile(r"https?://|www\.", re.IGNORECASE)
MENTION_RE = re.compile(r"(?<!\w)@\w+")
HASHTAG_RE = re.compile(r"(?<!\w)#\w+")


class CaptionGenerationUnavailable(RuntimeError):
    pass


class DailyCostCapExceeded(RuntimeError):
    pass


@dataclass(frozen=True)
class CaptionGenerationRequest:
    post_id: int
    model: str
    prompt_hash: str
    system_prompt: str
    user_prompt: str
    voice_examples: list[str]
    goal_brief: str
    max_chars: int
    style: Optional[str]
    cache_control_enabled: bool = True


@dataclass(frozen=True)
class CaptionGenerationResult:
    options: list[str]
    rationale: str
    model: str
    prompt_hash: str
    generation_id: Optional[int]
    warning: Optional[str] = None


class CaptionLlmClient(Protocol):
    def generate(self, request: CaptionGenerationRequest) -> dict:
        ...


class AnthropicCaptionClient:
    def __init__(self, api_key: str, *, timeout_seconds: float):
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds

    def generate(self, request: CaptionGenerationRequest) -> dict:
        try:
            from anthropic import Anthropic
        except ImportError as error:
            raise CaptionGenerationUnavailable("Anthropic SDK is not installed") from error

        client = Anthropic(api_key=self.api_key, timeout=self.timeout_seconds)
        few_shot_text = "\n\n".join(f"- {caption}" for caption in request.voice_examples)
        content = []
        if few_shot_text:
            content.append(
                {
                    "type": "text",
                    "text": "Approved caption examples:\n" + few_shot_text,
                    "cache_control": {"type": "ephemeral"},
                }
            )
        content.append({"type": "text", "text": request.user_prompt})
        response = client.messages.create(
            model=request.model,
            max_tokens=900,
            temperature=0.7,
            system=request.system_prompt,
            messages=[{"role": "user", "content": content}],
        )
        text = "\n".join(
            block.text for block in getattr(response, "content", []) if getattr(block, "type", "") == "text"
        )
        payload = json.loads(text)
        usage = getattr(response, "usage", None)
        return {
            "options": payload.get("options", []),
            "rationale": payload.get("rationale", ""),
            "input_tokens": getattr(usage, "input_tokens", 0) if usage is not None else 0,
            "output_tokens": getattr(usage, "output_tokens", 0) if usage is not None else 0,
            "cached_input_tokens": getattr(usage, "cache_read_input_tokens", 0) if usage is not None else 0,
            "model": request.model,
        }


def resolve_model(model: Optional[str]) -> str:
    requested = (model or os.getenv("POST_RELAY_LLM_DEFAULT_MODEL") or DEFAULT_LLM_MODEL).strip()
    return MODEL_ALIASES.get(requested, requested)


def generate_llm_captions(
    connection,
    draft: DraftRecord,
    media_items: Sequence[CandidateGroupPhotoItemRecord],
    *,
    location_text: Optional[str],
    story_angle: Optional[str],
    mood: Optional[str],
    audience_hook: Optional[str],
    include: Optional[str],
    avoid: Optional[str],
    model: Optional[str],
    style: Optional[str],
    max_chars: int,
    llm_client: Optional[CaptionLlmClient] = None,
) -> CaptionGenerationResult:
    resolved_model = resolve_model(model)
    request = build_caption_generation_request(
        connection,
        draft,
        media_items,
        location_text=location_text,
        story_angle=story_angle,
        mood=mood,
        audience_hook=audience_hook,
        include=include,
        avoid=avoid,
        model=resolved_model,
        style=style,
        max_chars=max_chars,
    )
    _enforce_daily_cost_cap(connection, draft.id, resolved_model, request.prompt_hash)
    try:
        client = llm_client or _client_from_env()
    except Exception as error:
        generation = _record_error(
            connection,
            post_id=draft.id,
            model=resolved_model,
            prompt_hash=request.prompt_hash,
            status="api_error",
            error_message=_sanitize_error(error),
        )
        connection.commit()
        raise CaptionGenerationUnavailable(generation.error_message or "LLM generation failed") from error
    started = time.monotonic()
    try:
        response = client.generate(request)
    except Exception as error:
        generation = _record_error(
            connection,
            post_id=draft.id,
            model=resolved_model,
            prompt_hash=request.prompt_hash,
            status="api_error",
            error_message=_sanitize_error(error),
        )
        connection.commit()
        raise CaptionGenerationUnavailable(generation.error_message or "LLM generation failed") from error
    latency_ms = int((time.monotonic() - started) * 1000)
    raw_options = [str(option).strip() for option in response.get("options", []) if str(option).strip()]
    options = validate_caption_options(raw_options, max_chars=max_chars)
    status = "success" if options else "validation_failed"
    input_tokens = int(response.get("input_tokens") or 0)
    output_tokens = int(response.get("output_tokens") or 0)
    cached_input_tokens = int(response.get("cached_input_tokens") or 0)
    cost_usd = _estimate_cost_usd(resolved_model, input_tokens, output_tokens)
    generation = record_caption_generation(
        connection,
        post_id=draft.id,
        model=str(response.get("model") or resolved_model),
        prompt_hash=request.prompt_hash,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached_input_tokens,
        latency_ms=latency_ms,
        cost_usd=cost_usd,
        status=status,
        error_message=None if options else "All generated captions failed validation",
        rationale=str(response.get("rationale") or ""),
        options=options,
    )
    connection.commit()
    if not options:
        raise CaptionGenerationUnavailable("All generated captions failed validation")
    return CaptionGenerationResult(
        options=options,
        rationale=generation.rationale or "",
        model=generation.model,
        prompt_hash=generation.prompt_hash,
        generation_id=generation.id,
    )


def build_caption_generation_request(
    connection,
    draft: DraftRecord,
    media_items: Sequence[CandidateGroupPhotoItemRecord],
    *,
    location_text: Optional[str],
    story_angle: Optional[str],
    mood: Optional[str],
    audience_hook: Optional[str],
    include: Optional[str],
    avoid: Optional[str],
    model: str,
    style: Optional[str],
    max_chars: int,
) -> CaptionGenerationRequest:
    voice_examples = _load_voice_examples(connection)
    goal_brief = _goal_brief(connection)
    system_prompt = _system_prompt(goal_brief, style)
    user_prompt = _user_prompt(
        draft=draft,
        media_items=media_items,
        location_text=location_text,
        story_angle=story_angle,
        mood=mood,
        audience_hook=audience_hook,
        include=include,
        avoid=avoid,
        max_chars=max_chars,
    )
    prompt_hash = _prompt_hash(
        {
            "model": model,
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "voice_examples": voice_examples,
            "goal_brief": goal_brief,
            "max_chars": max_chars,
        }
    )
    return CaptionGenerationRequest(
        post_id=draft.id,
        model=model,
        prompt_hash=prompt_hash,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        voice_examples=voice_examples,
        goal_brief=goal_brief,
        max_chars=max_chars,
        style=style,
    )


def validate_caption_options(options: Sequence[str], *, max_chars: int) -> list[str]:
    accepted: list[str] = []
    seen: set[str] = set()
    for option in options:
        cleaned = _truncate_caption(option.strip(), max_chars=max_chars)
        lowered = cleaned.lower()
        if not cleaned or lowered in seen:
            continue
        if URL_RE.search(cleaned) or MENTION_RE.search(cleaned) or HASHTAG_RE.search(cleaned):
            continue
        accepted.append(cleaned)
        seen.add(lowered)
        if len(accepted) == 3:
            break
    return accepted


def record_caption_generation(
    connection,
    *,
    post_id: int,
    model: str,
    prompt_hash: str,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int,
    latency_ms: int,
    cost_usd: float,
    status: str,
    error_message: Optional[str],
    rationale: Optional[str],
    options: Sequence[str],
) -> CaptionGenerationRecord:
    return create_caption_generation(
        connection,
        post_id=post_id,
        model=model,
        prompt_hash=prompt_hash,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached_input_tokens,
        latency_ms=latency_ms,
        cost_usd=cost_usd,
        status=status,
        error_message=error_message,
        rationale=rationale,
        options=options,
    )


def render_caption_generation_history(generations: Sequence[CaptionGenerationRecord], *, post_id: int) -> str:
    lines = [f"Caption generation history for post #{post_id}"]
    if not generations:
        lines.append("  <none>")
        return "\n".join(lines)
    for generation in generations:
        lines.extend(
            [
                f"- #{generation.id} {generation.generated_at} {generation.status}",
                f"  Model: {generation.model}",
                f"  Prompt hash: {generation.prompt_hash}",
                f"  Tokens: input={generation.input_tokens}, cached={generation.cached_input_tokens}, output={generation.output_tokens}",
                f"  Cost: ${generation.cost_usd:.4f}",
            ]
        )
        if generation.error_message:
            lines.append(f"  Error: {generation.error_message}")
        options = [generation.option_1, generation.option_2, generation.option_3]
        for index, option in enumerate([option for option in options if option], start=1):
            selected = " (selected)" if generation.selected_option == index else ""
            lines.append(f"  {index}. {option}{selected}")
    return "\n".join(lines)


def render_llm_cost_summary(generations: Sequence[CaptionGenerationRecord]) -> str:
    total_cost = sum(generation.cost_usd for generation in generations if generation.status == "success")
    total_input = sum(generation.input_tokens for generation in generations)
    total_cached = sum(generation.cached_input_tokens for generation in generations)
    total_output = sum(generation.output_tokens for generation in generations)
    lines = [
        "LLM cost summary",
        f"Generations: {len(generations)}",
        f"Successful cost: ${total_cost:.4f}",
        f"Tokens: input={total_input}, cached={total_cached}, output={total_output}",
    ]
    return "\n".join(lines)


def _client_from_env() -> AnthropicCaptionClient:
    api_key = os.getenv("POST_RELAY_ANTHROPIC_API_KEY")
    if not api_key:
        raise CaptionGenerationUnavailable("Anthropic API key missing")
    timeout = float(os.getenv("POST_RELAY_LLM_TIMEOUT_SECONDS", "15"))
    return AnthropicCaptionClient(api_key, timeout_seconds=timeout)


def _enforce_daily_cost_cap(connection, post_id: int, model: str, prompt_hash: str) -> None:
    raw_cap = os.getenv("POST_RELAY_LLM_DAILY_USD_CAP")
    if raw_cap in (None, ""):
        return
    cap = float(raw_cap)
    spent = sum_caption_generation_cost_today(connection)
    if spent >= cap:
        record_caption_generation(
            connection,
            post_id=post_id,
            model=model,
            prompt_hash=prompt_hash,
            input_tokens=0,
            output_tokens=0,
            cached_input_tokens=0,
            latency_ms=0,
            cost_usd=0,
            status="cost_capped",
            error_message=f"Daily LLM cost cap reached: spent ${spent:.4f} of ${cap:.4f}",
            rationale=None,
            options=[],
        )
        connection.commit()
        raise DailyCostCapExceeded(f"Daily LLM cost cap reached: spent ${spent:.4f} of ${cap:.4f}")


def _load_voice_examples(connection) -> list[str]:
    examples: list[str] = []
    seen: set[str] = set()
    for snapshot in list_published_post_snapshots(connection, limit=20):
        caption = (snapshot.final_caption or "").strip()
        normalized = caption.lower()
        if caption and normalized not in seen:
            examples.append(caption)
            seen.add(normalized)
        if len(examples) == 10:
            break
    return examples


def _goal_brief(connection) -> str:
    goal = get_active_user_goal(connection)
    if goal is None:
        return "No active goal artifact is stored."
    parts = [goal.goal_statement]
    if goal.target_audience:
        parts.append(f"Audience: {goal.target_audience}.")
    if goal.content_pillars:
        parts.append("Pillars: " + ", ".join(goal.content_pillars) + ".")
    if goal.desired_cadence:
        parts.append(f"Cadence: {goal.desired_cadence}.")
    if goal.success_metrics:
        parts.append("Metrics: " + ", ".join(goal.success_metrics) + ".")
    if goal.constraints:
        parts.append("Constraints: " + ", ".join(goal.constraints) + ".")
    return " ".join(parts)


def _system_prompt(goal_brief: str, style: Optional[str]) -> str:
    lines = [
        "Write Instagram captions for a local-first travel photography workflow.",
        "Return strict JSON with keys: options (array of 3 strings) and rationale (string).",
        "Each option must be hook-first, specific, factual, and free of hashtags, URLs, and @mentions.",
        f"Active goal: {goal_brief}",
    ]
    if style:
        lines.append(f"One-off style override: {style}")
    return "\n".join(lines)


def _user_prompt(
    *,
    draft: DraftRecord,
    media_items: Sequence[CandidateGroupPhotoItemRecord],
    location_text: Optional[str],
    story_angle: Optional[str],
    mood: Optional[str],
    audience_hook: Optional[str],
    include: Optional[str],
    avoid: Optional[str],
    max_chars: int,
) -> str:
    filenames = [item.local_file_path.rsplit("/", 1)[-1] for item in media_items]
    return "\n".join(
        [
            f"Post ID: {draft.id}",
            f"Post type: {draft.post_type}",
            f"Selected media count: {len(media_items)}",
            "Selected filenames: " + ", ".join(filenames),
            f"Location: {location_text or '<unconfirmed>'}",
            f"Story angle: {story_angle or '<unknown>'}",
            f"Mood: {mood or '<default cinematic and personal>'}",
            f"Audience hook: {audience_hook or '<unknown>'}",
            f"Include: {include or '<none>'}",
            f"Avoid: {avoid or '<none>'}",
            f"Maximum characters per option: {max_chars}",
        ]
    )


def _record_error(
    connection,
    *,
    post_id: int,
    model: str,
    prompt_hash: str,
    status: str,
    error_message: str,
) -> CaptionGenerationRecord:
    return record_caption_generation(
        connection,
        post_id=post_id,
        model=model,
        prompt_hash=prompt_hash,
        input_tokens=0,
        output_tokens=0,
        cached_input_tokens=0,
        latency_ms=0,
        cost_usd=0,
        status=status,
        error_message=error_message,
        rationale=None,
        options=[],
    )


def _estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    input_price, output_price = MODEL_PRICING_PER_MILLION.get(model, MODEL_PRICING_PER_MILLION[DEFAULT_LLM_MODEL])
    return (input_tokens / 1_000_000 * input_price) + (output_tokens / 1_000_000 * output_price)


def _prompt_hash(payload: dict) -> str:
    return sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _truncate_caption(caption: str, *, max_chars: int) -> str:
    if len(caption) <= max_chars:
        return caption
    candidate = caption[:max_chars].rsplit(".", 1)[0].strip()
    if len(candidate) >= max_chars // 2:
        return candidate + "."
    return caption[: max_chars - 1].rstrip() + "…"


def _sanitize_error(error: Exception) -> str:
    message = str(error) or error.__class__.__name__
    message = re.sub(r"sk-ant-[A-Za-z0-9_-]+", "<redacted>", message)
    message = re.sub(r"Bearer\s+[A-Za-z0-9._-]+", "Bearer <redacted>", message)
    return message[:240]

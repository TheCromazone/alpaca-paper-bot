"""Thin wrapper around Anthropic's Messages API.

Responsibilities:
- Hide the SDK version churn behind one ``create_turn`` call.
- Compute USD cost from token usage using a baked-in price table. This is
  an approximation — Anthropic publishes final pricing on invoices — but
  it's accurate enough to enforce a daily budget guardrail.
- Return per-turn usage + cost on ``Turn`` so the runner can accumulate it
  into LLMRun.

The Messages API does its own tool-use loop orchestration (we hand it tools,
it returns ``tool_use`` content blocks, we reply with ``tool_result`` blocks,
it keeps going). That loop lives in ``bot.llm.runner``; this file only makes
a single turn.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from anthropic import Anthropic
from loguru import logger

from bot.config import LLM_MAX_OUTPUT_TOKENS, settings


# USD per 1M tokens: (input, output, 5-min cache write, cache read).
# A turn is priced by the model that actually served it — a refusal
# fallback can hand a turn to another Opus. Unknown models price as Opus 5;
# add a row when LLM_MODEL moves.
_OPUS_5 = (5.00, 25.00, 6.25, 0.50)  # Opus 5 / 4.8 / 4.7
_PRICE_PER_1M: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-6": (4.00, 20.00, 5.00, 0.20),
    "claude-opus-5-5": (4.00, 20.00, 5.00, 0.20),
    "claude-opus-5": _OPUS_5,
    "claude-opus-4-8": _OPUS_5,
    "claude-opus-4-7": _OPUS_5,
}
_WEB_SEARCH_PER_CALL = 10.00 / 1000

# Opt-in for server-side refusal fallbacks (see create_turn).
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


def compute_cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
    web_search_calls: int,
) -> float:
    # Longest key first so "claude-opus-5-5" never matches the "claude-opus-5" row.
    key = next(
        (k for k in sorted(_PRICE_PER_1M, key=len, reverse=True) if model.startswith(k)),
        None,
    )
    p_in, p_out, p_write, p_read = _PRICE_PER_1M[key] if key else _OPUS_5
    return (
        input_tokens * p_in
        + output_tokens * p_out
        + cache_write_tokens * p_write
        + cache_read_tokens * p_read
    ) / 1_000_000 + web_search_calls * _WEB_SEARCH_PER_CALL


@dataclass
class Turn:
    """Result of one Messages API call."""
    stop_reason: str
    content: list[dict] = field(default_factory=list)  # raw content blocks
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    web_search_calls: int = 0
    usd_cost: float = 0.0             # stays 0.0 on flat-fee providers (Codex/Plus)
    stop_details: dict | None = None  # populated on stop_reason == "refusal"


class AnthropicClient:
    """Stateless wrapper — callers pass full message history each turn."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        effort: str = "medium",
    ) -> None:
        self.model = model or settings.llm_model
        self.effort = effort
        # Apr-21 smoke test: SDK's 5 retries weren't enough when 11 back-to-
        # back turns burst past 30k tokens/min. The runner now sleeps
        # LLM_TURN_THROTTLE_SECONDS between turns to prevent sustained
        # bursting; 8 retries here is the belt-and-braces against transient
        # spikes the throttle can't smooth out.
        self.client = Anthropic(
            api_key=api_key or settings.anthropic_api_key,
            max_retries=8,
        )

    def create_turn(
        self,
        *,
        system: list[dict],
        messages: list[dict],
        tools: list[dict],
        max_tokens: int = LLM_MAX_OUTPUT_TOKENS,
        enable_web_search: bool = False,
        web_search_max_uses: int = 5,
    ) -> Turn:
        """Send one message-turn and return structured results.

        ``system`` and ``messages`` follow Anthropic's Messages API shape.
        Web search is enabled by passing the server tool spec in ``tools``
        alongside our local tool definitions — the SDK handles routing.
        """
        extra_tools: list[dict] = []
        if enable_web_search:
            extra_tools.append({
                # Dynamic filtering: the model trims results with code before
                # they reach the context, so fewer input tokens.
                "type": "web_search_20260318",
                "name": "web_search",
                "max_uses": web_search_max_uses,
            })

        resp = self.client.beta.messages.create(
            model=self.model,
            system=system,
            messages=messages,
            tools=tools + extra_tools,
            max_tokens=max_tokens,  # thinking counts toward this
            # Opus 5.6 always thinks; effort is the depth/cost dial and its
            # API default is "medium", so the runner always sets it.
            thinking={"type": "adaptive"},
            output_config={"effort": self.effort},
            # prompts.py puts an explicit breakpoint on the strategy block;
            # this automatic one rides the end of the growing transcript, so
            # every turn re-reads earlier turns at 0.05x — and cache reads
            # don't count toward the org's input-tokens/min limit.
            cache_control={"type": "ephemeral"},
            # A safety-classifier false positive (say, the bio classifier on
            # a biotech name) gets re-served by Anthropic's recommended
            # fallback model instead of failing the routine.
            betas=[_FALLBACK_BETA],
            extra_body={"fallbacks": "default"},
        )
        if not resp.model.startswith(self.model):
            logger.warning(
                "anthropic turn served by fallback model {} (requested {})",
                resp.model, self.model,
            )

        # by_alias + exclude_none reproduces the blocks the way the API sent
        # them. The next turn must replay every block unmodified and in place,
        # ``fallback`` switch markers included: Opus 5.6 ties its thinking
        # blocks to the exact history before them and 400s on an edited one.
        content = [b.model_dump(by_alias=True, exclude_none=True) for b in resp.content]
        usage = resp.usage
        server_tools = usage.server_tool_use
        turn = Turn(
            stop_reason=resp.stop_reason or "end_turn",
            content=content,
            input_tokens=usage.input_tokens or 0,
            output_tokens=usage.output_tokens or 0,
            cache_read_tokens=usage.cache_read_input_tokens or 0,
            cache_write_tokens=usage.cache_creation_input_tokens or 0,
            web_search_calls=(server_tools.web_search_requests or 0) if server_tools else 0,
            stop_details=resp.stop_details.model_dump() if resp.stop_details else None,
        )
        turn.usd_cost = compute_cost_usd(
            resp.model, turn.input_tokens, turn.output_tokens,
            turn.cache_read_tokens, turn.cache_write_tokens, turn.web_search_calls,
        )
        return turn

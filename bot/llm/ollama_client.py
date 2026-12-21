"""Streaming Ollama chat client for the dashboard chat agent.

One ``chat()`` call = one model turn against ``POST /api/chat`` with tool
definitions and ``think: true``. Text and thinking deltas are streamed out
through callbacks; tool calls are collected and returned alongside the
assistant message in Ollama-native form so the caller can append it to the
conversation verbatim.
"""
from __future__ import annotations

import json
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

import requests
from loguru import logger

from bot.config import CHAT_TURN_TIMEOUT_SECONDS, settings


class OllamaError(RuntimeError):
    """Ollama unreachable, model missing, or a streamed ``error`` line."""


class Cancelled(Exception):
    """The caller's cancel flag was set mid-stream."""


@dataclass
class Turn:
    text: str = ""
    thinking: str = ""
    tool_calls: list[dict] = field(default_factory=list)   # [{id, name, args}]
    assistant_message: dict = field(default_factory=dict)  # Ollama-native
    eval_count: int = 0
    prompt_eval_count: int = 0
    done_reason: str = ""   # "stop" | "length" (window or num_predict hit) | "" (stream cut)

    @property
    def stop(self) -> str:
        return "tool_use" if self.tool_calls else "end_turn"


def list_models(timeout: float = 3.0) -> list[dict]:
    """Installed models, or [] when the server is down."""
    try:
        r = requests.get(f"{settings.ollama_url}/api/tags", timeout=timeout)
        r.raise_for_status()
    except Exception:
        return []
    out = []
    for m in (r.json().get("models") or []):
        details = m.get("details") or {}
        out.append({"name": m.get("name"), "size": details.get("parameter_size")})
    return out


def loaded(timeout: float = 3.0) -> list[dict]:
    """Models currently resident in Ollama (``/api/ps``): name, the context
    they were loaded with, VRAM bytes, keep-alive expiry. Lets the dashboard
    warn when another app holds our model at a different num_ctx — every
    Desk turn then pays a ~20 s reload."""
    try:
        r = requests.get(f"{settings.ollama_url}/api/ps", timeout=timeout)
        r.raise_for_status()
    except Exception:
        return []
    return [
        {
            "name": m.get("name"), "context_length": m.get("context_length"),
            "size_vram": m.get("size_vram"), "expires_at": m.get("expires_at"),
        }
        for m in (r.json().get("models") or [])
    ]


def to_ollama_tools(tools: list[dict]) -> list[dict]:
    """Registry definitions ({name, description, parameters}) → Ollama's
    OpenAI-style ``tools`` array."""
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["parameters"],
            },
        }
        for t in tools
    ]


def chat(
    *,
    model: str,
    system: str,
    messages: list[dict],
    tools: list[dict],
    on_text: Callable[[str], None] | None = None,
    on_thinking: Callable[[str], None] | None = None,
    cancel: threading.Event | None = None,
    num_ctx: int | None = None,
    temperature: float = 0.4,
) -> Turn:
    body: dict[str, Any] = {
        "model": model,
        "stream": True,
        "think": True,
        "messages": [{"role": "system", "content": system}, *messages],
        "tools": to_ollama_tools(tools),
        "options": {
            "num_ctx": num_ctx or settings.chat_num_ctx,
            "temperature": temperature,
        },
    }
    try:
        r = requests.post(
            f"{settings.ollama_url}/api/chat",
            json=body,
            stream=True,
            timeout=(5, CHAT_TURN_TIMEOUT_SECONDS),
        )
    except requests.ConnectionError as exc:
        raise OllamaError(
            f"Ollama is not reachable at {settings.ollama_url} — start it with `ollama serve`"
        ) from exc
    if r.status_code != 200:
        raise OllamaError(f"Ollama {r.status_code}: {r.text[:300]}")

    turn = Turn()
    try:
        for raw in r.iter_lines():
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            if not raw:
                continue
            try:
                j = json.loads(raw)
            except ValueError:
                continue
            if j.get("error"):
                raise OllamaError(str(j["error"]))
            m = j.get("message") or {}
            if m.get("thinking"):
                turn.thinking += m["thinking"]
                if on_thinking:
                    on_thinking(m["thinking"])
            if m.get("content"):
                turn.text += m["content"]
                if on_text:
                    on_text(m["content"])
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                args = fn.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {"_raw": args}
                turn.tool_calls.append({
                    "id": tc.get("id") or f"call_{uuid.uuid4().hex[:10]}",
                    "name": fn.get("name") or "",
                    "args": args if isinstance(args, dict) else {},
                })
            if j.get("done"):
                turn.eval_count = int(j.get("eval_count") or 0)
                turn.prompt_eval_count = int(j.get("prompt_eval_count") or 0)
                turn.done_reason = str(j.get("done_reason") or "")
    finally:
        r.close()
    # One line per turn in api.log — the 2026-09-14 silent stop left no trace.
    logger.info(
        "desk turn {}: done_reason={!r} prompt_tokens={} gen_tokens={} tool_calls={} text_chars={} think_chars={}",
        model, turn.done_reason, turn.prompt_eval_count, turn.eval_count,
        len(turn.tool_calls), len(turn.text), len(turn.thinking),
    )

    msg: dict[str, Any] = {"role": "assistant", "content": turn.text}
    if turn.tool_calls:
        msg["tool_calls"] = [
            {
                "id": c["id"],
                "type": "function",
                "function": {"name": c["name"], "arguments": c["args"]},
            }
            for c in turn.tool_calls
        ]
    turn.assistant_message = msg
    return turn


def tool_result_messages(results: list[dict]) -> list[dict]:
    """One ``tool`` message per result: [{id, name, output, is_error?}]."""
    out = []
    for res in results:
        output = res["output"]
        if not isinstance(output, str):
            output = json.dumps(output, default=str)
        out.append({
            "role": "tool",
            "tool_name": res["name"],
            "tool_call_id": res["id"],
            "content": output,
        })
    return out


# ---- Routine fallback: AnthropicClient-shaped adapter -----------------------

def anthropic_to_ollama(messages: list[dict]) -> list[dict]:
    """The runner's Anthropic-shape history (text / tool_use / tool_result
    blocks) → Ollama chat messages. Unknown block types (thinking, server
    tool results) are dropped."""
    out: list[dict] = []
    names: dict[str, str] = {}
    for m in messages:
        content = m.get("content")
        if isinstance(content, str):
            out.append({"role": m["role"], "content": content})
            continue
        blocks = content or []
        if m["role"] == "assistant":
            calls = [b for b in blocks if b.get("type") == "tool_use"]
            for b in calls:
                names[b.get("id")] = b.get("name")
            msg: dict[str, Any] = {"role": "assistant", "content": "".join(
                b.get("text", "") for b in blocks if b.get("type") == "text")}
            if calls:
                msg["tool_calls"] = [{"id": b.get("id"), "type": "function", "function": {
                    "name": b.get("name"), "arguments": b.get("input") or {}}} for b in calls]
            out.append(msg)
            continue
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        if text:
            out.append({"role": "user", "content": text})
        for b in blocks:
            if b.get("type") != "tool_result":
                continue
            body = b.get("content")
            body = body if isinstance(body, str) else json.dumps(body, default=str)
            out.append({"role": "tool", "tool_call_id": b.get("tool_use_id"),
                        "tool_name": names.get(b.get("tool_use_id"), ""),
                        "content": ("Error: " if b.get("is_error") and not body.startswith("Error") else "") + body})
    return out


class RoutineClient:
    """Drop-in for AnthropicClient / CodexClient so the routine runner can
    fall back to the local model when Codex is out of quota or overloaded
    (2026-10-16: every routine failed on ``usage_limit_reached``). $0, and
    the same tool handlers enforce every cap whatever model is driving."""

    def __init__(self, model: str | None = None) -> None:
        self.model = model or settings.chat_model

    def create_turn(self, *, system: list[dict], messages: list[dict], tools: list[dict],
                    max_tokens: int = 4096, enable_web_search: bool = False,  # noqa: ARG002
                    web_search_max_uses: int = 5) -> Any:  # noqa: ARG002
        from bot.config import CHAT_TRANSCRIPT_MAX_CHARS
        from bot.llm.anthropic_client import Turn as RunnerTurn
        from bot.llm.chat_agent import compact  # lazy: chat_agent imports this module
        # The runner keeps the full history; only what we send is compacted
        # (oldest tool outputs stubbed) — the Desk's fix for the same window.
        # Premarket's 19 tool calls overflowed CHAT_NUM_CTX without it.
        msgs = anthropic_to_ollama(messages)
        compact(msgs)
        kw: dict[str, Any] = dict(
            model=self.model,
            system="\n\n".join(b.get("text", "") for b in system),
            tools=[{"name": d["name"], "description": d["description"],
                    "parameters": d.get("input_schema") or {"type": "object", "properties": {}}}
                   for d in tools],
            temperature=0.2,
        )
        t = chat(messages=msgs, **kw)
        if t.done_reason == "length" and not t.tool_calls and not t.text:
            compact(msgs, budget=CHAT_TRANSCRIPT_MAX_CHARS // 2, keep_last=1)
            t = chat(messages=msgs, **kw)
        if t.done_reason == "length" and not t.tool_calls and not t.text:
            raise OllamaError("local model filled its context window without output")
        content: list[dict] = [{"type": "text", "text": t.text}] if t.text else []
        content += [{"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["args"]}
                    for c in t.tool_calls]
        return RunnerTurn(stop_reason="tool_use" if t.tool_calls else "end_turn", content=content,
                          input_tokens=t.prompt_eval_count, output_tokens=t.eval_count)


def ready(model: str | None = None) -> bool:
    """Is the local server up with ``model`` installed?"""
    want = model or settings.chat_model
    return any(m.get("name") == want for m in list_models())

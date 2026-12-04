"""Thin wrapper over the Anthropic SDK. Every LLM call in DuCO goes through here.

* Model: claude-opus-5-5 with adaptive thinking (always on for this model; depth set via effort).
* Structured output: ``client.messages.parse(..., output_format=PydanticModel)`` → validated object.
* Reliability: SDK retries 429/5xx itself (max_retries); refusals fall back server-side (fallbacks="default").
* Every call is recorded in the trace (node, purpose, model, request id, usage).
"""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
from typing import Any, TypeVar

import anthropic
from pydantic import BaseModel

from .config import get_settings
from .trace import TraceRecorder

T = TypeVar("T", bound=BaseModel)

_client: anthropic.Anthropic | None = None


class LLMUnavailable(RuntimeError):
    """Raised when no API key is configured or the API cannot be reached after retries."""


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        key = get_settings().anthropic_api_key
        if not key:
            raise LLMUnavailable("No Claude API key (CLAUDE_API) configured")
        _client = anthropic.Anthropic(api_key=key, max_retries=3, timeout=180.0)
    return _client


def image_block(path: Path | str, data: bytes | None = None, media_type: str | None = None) -> dict:
    p = Path(path)
    raw = data if data is not None else p.read_bytes()
    mt = media_type or mimetypes.guess_type(p.name)[0] or "image/png"
    return {"type": "image", "source": {"type": "base64", "media_type": mt,
                                        "data": base64.standard_b64encode(raw).decode()}}


def pdf_block(path: Path | str) -> dict:
    raw = Path(path).read_bytes()
    return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                           "data": base64.standard_b64encode(raw).decode()}}


# Server-side refusal fallback: if the primary model declines, the API re-runs the request on
# Anthropic's recommended fallback model inside the same call (beta, Claude API only).
FALLBACK_KWARGS: dict[str, Any] = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}


def _served_by_fallback(resp) -> bool:
    return any(getattr(i, "type", None) == "fallback_message" for i in (getattr(resp.usage, "iterations", None) or []))


def parse(output_model: type[T], content: list[dict] | str, *, system: str, trace: TraceRecorder | None = None,
          node: str = "llm", purpose: str = "", effort: str = "high", max_tokens: int = 16000) -> T:
    """One structured call. Raises LLMUnavailable on connection/auth failure so callers can degrade."""
    msgs = [{"role": "user", "content": content}]
    try:
        resp = client().beta.messages.parse(
            model=get_settings().model,
            max_tokens=max_tokens,
            system=system,
            messages=msgs,
            output_config={"effort": effort},
            output_format=output_model,
            **FALLBACK_KWARGS,
        )
    except (anthropic.APIConnectionError, anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
        if trace:
            trace.emit(node, "error", f"LLM unavailable during {purpose}: {type(e).__name__}")
        raise LLMUnavailable(str(e)) from e
    if trace:
        trace.emit(node, "llm_call", purpose or "structured call", model=resp.model,
                   request_id=getattr(resp, "_request_id", None), stop_reason=resp.stop_reason,
                   input_tokens=resp.usage.input_tokens, output_tokens=resp.usage.output_tokens,
                   fallback=_served_by_fallback(resp))
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        raise LLMUnavailable(f"No parsed output (stop_reason={resp.stop_reason})")
    return resp.parsed_output


def text(content: list[dict] | str, *, system: str, trace: TraceRecorder | None = None, node: str = "llm",
         purpose: str = "", effort: str = "medium", max_tokens: int = 8000) -> str:
    msgs = [{"role": "user", "content": content}]
    try:
        resp = client().beta.messages.create(model=get_settings().model, max_tokens=max_tokens, system=system,
                                             messages=msgs, output_config={"effort": effort}, **FALLBACK_KWARGS)
    except (anthropic.APIConnectionError, anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
        raise LLMUnavailable(str(e)) from e
    if trace:
        trace.emit(node, "llm_call", purpose or "text call", model=resp.model,
                   request_id=getattr(resp, "_request_id", None), output_tokens=resp.usage.output_tokens)
    if resp.stop_reason == "refusal":
        raise LLMUnavailable("Request declined by the model and its fallback")
    return "".join(b.text for b in resp.content if b.type == "text")


def available() -> bool:
    return bool(get_settings().anthropic_api_key)


__all__: list[Any] = ["parse", "text", "image_block", "pdf_block", "LLMUnavailable", "available", "client"]

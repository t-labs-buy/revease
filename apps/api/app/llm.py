"""One text-completion call for every AI feature: Anthropic when an Anthropic key
is configured, otherwise OpenRouter, otherwise `NoLLMConfigured`.

Why this exists: most features used to call the Anthropic SDK directly and only
checked that *some* key was set. When the ivolve deployment had an OpenRouter
key (sk-or-…) in REFRACT_ANTHROPIC_API_KEY, every call failed with 401 and each
feature silently fell back to its offline heuristic — project titles became the
first words of the transcript. Settings now moves such a key to the OpenRouter
slot (see config.py), and this module makes OpenRouter a real path for all of
them.

Callers keep their own prompts and parsing; they only swap the transport.

Rate limits: script rewrites fan out several calls at once (see
rewrite._run_batches), and OpenRouter answered a burst with 429 on the first
try — AI Enhance then failed outright. Both transports now retry 429/5xx with
jittered backoff that honours Retry-After, kept short because these calls sit
under rewrite's 45s deadline. What still fails surfaces as `RateLimited`, so the
API can say "busy, try again shortly" instead of a raw client error.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from app.config import get_settings

log = logging.getLogger("refract.llm")

# OpenRouter has no adaptive-thinking budget sharing the cap, so a smaller
# ceiling is plenty for the visible output.
OPENROUTER_MAX_TOKENS = 8000
# A prompt with pictures may ask for more (a full set of designed slides).
OPENROUTER_MAX_VISION_TOKENS = 16000


# Attempts per call (first try included), and the longest single wait. Three
# tries with 1.5s/3s base waits fit well inside rewrite's 45s deadline.
ATTEMPTS = 3
MAX_WAIT_S = 10.0
RETRY_STATUS = {429, 500, 502, 503, 504, 529}


# What the calls made inside a `track_usage` block cost, as the provider reports it.
_calls: ContextVar[list[dict[str, Any]] | None] = ContextVar("llm_calls", default=None)


@contextmanager
def track_usage() -> Iterator[list[dict[str, Any]]]:
    """Collects one entry per billed model call made inside the block (same thread):
    {model, input, cached, output, thinking, cost (US dollars, or None), ms}. A call whose
    answer turns out to be unusable was still billed, so it is in the list too."""
    calls: list[dict[str, Any]] = []
    token = _calls.set(calls)
    try:
        yield calls
    finally:
        _calls.reset(token)


def _note_call(model: str, inp: Any, out: Any, cached: Any, cost: Any, started: float,
               thinking: Any = 0) -> None:
    calls = _calls.get()
    if calls is not None:
        calls.append({"model": model, "input": int(inp or 0), "cached": int(cached or 0), "output": int(out or 0),
                      "thinking": int(thinking or 0),  # the part of output that was thinking
                      "cost": float(cost) if isinstance(cost, (int, float)) else None,
                      "ms": round((time.monotonic() - started) * 1000)})


class NoLLMConfigured(RuntimeError):
    pass


class RateLimited(RuntimeError):
    """The provider kept answering 429 after every retry."""


def _wait_s(attempt: int, retry_after: str | None) -> float:
    """Seconds before retry number `attempt` (1-based): the server's Retry-After
    when it sent a usable one, else exponential backoff, jittered either way so
    parallel batches don't retry in lockstep."""
    try:
        base = float(retry_after) if retry_after else 1.5 * 2 ** (attempt - 1)
    except ValueError:
        base = 1.5 * 2 ** (attempt - 1)
    return min(MAX_WAIT_S, base) * random.uniform(0.8, 1.2)


def _openrouter(payload: dict, timeout: float) -> dict:
    """POST a chat completion to OpenRouter, retrying 429/5xx; the first choice."""
    import httpx

    s = get_settings()
    payload = {**payload, "usage": {"include": True}}  # what the call cost, for track_usage
    started = time.monotonic()
    for attempt in range(1, ATTEMPTS + 1):
        r = httpx.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {s.openrouter_api_key}", "Content-Type": "application/json"},
            json=payload, timeout=timeout,
        )
        status = getattr(r, "status_code", 200)
        if status in RETRY_STATUS and attempt < ATTEMPTS:
            wait = _wait_s(attempt, r.headers.get("retry-after"))
            log.warning("OpenRouter %s, retry %d in %.1fs", status, attempt, wait)
            time.sleep(wait)
            continue
        if status == 429:
            raise RateLimited("rate limited by the AI provider (429)")
        r.raise_for_status()
        body = r.json()
        u = body.get("usage") or {}
        if u:
            details = u.get("prompt_tokens_details") or {}
            _note_call(str(body.get("model") or payload["model"]), u.get("prompt_tokens"),
                       u.get("completion_tokens"), details.get("cached_tokens"), u.get("cost"), started,
                       (u.get("completion_tokens_details") or {}).get("reasoning_tokens"))
        return body["choices"][0]
    raise AssertionError("unreachable")


def _anthropic_create(s: Any, timeout: float, **kw: Any) -> Any:
    """messages.create with the SDK retrying 429/5xx itself (it honours
    retry-after); a 429 that outlasts the retries becomes RateLimited."""
    import anthropic

    client = anthropic.Anthropic(api_key=s.anthropic_api_key, timeout=timeout, max_retries=ATTEMPTS - 1)
    started = time.monotonic()
    try:
        msg = client.messages.create(model=s.anthropic_model, **kw)
        u = getattr(msg, "usage", None)
        if u is not None:
            _note_call(s.anthropic_model, u.input_tokens, u.output_tokens,
                       getattr(u, "cache_read_input_tokens", 0), None, started)
        return msg
    except anthropic.RateLimitError as e:
        raise RateLimited("rate limited by the AI provider (429)") from e


def has_llm() -> bool:
    s = get_settings()
    return bool(s.anthropic_api_key or s.openrouter_api_key)


def provider_name() -> str:
    s = get_settings()
    if s.anthropic_api_key:
        return f"anthropic:{s.anthropic_model}"
    if s.openrouter_api_key:
        return f"openrouter:{s.openrouter_model}"
    return "none"


def complete(
    system: str, prompt: str, *, max_tokens: int = 16000, timeout: float = 120, model: str | None = None,
    effort: str | None = None,
) -> str:
    """The model's text reply. `model` overrides the OpenRouter model for this call
    (a cheaper one where that is enough); `effort` ("low"…"high") how much it may
    think first on OpenRouter — thinking is billed as output and shares max_tokens. Raises NoLLMConfigured when no key is set, and
    ValueError when the reply was cut off at max_tokens."""
    s = get_settings()
    if s.anthropic_api_key:
        # Adaptive thinking spends from the same cap as the visible output —
        # keep the ceiling high (it is a ceiling, not a spend).
        msg = _anthropic_create(
            s, timeout, max_tokens=max_tokens, thinking={"type": "adaptive"},
            system=system, messages=[{"role": "user", "content": prompt}],
        )
        if msg.stop_reason == "max_tokens":
            raise ValueError("model output was truncated (max_tokens reached) — try again")
        return "".join(b.text for b in msg.content if getattr(b, "type", None) == "text")
    if s.openrouter_api_key:
        choice = _openrouter(
            {"model": model or s.openrouter_model, "max_tokens": min(max_tokens, OPENROUTER_MAX_TOKENS),
             "temperature": 0.2, **({"reasoning": {"effort": effort}} if effort else {}),
             "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]},
            timeout,
        )
        if choice.get("finish_reason") == "length":
            raise ValueError("model output was truncated (max_tokens reached) — try again")
        return choice["message"]["content"] or ""
    raise NoLLMConfigured("no AI key configured (set REFRACT_ANTHROPIC_API_KEY or REFRACT_OPENROUTER_API_KEY)")


def complete_vision(
    system: str, parts: list[str | bytes], *, max_tokens: int = 16000, timeout: float = 180,
    model: str | None = None, effort: str | None = None,
) -> str:
    """`complete` for a prompt that interleaves text (str) and JPEG images
    (bytes), in order. Same contract: NoLLMConfigured without a key, ValueError
    when the reply was cut off."""
    import base64

    s = get_settings()
    if s.anthropic_api_key:
        content: list[Any] = [
            {"type": "text", "text": p}
            if isinstance(p, str)
            else {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                              "data": base64.b64encode(p).decode("ascii")}}
            for p in parts
        ]
        msg = _anthropic_create(
            s, timeout, max_tokens=max_tokens, thinking={"type": "adaptive"},
            system=system, messages=[{"role": "user", "content": content}],
        )
        if msg.stop_reason == "max_tokens":
            raise ValueError("model output was truncated (max_tokens reached) — try again")
        return "".join(b.text for b in msg.content if getattr(b, "type", None) == "text")
    if s.openrouter_api_key:
        content = [
            {"type": "text", "text": p}
            if isinstance(p, str)
            else {"type": "image_url",
                  "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(p).decode("ascii")}}
            for p in parts
        ]
        choice = _openrouter(
            {"model": model or s.openrouter_model, "max_tokens": min(max_tokens, OPENROUTER_MAX_VISION_TOKENS),
             "temperature": 0.2, **({"reasoning": {"effort": effort}} if effort else {}),
             "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]},
            timeout,
        )
        if choice.get("finish_reason") == "length":
            raise ValueError("model output was truncated (max_tokens reached) — try again")
        return choice["message"]["content"] or ""
    raise NoLLMConfigured("no AI key configured (set REFRACT_ANTHROPIC_API_KEY or REFRACT_OPENROUTER_API_KEY)")

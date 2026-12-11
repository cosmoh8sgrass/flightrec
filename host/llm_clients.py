"""Stdlib-only clients for the optional LLM features (Gemini, OpenAI, Anthropic).

Used by llm_planner.py (prompt -> vehicle command) and ai_postmortem.py (incident
narrative). Each provider is tried only when its API key is set; failures are
collected and returned so callers can show why the LLM path was skipped instead
of silently falling back.

Model names can be overridden with GEMINI_MODEL, OPENAI_MODEL and ANTHROPIC_MODEL.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import List, Optional, Tuple

DEFAULT_MODELS = {
    # gemini-2.5-flash was shut down on 2026-12-01; 3.8 Flash is stable and on the free tier.
    "gemini": "gemini-3.8-flash",
    "openai": "gpt-4o-mini",
    "anthropic": "claude-haiku-5-5",
}


def _post_json(url: str, payload: dict, headers: dict, timeout: float) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        # The body names the actual problem (bad model id, quota, auth); the status line alone doesn't.
        detail = exc.read().decode(errors="replace")[:300]
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc


def _gemini(system: str, prompt: str, json_mode: bool, timeout: float) -> Tuple[str, str]:
    model = os.environ.get("GEMINI_MODEL", DEFAULT_MODELS["gemini"])
    config: dict = {"temperature": 0.2}
    if json_mode:
        config["responseMimeType"] = "application/json"
    data = _post_json(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        {"contents": [{"parts": [{"text": f"{system}\n\n{prompt}"}]}], "generationConfig": config},
        # Header, not ?key=, so the key never lands in proxy or server URL logs.
        {"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
        timeout,
    )
    return data["candidates"][0]["content"]["parts"][0]["text"].strip(), f"gemini:{model}"


def _openai(system: str, prompt: str, json_mode: bool, timeout: float) -> Tuple[str, str]:
    model = os.environ.get("OPENAI_MODEL", DEFAULT_MODELS["openai"])
    payload: dict = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "temperature": 0.2,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    data = _post_json(
        "https://api.openai.com/v1/chat/completions",
        payload,
        {"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
        timeout,
    )
    return data["choices"][0]["message"]["content"].strip(), f"openai:{model}"


def _anthropic(system: str, prompt: str, json_mode: bool, timeout: float) -> Tuple[str, str]:
    model = os.environ.get("ANTHROPIC_MODEL", DEFAULT_MODELS["anthropic"])
    data = _post_json(
        "https://api.anthropic.com/v1/messages",
        {
            "model": model,
            # Thinking tokens count toward max_tokens, so leave room beyond the short answer.
            "max_tokens": 4096,
            "output_config": {"effort": "low"},
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
        },
        {"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"},
        timeout,
    )
    if data.get("stop_reason") == "refusal":
        raise RuntimeError("model declined the request (stop_reason=refusal)")
    # The reply can start with a thinking block; only text blocks carry the answer.
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text").strip()
    if not text:
        raise RuntimeError(f"no text in reply (stop_reason={data.get('stop_reason')})")
    return text, f"anthropic:{model}"


_PROVIDERS = (
    ("GEMINI_API_KEY", "Gemini", _gemini),
    ("OPENAI_API_KEY", "OpenAI", _openai),
    ("ANTHROPIC_API_KEY", "Anthropic", _anthropic),
)


def configured_providers() -> List[str]:
    return [name for env, name, _ in _PROVIDERS if os.environ.get(env)]


def complete(
    system: str, prompt: str, json_mode: bool = False, timeout: float = 15.0
) -> Tuple[Optional[str], Optional[str], List[str]]:
    """Returns (text, engine, errors) from the first configured provider that answers.

    text and engine are None when no key is set or every provider failed; errors then
    says why for each one that was tried.
    """
    errors: List[str] = []
    for env, name, call in _PROVIDERS:
        if not os.environ.get(env):
            continue
        try:
            text, engine = call(system, prompt, json_mode, timeout)
            return text, engine, errors
        except Exception as exc:  # network, HTTP, or an unexpected response shape
            errors.append(f"{name}: {exc}")
    return None, None, errors

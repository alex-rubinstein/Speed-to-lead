"""Thin wrapper around the Claude API: JSON answers + cost tracking per company."""

from __future__ import annotations

import json
from typing import Any

import anthropic

from . import config, db

# USD per million tokens (input, output).
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
# Models that accept server-side refusal fallbacks ("default" routing).
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5", "claude-fable-5-1"}

_client: anthropic.Anthropic | None = None


def available() -> bool:
    return bool(config.ANTHROPIC_API_KEY)


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        headers = {"anthropic-workspace-id": config.ANTHROPIC_WORKSPACE_ID} if config.ANTHROPIC_WORKSPACE_ID else None
        _client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY, default_headers=headers)
    return _client


def ask_json(system: str, prompt: str, schema: dict, *, purpose: str,
             company_id: int | None = None, effort: str = "low",
             max_tokens: int = 8000) -> dict[str, Any] | None:
    """One Claude call whose answer is JSON matching `schema`. None if unavailable."""
    if not available():
        return None
    model = config.LLM_MODEL
    kwargs: dict[str, Any] = dict(
        model=model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": prompt}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
    )
    client = _get_client()
    try:
        if model in FALLBACK_MODELS:
            response = client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        else:
            response = client.messages.create(**kwargs)
    except anthropic.APIStatusError as e:
        print(f"[llm] {purpose}: API error {e.status_code}: {e.message}")
        return None
    except anthropic.APIConnectionError:
        print(f"[llm] {purpose}: network error")
        return None

    usage = response.usage
    price_in, price_out = PRICES.get(response.model, PRICES.get(model, (4.00, 20.00)))
    input_tokens = (usage.input_tokens or 0) + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
    cost = input_tokens * price_in / 1e6 + (usage.output_tokens or 0) * price_out / 1e6
    db.add_llm_usage(company_id, purpose, response.model, input_tokens, usage.output_tokens or 0, cost)

    if response.stop_reason == "refusal":
        print(f"[llm] {purpose}: refused")
        return None
    text = next((b.text for b in response.content if b.type == "text"), None)
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None

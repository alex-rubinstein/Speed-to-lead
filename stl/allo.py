"""Allo REST API: read every call and text on the prospect's number."""

from __future__ import annotations

import time
from datetime import date
from typing import Iterator

import httpx

from . import config

BASE_URL = "https://api.withallo.com"


def _headers() -> dict:
    return {"Authorization": f"Api-Key {config.ALLO_API_KEY}", "Content-Type": "application/json"}


def _request(method: str, path: str, **kwargs) -> dict:
    for _ in range(5):
        r = httpx.request(method, BASE_URL + path, headers=_headers(), timeout=30, **kwargs)
        if r.status_code == 429:
            wait = float(r.json().get("retry_after_seconds", 2)) if r.content else 2
            time.sleep(wait)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError(f"Allo API still rate-limited on {path}")


def me() -> dict:
    return _request("GET", "/v2/api/me")


def numbers() -> dict:
    return _request("GET", "/v2/api/numbers")


def search_items(date_from: date, date_to: date, *, item_type: str = "ALL",
                 direction: str | None = None) -> Iterator[dict]:
    """Calls and texts between two dates (inclusive), oldest first, with transcripts."""
    page = 1
    while True:
        body = {"date": {"from": date_from.isoformat(), "to": date_to.isoformat()},
                "type": item_type, "sort": "DATE_ASC", "extend": "transcript", "page": page, "size": 100}
        if direction:
            body["direction"] = direction
        data = _request("POST", "/v2/api/conversations/items/search", json=body)
        yield from data.get("data", [])
        if not data.get("pagination", {}).get("has_more"):
            return
        page += 1


def transcript_text(item: dict) -> str:
    lines = []
    for entry in item.get("transcript") or []:
        who = "Prospect line" if entry.get("source") == "USER" else "Caller"
        lines.append(f"{who}: {entry.get('text', '')}")
    return "\n".join(lines)

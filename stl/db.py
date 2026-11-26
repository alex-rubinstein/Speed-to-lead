"""SQLite storage: companies, our outreach attempts, inbound responses, LLM spend."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from . import config, persona
from .phones import normalize

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    input_type TEXT NOT NULL,            -- website | phone
    input_value TEXT NOT NULL,
    website TEXT,
    phones TEXT NOT NULL DEFAULT '[]',   -- known numbers of the business (E.164)
    learned_phones TEXT NOT NULL DEFAULT '[]',  -- numbers that called us back, learned from content
    area TEXT,
    persona_first_name TEXT,
    persona_email TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contacts (       -- our outreach (form submission or call)
    id INTEGER PRIMARY KEY,
    company_id INTEGER NOT NULL REFERENCES companies(id),
    method TEXT NOT NULL,                -- form | call | text
    status TEXT NOT NULL,                -- success | unconfirmed | failed | blocked_captcha | no_form | booking_only | dry_run | no_answer
    contact_time TEXT,                   -- UTC ISO-8601
    details TEXT NOT NULL DEFAULT '{}',
    source_event_id TEXT UNIQUE,         -- Allo item id for calls placed from the app
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (         -- everything that reached the prospect
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,                -- allo | gmail
    external_id TEXT NOT NULL UNIQUE,
    channel TEXT NOT NULL,               -- call | sms | email
    direction TEXT NOT NULL,             -- INBOUND | OUTBOUND
    occurred_at TEXT NOT NULL,           -- UTC ISO-8601
    from_value TEXT,                     -- phone number or email sender
    to_value TEXT,
    content TEXT,                        -- transcript, SMS body or email text
    summary TEXT,
    company_id INTEGER REFERENCES companies(id),
    attribution_method TEXT,
    attribution_note TEXT,
    is_automated INTEGER,                -- 1 auto-reply, 0 human, NULL unknown
    raw TEXT
);

CREATE TABLE IF NOT EXISTS llm_usage (
    id INTEGER PRIMARY KEY,
    company_id INTEGER,
    purpose TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cost_usd REAL NOT NULL,
    created_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _company(row: sqlite3.Row) -> dict:
    c = dict(row)
    c["phones"] = json.loads(c["phones"] or "[]")
    c["learned_phones"] = json.loads(c["learned_phones"] or "[]")
    return c


# --- companies ---------------------------------------------------------------

def add_company(name: str, input_type: str, input_value: str, *, website: str | None = None,
                phones: list[str] | None = None, area: str | None = None) -> dict:
    phones = [p for p in (normalize(x) for x in (phones or [])) if p]
    if input_type == "phone":
        e164 = normalize(input_value)
        if e164 and e164 not in phones:
            phones.insert(0, e164)
    with connect() as conn:
        index = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
        first = persona.first_name(index)
        email = persona.email_variants(config.GMAIL_ADDRESS, index + 1)[index] if config.GMAIL_ADDRESS else None
        cur = conn.execute(
            "INSERT INTO companies (name, input_type, input_value, website, phones, area, "
            "persona_first_name, persona_email, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (name, input_type, input_value, website, json.dumps(phones), area, first, email, now_iso()),
        )
        return get_company(cur.lastrowid, conn)


def get_company(company_id: int, conn: sqlite3.Connection | None = None) -> dict | None:
    conn = conn or connect()
    row = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
    return _company(row) if row else None


def list_companies() -> list[dict]:
    with connect() as conn:
        return [_company(r) for r in conn.execute("SELECT * FROM companies ORDER BY id")]


def add_phones(company_id: int, numbers: list[str], *, learned: bool = False) -> None:
    column = "learned_phones" if learned else "phones"
    with connect() as conn:
        row = conn.execute(f"SELECT {column} FROM companies WHERE id = ?", (company_id,)).fetchone()
        current = json.loads(row[0] or "[]")
        for n in numbers:
            n = normalize(n)
            if n and n not in current:
                current.append(n)
        conn.execute(f"UPDATE companies SET {column} = ? WHERE id = ?", (json.dumps(current), company_id))


# --- contacts ----------------------------------------------------------------

def add_contact(company_id: int, method: str, status: str, contact_time: str | None,
                details: dict[str, Any], source_event_id: str | None = None) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO contacts (company_id, method, status, contact_time, details, "
            "source_event_id, created_at) VALUES (?,?,?,?,?,?,?)",
            (company_id, method, status, contact_time, json.dumps(details, default=str),
             source_event_id, now_iso()),
        )
        return cur.lastrowid


def contacts_for(company_id: int) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM contacts WHERE company_id = ? ORDER BY id", (company_id,)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["details"] = json.loads(d["details"] or "{}")
        out.append(d)
    return out


# --- events ------------------------------------------------------------------

def add_event(**fields: Any) -> bool:
    """Store an inbound/outbound item once (deduplicated on external_id)."""
    fields.setdefault("raw", None)
    if isinstance(fields["raw"], (dict, list)):
        fields["raw"] = json.dumps(fields["raw"], default=str)
    cols = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    with connect() as conn:
        cur = conn.execute(f"INSERT OR IGNORE INTO events ({cols}) VALUES ({marks})", tuple(fields.values()))
        return cur.rowcount > 0


def list_events(where: str = "1=1", params: tuple = ()) -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT * FROM events WHERE {where} ORDER BY occurred_at", params)]


def update_event(event_id: int, **fields: Any) -> None:
    sets = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE events SET {sets} WHERE id = ?", (*fields.values(), event_id))


# --- LLM spend -----------------------------------------------------------------

def add_llm_usage(company_id: int | None, purpose: str, model: str, input_tokens: int,
                  output_tokens: int, cost_usd: float) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO llm_usage (company_id, purpose, model, input_tokens, output_tokens, cost_usd, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (company_id, purpose, model, input_tokens, output_tokens, cost_usd, now_iso()),
        )


def llm_cost_by_company() -> dict[int | None, float]:
    with connect() as conn:
        return {r[0]: r[1] for r in conn.execute(
            "SELECT company_id, SUM(cost_usd) FROM llm_usage GROUP BY company_id")}

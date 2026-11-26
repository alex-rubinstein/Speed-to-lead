"""One structured result per company, plus the summary across all companies."""

from __future__ import annotations

import csv
import io
import json
import statistics
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import config, db

TZ = ZoneInfo(config.LOCAL_TZ)
REACHED = {"success", "unconfirmed", "no_answer"}  # outreach happened, the business may respond

COLUMNS = [
    "company", "input", "contact_method", "contact_succeeded", "contact_status", "contact_time",
    "first_callback", "first_text_back", "first_email_back", "response_delay_min", "response_channel",
    "first_human_delay_min", "first_human_channel", "answered_live", "prospect_name",
    "form_platform", "site_tools", "notes", "llm_cost_usd",
]


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def local(value: str | None) -> str:
    dt = _dt(value)
    return dt.astimezone(TZ).strftime("%Y-%m-%d %H:%M") if dt else ""


def _minutes(start: datetime, end: datetime) -> float:
    return round((end - start).total_seconds() / 60, 1)


def company_result(company: dict, events: list[dict], llm_costs: dict) -> dict:
    contacts = db.contacts_for(company["id"])
    reached = [c for c in contacts if c["status"] in REACHED and c["contact_time"]]
    contact = min(reached, key=lambda c: c["contact_time"]) if reached else (contacts[-1] if contacts else None)
    details = contact["details"] if contact else {}

    row = {k: "" for k in COLUMNS}
    row.update(
        id=company["id"],
        input_type=company["input_type"],
        company=company["name"],
        input=company["input_value"],
        prospect_name=f"{company['persona_first_name']} Carter",
        llm_cost_usd=round(llm_costs.get(company["id"], 0.0), 4),
    )
    if not contact:
        row.update(contact_status="not contacted yet", notes="")
        return row

    method = contact["method"]
    row.update(
        contact_method=method,
        contact_status=contact["status"],
        contact_succeeded="yes" if contact["status"] in {"success", "unconfirmed"} else "no",
        contact_time=local(contact["contact_time"]),
        form_platform=", ".join(details.get("platforms", [])),
        site_tools=", ".join(details.get("site_tools", [])),
        by_hand=bool(details.get("manual")),
    )
    notes = [details.get("reason") or details.get("evidence") or details.get("error") or ""]
    if method == "call":
        row["answered_live"] = "yes" if details.get("outcome") == "live_human" else "no"
        outcome = details.get("outcome")
        notes = [f"call outcome: {'answered live' if outcome == 'live_human' else outcome}"]
    if details.get("manual"):
        cause = "CAPTCHA" if any(c["status"] == "blocked_captcha" for c in contacts) else "no confirmation from the site"
        notes = [f"finished by hand ({cause})"]
    if contact["status"] == "unconfirmed":
        notes.append("submission not confirmed by the site")

    start = _dt(contact["contact_time"])
    if not start:
        row["notes"] = "; ".join(n for n in notes if n)
        return row

    mine = [e for e in events if e["company_id"] == company["id"] and e["direction"] == "INBOUND"
            and _dt(e["occurred_at"]) >= start]
    first = {ch: next((e for e in mine if e["channel"] == ch), None) for ch in ("call", "sms", "email")}
    row.update(
        first_callback=local(first["call"]["occurred_at"]) if first["call"] else "",
        first_text_back=local(first["sms"]["occurred_at"]) if first["sms"] else "",
        first_email_back=local(first["email"]["occurred_at"]) if first["email"] else "",
    )
    any_first = mine[0] if mine else None
    human_first = next((e for e in mine if e["is_automated"] != 1), None)

    if row["answered_live"] == "yes":
        row.update(response_delay_min=0, response_channel="live answer",
                   first_human_delay_min=0, first_human_channel="live answer")
    else:
        if any_first:
            row.update(response_delay_min=_minutes(start, _dt(any_first["occurred_at"])),
                       response_channel=any_first["channel"] + (" (auto)" if any_first["is_automated"] == 1 else ""))
        if human_first:
            row.update(first_human_delay_min=_minutes(start, _dt(human_first["occurred_at"])),
                       first_human_channel=human_first["channel"])
    if not mine and row["answered_live"] != "yes" and contact["status"] in REACHED:
        hours = (datetime.now(timezone.utc) - start).total_seconds() / 3600
        notes.append(f"no response after {hours:.0f} h")
    row["notes"] = "; ".join(n for n in notes if n)
    return row


def all_results() -> list[dict]:
    events = db.list_events()
    costs = db.llm_cost_by_company()
    return [company_result(c, events, costs) for c in db.list_companies()]


def summary(rows: list[dict]) -> dict:
    contacted = [r for r in rows if r["contact_succeeded"] == "yes" or r["contact_status"] == "no_answer"]
    delays = [r["response_delay_min"] for r in contacted if r["response_delay_min"] != ""]
    human = [r["first_human_delay_min"] for r in contacted if r["first_human_delay_min"] != ""]
    llm_total = sum(db.llm_cost_by_company().values())
    n = max(len(rows), 1)
    return {
        "companies": len(rows),
        "contacted": len(contacted),
        "responded": len(delays),
        "response_rate": round(len(delays) / len(contacted), 2) if contacted else None,
        "median_response_min": statistics.median(delays) if delays else None,
        "median_human_response_min": statistics.median(human) if human else None,
        "within_5_min": sum(1 for d in human if d <= 5),
        "within_1_h": sum(1 for d in human if d <= 60),
        "no_response": len(contacted) - len(delays),
        "llm_cost_usd": round(llm_total, 3),
        "llm_cost_per_company_usd": round(llm_total / n, 3),
        "generated_at": local(datetime.now(timezone.utc).isoformat()),
    }


def to_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=COLUMNS, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def to_json(rows: list[dict]) -> str:
    return json.dumps({"summary": summary(rows), "results": rows}, indent=2, default=str)


# --- results.md -------------------------------------------------------------------

def _short(value: str) -> str:
    """'2026-10-12 11:28' -> 'Oct 12 11:28'."""
    return datetime.strptime(value, "%Y-%m-%d %H:%M").strftime("%b %d %H:%M").replace(" 0", " ") if value else "—"


def _delay(minutes, channel: str) -> str:
    if minutes == "":
        return "—"
    if channel == "live answer":
        return "0 min · answered live"
    return f"{minutes:g} min · {channel.replace('sms', 'text')}"


def _input_cell(r: dict) -> str:
    if r["input_type"] == "phone":
        return r["input"] and _pretty_phone(r["input"])
    host = r["input"].split("//")[-1].strip("/").removeprefix("www.")
    return f"[{host}]({r['input']})"


def _pretty_phone(value: str) -> str:
    from .phones import pretty
    return pretty(value)


def _method_cell(r: dict) -> str:
    ok = " ✓" if r["contact_succeeded"] == "yes" else " ✗"
    if r["contact_method"] == "call":
        return "Call" + ok + (" (answered live)" if r["answered_live"] == "yes" else " (voicemail)")
    return "Form" + ok + (" (finished by hand)" if r.get("by_hand") else "")


def to_markdown(rows: list[dict], as_of: datetime | None = None) -> str:
    now = (as_of or datetime.now(timezone.utc)).astimezone(TZ)
    reached = [r for r in rows if r["contact_succeeded"] == "yes"]
    forms = [r for r in reached if r["contact_method"] == "form"]
    calls = [r for r in reached if r["contact_method"] == "call"]
    times = sorted(r["contact_time"] for r in reached)
    first_contact = datetime.strptime(times[0], "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
    hours = round((now - first_contact).total_seconds() / 3600)

    by_hand = sum(1 for r in forms if r.get("by_hand"))
    live = sum(1 for r in calls if r["answered_live"] == "yes")
    not_live = [r for r in calls if r["answered_live"] != "yes"]
    called_back = sum(1 for r in not_live if r["first_human_delay_min"] != "")
    responded = [r for r in forms if r["response_delay_min"] != ""]
    human = sorted(r["first_human_delay_min"] for r in forms if r["first_human_delay_min"] != "")
    no_human = len(forms) - len(human)
    silent = len(forms) - len(responded)
    auto = [r for r in forms if r["response_channel"].endswith("(auto)")]

    calls_line = f"{live} of {len(calls)} answered live"
    if not_live:
        calls_line += (f"; {called_back} of the {len(not_live)} voicemails got a callback" if called_back
                       else f"; the {len(not_live)} voicemails never got a callback")
    lines = [
        f"# Results: {len(rows)} HVAC companies in Miami-Dade",
        "",
        f"Every company was contacted on {first_contact:%A, %B} {first_contact.day}, {first_contact.year}, "
        f"between {times[0][-5:]} and {times[-1][-5:]} (Miami time), by a homeowner asking for an AC replacement quote. "
        f"Responses counted until {now:%A, %B} {now.day}, {now:%H:%M} (~{hours} hours later).",
        "",
        "## Key numbers",
        "",
        f"- **{len(reached)} of {len(rows)} companies reached:** {len(forms)} web forms "
        f"({len(forms) - by_hand} submitted by the tool alone, {by_hand} finished by a person) "
        f"and {len(calls)} calls.",
        f"- **Calls:** {calls_line}.",
        f"- **Forms:** {len(responded)} of {len(forms)} companies responded. {sum(1 for d in human if d < 1)} "
        f"companies had a person respond in under a minute, and {sum(1 for d in human if d <= 5)} within 5 minutes.",
        f"- **Slow follow-up:** only {sum(1 for d in human if d <= 60)} of {len(forms)} form leads got a human "
        f"response within an hour, and {no_human} never got one ({silent} got no response at all).",
    ]
    if auto:
        only = [r["company"] for r in auto if r["first_human_delay_min"] == ""]
        lines.append(f"- **Auto-replies:** {len(auto)} companies sent an automatic text or email within seconds"
                     + (f"; for {' and '.join(only)}, it was the only response." if only else "."))
    if human:
        lines.append(f"- **Median first human response** (forms that got one): {statistics.median(human):g} minutes.")

    def order(r: dict):
        h = r["first_human_delay_min"]
        a = r["response_delay_min"]
        return (r["contact_method"] != "form", h == "", h if h != "" else 0, a == "", a if a != "" else 0)

    lines += [
        "",
        "## By company",
        "",
        "Forms first, then calls; fastest human response first.",
        "",
        "| Company (input) | Contact method | Contact time | First callback | First text back | First email back "
        "| Response delay | First human response |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in sorted(rows, key=order):
        no_answer = r["response_delay_min"] == "" and r["contact_succeeded"] == "yes"
        cells = [
            f"{r['company'].replace('|', '/')}<br>{_input_cell(r)}", _method_cell(r), _short(r["contact_time"]),
            _short(r["first_callback"]), _short(r["first_text_back"]), _short(r["first_email_back"]),
            "No response" if no_answer else _delay(r["response_delay_min"], r["response_channel"]),
            "—" if no_answer else _delay(r["first_human_delay_min"], r["first_human_channel"]),
        ]
        lines.append("| " + " | ".join(cells) + " |")
    lines += [
        "",
        "Times are Miami time. *Finished by hand* = a person submitted the form with the values prepared by the "
        "tool (CAPTCHA, or no confirmation from the site). "
        "*Response delay* = first response of any kind, *(auto)* = automatic text or email. "
        "*First human response* = first call, text or email from a person. *Answered live* = a person picked up "
        "our call. Callbacks reached the prospect's Allo number, answered by Allo's AI receptionist.",
        "",
        "All columns: [results.csv](results.csv) · [results.json](results.json)",
        "",
    ]
    return "\n".join(lines)

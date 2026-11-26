"""Pull every call, text and email that reached the prospect, and link each one to a company.

Attribution, from strongest to weakest signal:
1. the caller / texter number is a known number of the company (listed or found on its website);
2. the email went to the Gmail spelling given to that company only, or comes from its domain;
3. the content names the company or the first name the prospect used with it;
4. otherwise Claude reads the transcript / message against the list of companies.
Numbers attributed through 2-4 are learned, so their next calls match on 1.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone

from . import allo, config, db, gmail, llm
from .phones import normalize

GENERIC = {
    "air", "conditioning", "ac", "hvac", "heating", "cooling", "inc", "llc", "corp", "corporation",
    "company", "services", "service", "the", "and", "of", "miami", "refrigeration", "mechanical",
    "group", "solutions", "international", "florida", "pros", "experts", "systems", "repair",
}
# Words that appear in ordinary messages: a company name token only counts when it is not one of these.
COMMON = {
    "best", "super", "smart", "express", "central", "comfort", "breeze", "island", "cool", "pure", "flow",
    "doctor", "home", "general", "local", "quality", "reliable", "direct", "premier", "elite", "royal", "total",
    "first", "star", "plus", "care", "tech", "call", "calls", "back", "never", "nation", "seasons", "right",
    "brothers", "management", "pole", "cold", "fast", "proven", "quick", "family", "south", "north", "west",
    "east", "city", "today", "time", "quote", "request", "thanks", "thank", "your", "with", "from", "this",
}
FREE_MAIL = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com", "icloud.com", "live.com", "msn.com"}
AUTO_RE = re.compile(r"no-?reply|do-?not-?reply|automated|auto-?reply|this is an automatic|reply stop|"
                     r"thank(s| you) for (contacting|reaching out|your (request|inquiry|submission))|we (have )?received your",
                     re.I)

ATTRIBUTION_SCHEMA = {
    "type": "object",
    "properties": {
        "company_id": {"type": "integer"},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "reason": {"type": "string"},
    },
    "required": ["company_id", "confidence", "reason"],
    "additionalProperties": False,
}
CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["human", "automated", "unclear"]},
        "reason": {"type": "string"},
    },
    "required": ["verdict", "reason"],
    "additionalProperties": False,
}
CLASSIFY_SYSTEM = """A homeowner asked AC companies for a quote. The homeowner's phone is answered by their own AI
call-screening assistant: in call transcripts its lines are labelled "Prospect line" and it says things like
"Hi, you've reached the Carters. This call is being screened by an automated assistant". Lines labelled "Caller"
are the company, but they can contain echoes of the assistant's greeting. Judge only the company's side.
Verdicts:
- human: a person at the company calling or writing about the request;
- automated: a template auto-reply, a drip/follow-up sequence sent by software, a recorded message or a robot/AI dialer;
- unclear: not enough to tell (e.g. the caller hung up during the screening, only echoes)."""
SYSTEM_SENDER_RE = re.compile(r"@([a-z0-9-]+\.)?google\.com$|mailer-daemon|postmaster@", re.I)
CALL_OUTCOME_SCHEMA = {
    "type": "object",
    "properties": {
        "outcome": {"type": "string", "enum": ["live_human", "voicemail", "ivr_menu", "answering_service", "no_answer"]},
        "reason": {"type": "string"},
    },
    "required": ["outcome", "reason"],
    "additionalProperties": False,
}


def _utc(value: str | None) -> str:
    if not value:
        return db.now_iso()
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _domain(value: str | None) -> str:
    if not value:
        return ""
    value = value.split("@")[-1] if "@" in value else re.sub(r"^https?://", "", value).split("/")[0]
    return value.lower().removeprefix("www.")


def _tokens(name: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9']+", name.lower())
            if w not in GENERIC and w not in COMMON and len(w) >= 4}


def _addressed_to(first: str, text: str) -> bool:
    """True if the prospect's first name is used to address them ("Hi Laura", "calling for Laura"),
    not as the caller introducing themself ("this is Mike from...")."""
    for m in re.finditer(rf"\b{re.escape(first)}\b", text):
        before = text[max(0, m.start() - 15):m.start()].lower()
        after = text[m.end():m.end() + 8].lower()
        if re.search(r"(this is|name is|i'm|i am|it's|it is)\s*$", before) or re.match(r"\s*(from|with|at|here|-)\b", after):
            continue
        return True
    return False


def _counterpart(event: dict) -> str | None:
    return event["from_value"] if event["direction"] == "INBOUND" else event["to_value"]


# --- pulling ---------------------------------------------------------------------

def store_allo_item(item: dict) -> bool:
    """Store one Allo call/text (API shape). Returns True if it was new."""
    own = normalize(config.ALLO_US_NUMBER)
    if own and item.get("allo_number") and normalize(item.get("allo_number")) != own:
        return False  # anything not on the prospect's US number is ignored
    channel = "call" if str(item.get("type", "")).upper() == "CALL" else "sms"
    direction = str(item.get("direction") or "INBOUND").upper()
    ext_id = str(item.get("id") or f"{item.get('type')}:{item.get('date')}:{item.get('contact_number')}:{direction}")
    content = allo.transcript_text(item) if channel == "call" and item.get("transcript") else (
        item.get("content") or item.get("text") or "")
    mine, theirs = item.get("allo_number") or config.ALLO_US_NUMBER, item.get("contact_number")
    return db.add_event(
        source="allo", external_id=ext_id, channel=channel, direction=direction,
        occurred_at=_utc(item.get("date")),
        from_value=theirs if direction == "INBOUND" else mine,
        to_value=mine if direction == "INBOUND" else theirs,
        content=content, summary=item.get("summary"), raw=item)


def pull_allo(since: date, until: date) -> int:
    return sum(store_allo_item(item) for item in allo.search_items(since, until))


def import_allo_file(path: str) -> int:
    """Plan B when the API is unavailable: import items exported via the Allo MCP or web app.

    Accepts a JSON list of items, or {"data": [...]}, with the API field names
    (id, date, type, direction, allo_number, contact_number, content, transcript, summary...).
    """
    data = json.loads(open(path).read())
    items = data.get("data", data) if isinstance(data, dict) else data
    return sum(store_allo_item(item) for item in items)


def pull_gmail(since: date) -> int:
    added = 0
    own = config.GMAIL_ADDRESS.lower()
    for m in gmail.fetch_since(since):
        if m["from_email"] == own:
            continue
        added += db.add_event(
            source="gmail", external_id=m["id"], channel="email", direction="INBOUND", occurred_at=m["date"],
            from_value=m["from_email"], to_value=",".join(m["to"]),
            content=f"Subject: {m['subject']}\nFrom: {m['from_name']} <{m['from_email']}>\n\n{m['body']}",
            raw={k: m[k] for k in ("subject", "from_name", "folder")})
    return added


# --- our own calls placed from the Allo app ----------------------------------------

def log_outbound_calls(companies: list[dict]) -> int:
    """Calls the operator placed from the Allo app become contact attempts automatically."""
    logged = 0
    with db.connect() as conn:
        done = {r[0] for r in conn.execute("SELECT source_event_id FROM contacts WHERE source_event_id IS NOT NULL")}
    for event in db.list_events("channel = 'call' AND direction = 'OUTBOUND'"):
        if event["external_id"] in done:
            continue  # already logged (and classified) by an earlier sync
        number = normalize(event["to_value"])
        company = next((c for c in companies if number and number in c["phones"]), None)
        if not company:
            continue
        raw = json.loads(event["raw"] or "{}")
        talk = raw.get("recording_duration") or 0
        if raw.get("detected_outbound_voicemail") or raw.get("voicemail_left"):
            outcome = "voicemail"
        elif raw.get("result") == "ANSWERED" and talk > 0:
            outcome = "live_human"
        else:
            outcome = "no_answer"
        reason = f"Allo result={raw.get('result')}, talk={talk}s"
        if event["content"] and llm.available():
            answer = llm.ask_json(
                "You classify how an outbound phone call to a business went, from its transcript.",
                f"Transcript:\n{event['content'][:6000]}", CALL_OUTCOME_SCHEMA,
                purpose="call_outcome", company_id=company["id"], effort="low", max_tokens=2000)
            if answer:
                outcome, reason = answer["outcome"], answer["reason"]
        status = "no_answer" if outcome == "no_answer" else "success"
        details = {"outcome": outcome, "reason": reason, "duration_s": raw.get("duration"), "talk_s": talk,
                   "voicemail_left": raw.get("voicemail_left"), "summary": event["summary"]}
        if db.add_contact(company["id"], "call", status, event["occurred_at"], details, source_event_id=event["external_id"]):
            logged += 1
    return logged


# --- attribution -------------------------------------------------------------------

def attribute(event: dict, companies: list[dict]) -> tuple[int | None, str, str]:
    number = normalize(_counterpart(event)) if event["channel"] in {"call", "sms"} else None
    if number:
        for c in companies:
            if number in c["phones"] or number in c["learned_phones"]:
                return c["id"], "caller_number", f"{number} is a known number of {c['name']}"

    if event["channel"] == "email":
        if SYSTEM_SENDER_RE.search(event["from_value"] or ""):
            return None, "", "system email (Google account)"
        recipients = (event["to_value"] or "").split(",")
        for c in companies:
            email = (c["persona_email"] or "").lower()
            if email and email != config.GMAIL_ADDRESS.lower() and email in recipients and sum(1 for x in companies if (x["persona_email"] or "").lower() == email) == 1:
                return c["id"], "email_alias", f"sent to {email}, the address given to {c['name']} only"
        sender = _domain(event["from_value"])
        if sender and sender not in FREE_MAIL:
            for c in companies:
                if sender == _domain(c["website"]):
                    return c["id"], "email_domain", f"sender domain {sender} matches the website"

    text = f"{event['content'] or ''} {event['summary'] or ''}"
    hits: dict[int, list[str]] = {}
    for c in companies:
        for tok in _tokens(c["name"]):
            if re.search(rf"\b{re.escape(tok)}\b", text, re.I):
                hits.setdefault(c["id"], []).append(tok)
        first = c["persona_first_name"]
        if first and _addressed_to(first, text):
            hits.setdefault(c["id"], []).append(f"first name {first}")
    if len(hits) == 1:
        cid, words = next(iter(hits.items()))
        return cid, "content", "mentions " + ", ".join(words)

    if text.strip() and llm.available():
        roster = "\n".join(f"id={c['id']}: {c['name']} (website {c['website'] or '-'}, the prospect introduced "
                           f"themself as {c['persona_first_name']} Carter)" for c in companies)
        answer = llm.ask_json(
            "A homeowner contacted several AC companies, using a different first name with each. "
            "Decide which company this call, text or email comes from. Use company_id 0 if none fits.",
            f"Companies:\n{roster}\n\nChannel: {event['channel']}\nFrom: {_counterpart(event)}\n\n"
            f"Content:\n{text[:6000]}",
            ATTRIBUTION_SCHEMA, purpose="attribution", effort="low", max_tokens=2000)
        if answer and answer["company_id"] and answer["confidence"] in {"high", "medium"}:
            if any(c["id"] == answer["company_id"] for c in companies):
                return answer["company_id"], "llm", f"{answer['confidence']}: {answer['reason']}"
    return None, "", "no match"


def is_automated(event: dict, company_id: int) -> tuple[int | None, str]:
    """1 automated, 0 human, None unclear (counted as a response, not as a confirmed human one)."""
    text = event["content"] or ""
    if event["channel"] == "email" and re.search(r"no-?reply|do-?not-?reply", event["from_value"] or "", re.I):
        return 1, "sent from a no-reply address"
    if text.strip() and llm.available():
        earlier = [e for e in db.list_events("company_id = ? AND occurred_at < ?", (company_id, event["occurred_at"]))
                   if e["channel"] == event["channel"]][-3:]
        context = "".join(f"[earlier {e['channel']} at {e['occurred_at']}]\n{(e['content'] or '')[:800]}\n\n" for e in earlier)
        answer = llm.ask_json(
            CLASSIFY_SYSTEM,
            f"{context}[message to judge: {event['channel']} at {event['occurred_at']}]\n{text[:6000]}",
            CLASSIFY_SCHEMA, purpose="auto_vs_human", company_id=company_id, effort="low", max_tokens=2000)
        if answer:
            return {"human": 0, "automated": 1, "unclear": None}[answer["verdict"]], f"{answer['verdict']}: {answer['reason']}"
    if event["channel"] == "call":
        return None, "unclear: no transcript"
    return (1, "template wording") if AUTO_RE.search(text) else (0, "no template wording")


def correct_manual_contact_times(window_s: int = 180) -> int:
    """A person clicks "I submitted" a few seconds after the real submission. If the company's
    auto-acknowledgement arrived before that click, the submission happened at the latest then."""
    fixed = 0
    for event in db.list_events("company_id IS NOT NULL AND direction = 'INBOUND'"):
        for contact in db.contacts_for(event["company_id"]):
            d = contact["details"]
            if not d.get("manual") or not contact["contact_time"] or d.get("time_corrected"):
                continue
            gap = (datetime.fromisoformat(contact["contact_time"]) - datetime.fromisoformat(event["occurred_at"])).total_seconds()
            if 0 < gap <= window_s:
                d.update(time_corrected=True, recorded_click=contact["contact_time"],
                         reason=d.get("reason", "") + f"; contact time set to the auto-reply received {int(gap)} s before the recorded click")
                with db.connect() as conn:
                    conn.execute("UPDATE contacts SET contact_time = ?, details = ? WHERE id = ?",
                                 (event["occurred_at"], json.dumps(d), contact["id"]))
                fixed += 1
    return fixed


# --- main ---------------------------------------------------------------------------

def sync(verbose: bool = True) -> dict:
    companies = db.list_companies()
    if not companies:
        return {"message": "no companies yet"}
    first_day = min(datetime.fromisoformat(c["created_at"]).date() for c in companies) - timedelta(days=1)
    until = date.today() + timedelta(days=1)
    stats = {"allo_new": 0, "gmail_new": 0, "calls_logged": 0, "attributed": 0, "unattributed": 0}
    if config.ALLO_API_KEY:
        stats["allo_new"] = pull_allo(first_day, until)
    if config.GMAIL_ADDRESS and config.GMAIL_APP_PASSWORD:
        stats["gmail_new"] = pull_gmail(first_day)
    stats["calls_logged"] = log_outbound_calls(companies)

    times = [c["contact_time"] for comp in companies for c in db.contacts_for(comp["id"]) if c["contact_time"]]
    launch = min(times) if times else None
    for event in db.list_events("direction = 'INBOUND' AND company_id IS NULL AND attribution_method IS NULL"):
        if launch is None or event["occurred_at"] < launch:
            db.update_event(event["id"], attribution_method="pre_launch", attribution_note="before the first outreach (tests)")
            continue
        company_id, method, note = attribute(event, companies)
        if company_id is None:
            db.update_event(event["id"], attribution_method="none", attribution_note=note)
            stats["unattributed"] += 1
            continue
        auto, why = is_automated(event, company_id)
        db.update_event(event["id"], company_id=company_id, attribution_method=method,
                        attribution_note=note, is_automated=auto)
        number = normalize(_counterpart(event)) if event["channel"] in {"call", "sms"} else None
        if number and method != "caller_number":
            db.add_phones(company_id, [number], learned=True)
            next(c for c in companies if c["id"] == company_id)["learned_phones"].append(number)
        stats["attributed"] += 1
        if verbose:
            name = next(c["name"] for c in companies if c["id"] == company_id)
            print(f"  {event['channel']:5} {event['occurred_at']}  -> {name}  [{method}; {why[:120]}]")
    stats["manual_times_corrected"] = correct_manual_contact_times()
    return stats

"""Attribution + delay computation on simulated calls, texts and emails (no network, no LLM).

Run: .venv/bin/python tests/test_logic.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="stl-logic-"))
os.environ.update(STL_DB=str(TMP / "logic.db"), GMAIL_ADDRESS="prospect.example@gmail.com",
                  ALLO_API_KEY="", ANTHROPIC_API_KEY="", GMAIL_APP_PASSWORD="", ALLO_US_NUMBER="+13055550100")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from stl import db, results  # noqa: E402
from stl.sync import sync  # noqa: E402

T0 = datetime(2026, 10, 12, 14, 0, tzinfo=timezone.utc)  # Monday 10:00 in Miami


def at(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def main() -> int:
    a = db.add_company("Sunny Air Conditioning", "website", "https://sunnyair.example", website="https://sunnyair.example",
                       phones=["(305) 555-0142"])
    b = db.add_company("Cool Breeze Air", "website", "https://coolbreeze.example", website="https://coolbreeze.example")
    c = db.add_company("Kendall AC Guys", "phone", "+13055550199")
    d = db.add_company("Never Calls Back HVAC", "website", "https://silent.example", website="https://silent.example")
    for comp in (a, b, d):
        db.add_contact(comp["id"], "form", "success", at(0), {"evidence": "test"})

    # our own call to the phone-only company, left a voicemail (as Allo reports it)
    db.add_event(source="allo", external_id="out-1", channel="call", direction="OUTBOUND", occurred_at=at(5),
                 from_value="+13055550100", to_value="+13055550199", content="", summary=None,
                 raw={"result": "VOICEMAIL", "voicemail_left": True, "recording_duration": 25})
    # responses
    db.add_event(source="gmail", external_id="mail-1", channel="email", direction="INBOUND", occurred_at=at(2),
                 from_value="noreply@sunnyair.example", to_value=a["persona_email"],
                 content="Subject: Thank you!\n\nThank you for contacting us, we received your request.")
    db.add_event(source="allo", external_id="sms-1", channel="sms", direction="INBOUND", occurred_at=at(3),
                 from_value="+13055550777", to_value="+13055550100",
                 content=f"Hi {b['persona_first_name']}, this is Mike, got your request about the AC. When can we come by?")
    db.add_event(source="allo", external_id="call-1", channel="call", direction="INBOUND", occurred_at=at(7),
                 from_value="+13055550142", to_value="+13055550100", content="Caller: hi, returning a call")
    db.add_event(source="allo", external_id="call-2", channel="call", direction="INBOUND", occurred_at=at(35),
                 from_value="+13055550199", to_value="+13055550100", content="")
    db.add_event(source="allo", external_id="call-3", channel="call", direction="INBOUND", occurred_at=at(50),
                 from_value="+18885550000", to_value="+13055550100", content="")
    db.add_event(source="allo", external_id="sms-2", channel="sms", direction="INBOUND", occurred_at=at(90),
                 from_value="+13055550777", to_value="+13055550100", content="Following up on the quote")

    stats = sync(verbose=False)
    rows = {r["company"]: r for r in results.all_results()}
    ra, rb, rc, rd = (rows[x["name"]] for x in (a, b, c, d))
    learned = db.get_company(b["id"])["learned_phones"]

    checks = {
        "A: email to its own Gmail spelling attributed": ra["first_email_back"] != "",
        "A: first response = 2 min, auto email": ra["response_delay_min"] == 2.0 and ra["response_channel"] == "email (auto)",
        "A: first human response = 7 min call": ra["first_human_delay_min"] == 7.0 and ra["first_human_channel"] == "call",
        "B: text from unknown number matched by first name": rb["response_delay_min"] == 3.0 and rb["response_channel"] == "sms",
        "B: number learned for later texts": "+13055550777" in learned,
        "C: our outbound call logged as the contact": rc["contact_method"] == "call" and rc["contact_status"] == "success",
        "C: callback 30 min after our call": rc["response_delay_min"] == 30.0,
        "D: no response reported": rd["response_delay_min"] == "" and "no response" in rd["notes"],
        "unknown caller left unattributed": stats["unattributed"] == 1,
    }
    failures = 0
    for name, ok in checks.items():
        failures += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    if failures:
        for r in (ra, rb, rc, rd):
            print(r)
    print(results.summary(list(rows.values())))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

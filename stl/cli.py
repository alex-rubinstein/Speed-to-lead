"""Command line: python -m stl <command>."""

from __future__ import annotations

import argparse
import csv
import sys
import time
from pathlib import Path

from . import config, db, persona, results
from .phones import looks_like_phone, normalize, pretty


def _host(url: str) -> str:
    return url.split("//")[-1].split("/")[0].lower().removeprefix("www.")


def add_input(raw: str, name: str | None = None, area: str | None = None, phone: str | None = None) -> dict:
    """A website URL or a phone number -> a company row (the existing one if already in the list)."""
    raw = raw.strip()
    if looks_like_phone(raw):
        e164 = normalize(raw)
        existing = next((c for c in db.list_companies() if c["input_type"] == "phone" and c["input_value"] == e164), None)
        return existing or db.add_company(name or pretty(e164), "phone", e164, area=area)
    url = raw if raw.startswith("http") else "https://" + raw
    existing = next((c for c in db.list_companies() if c["website"] and _host(c["website"]) == _host(url)), None)
    return existing or db.add_company(name or _host(url), "website", url, website=url,
                                      phones=[phone] if phone else None, area=area)


def cmd_import(args) -> None:
    wanted = {x.strip() for x in args.ids.split(",")} if args.ids else None
    with open(args.csv, newline="") as f:
        for row in csv.DictReader(f):
            if wanted and row.get("id") not in wanted:
                continue
            if row["input_type"] == "phone":
                c = add_input(row["phone"], row["name"], row.get("area"))
            else:
                c = add_input(row["website"], row["name"], row.get("area"), row.get("phone") or None)
            print(f"#{c['id']:>2} {c['name']:<45} {c['input_type']:<7} prospect: {c['persona_first_name']} Carter")


def cmd_add(args) -> None:
    c = add_input(args.input, args.name)
    print(f"#{c['id']} {c['name']} ({c['input_type']}) - prospect: {c['persona_first_name']} Carter, "
          f"email {c['persona_email'] or '(set GMAIL_ADDRESS)'}")


RUN_TIMEOUT_S = 240  # one stubborn website must never block the whole batch


def _run_child(company_id: int, dry_run: bool, headless: bool, llm_mode: str, queue) -> None:
    from .forms import run_form

    out = run_form(db.get_company(company_id), dry_run=dry_run, headless=headless, llm_mode=llm_mode)
    queue.put(out)


def run_with_timeout(company: dict, dry_run: bool, headless: bool, llm_mode: str) -> dict:
    """Run one company in a child process, killed after RUN_TIMEOUT_S."""
    import multiprocessing as mp

    queue = mp.Queue()
    proc = mp.Process(target=_run_child, args=(company["id"], dry_run, headless, llm_mode, queue))
    proc.start()
    proc.join(RUN_TIMEOUT_S)
    if proc.is_alive():
        proc.terminate()
        proc.join(5)
        details = {"error": f"timed out after {RUN_TIMEOUT_S}s", "url": company["website"]}
        db.add_contact(company["id"], "form", "failed", None, details)
        return {"status": "failed", "details": details}
    return queue.get() if not queue.empty() else {"status": "failed", "details": {"error": "crashed"}}


def cmd_run(args) -> None:
    companies = db.list_companies()
    if args.id:
        companies = [c for c in companies if c["id"] in args.id]
    companies = [c for c in companies if c["input_type"] == "website"]
    if not args.id and not args.all:
        sys.exit("Choose companies with --id 3 5 or --all.")
    for c in companies:
        already = [x for x in db.contacts_for(c["id"]) if x["status"] in {"success", "unconfirmed"}]
        if already and not args.dry_run and not args.force:
            print(f"#{c['id']} {c['name']}: already contacted, skipped (use --force to submit again)")
            continue
        print(f"#{c['id']} {c['name']} ... ", end="", flush=True)
        out = run_with_timeout(c, args.dry_run, not args.show_browser, args.llm)
        d = out["details"]
        print(f"{out['status']}  {d.get('evidence') or d.get('reason') or d.get('error') or ''}")
        for label, value in (d.get("contact_fields_read_back") or {}).items():
            print(f"      read back: {label[:40]:<29} = {value}")
        if d.get("fields_filled"):
            for label, value in d["fields_filled"].items():
                print(f"      {label[:40]:<40} = {value[:60]}")


FALLBACK_STATUSES = {"blocked_captcha", "no_form", "booking_only", "failed"}


def call_list() -> list[tuple[dict, str, str]]:
    """Companies to call: phone inputs + websites whose form could not be submitted (fallback channel)."""
    out = []
    for c in db.list_companies():
        contacts = [x for x in db.contacts_for(c["id"]) if x["status"] != "dry_run"]
        if c["input_type"] == "phone":
            out.append((c, c["input_value"], "phone input"))
        elif contacts and contacts[-1]["status"] in FALLBACK_STATUSES and c["phones"]:
            out.append((c, c["phones"][0], f"fallback: form {contacts[-1]['status']}"))
    return out


def cmd_handoff(args) -> None:
    """Forms a person must finish (CAPTCHA): visible browser, pre-filled form, notification."""
    from .forms import run_form

    ids = set(args.id or [])
    for c in db.list_companies():
        contacts = [x for x in db.contacts_for(c["id"]) if x["status"] != "dry_run"]
        reached = [x for x in contacts if x["status"] in {"success", "unconfirmed"}]
        if c["input_type"] != "website" or reached:
            continue
        if ids and c["id"] not in ids:
            continue
        if not ids and not (contacts and contacts[-1]["status"] in FALLBACK_STATUSES):
            continue
        print(f"#{c['id']} {c['name']} ... ", flush=True)
        out = run_form(c, headless=False, llm_mode=args.llm, handoff=True)
        d = out["details"]
        print(f"      {out['status']}  {d.get('evidence') or d.get('reason') or d.get('error') or ''}", flush=True)


def manual_queue() -> list[dict]:
    """Website companies still not contacted: a person submits them in their own browser."""
    out = []
    for c in db.list_companies():
        contacts = db.contacts_for(c["id"])
        reached = [x for x in contacts if x["status"] in {"success", "unconfirmed"} and x["contact_time"]]
        if c["input_type"] != "website" or reached:
            continue
        pages = [x["details"].get("form_page") for x in contacts if x["details"].get("form_page")]
        popup = next((x["details"].get("popup_button") for x in reversed(contacts) if x["details"].get("popup_button")), None)
        v = persona.for_company(c)
        out.append({
            "id": c["id"], "company": c["name"], "url": pages[-1] if pages else c["website"], "popup": popup,
            "first_name": v["first_name"], "last_name": v["last_name"], "full_name": v["full_name"],
            "email": config.GMAIL_ADDRESS, "phone": v["phone"],
            "address": f"{v['street']}, {v['city']}, {v['state']} {v['zip']}", "zip": v["zip"],
            "service": "AC replacement / new system estimate", "message": v["message"],
            "why": next((x["details"].get("reason") for x in reversed(contacts) if x["details"].get("reason")), ""),
        })
    return out


def record_manual_submission(company_id: int, url: str | None = None) -> str:
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db.add_contact(company_id, "form", "success", now,
                   {"manual": True, "form_page": url, "email_used": config.GMAIL_ADDRESS,
                    "reason": "submitted by a person in their own browser (CAPTCHA rejects automated browsers)"})
    return now


def cmd_manual(args) -> None:
    """Forms a person submits in their OWN browser (sites whose CAPTCHA rejects any automated browser).

    Opens the form page in the default browser, shows the values, copies the message to the
    clipboard, and records the time when the person presses Enter after submitting."""
    import subprocess
    from datetime import datetime, timezone

    ids = set(args.id or [])
    for c in db.list_companies():
        contacts = db.contacts_for(c["id"])
        reached = [x for x in contacts if x["status"] in {"success", "unconfirmed"} and x["contact_time"]]
        if c["input_type"] != "website" or reached or (ids and c["id"] not in ids):
            continue
        pages = [x["details"].get("form_page") for x in contacts if x["details"].get("form_page")]
        popup = next((x["details"].get("popup_button") for x in reversed(contacts) if x["details"].get("popup_button")), None)
        url = pages[-1] if pages else c["website"]
        v = persona.for_company(c)
        print(f"\n=== #{c['id']} {c['name']} ===")
        print(f"   Page : {url}" + (f"   (click “{popup}” to open the form)" if popup else ""))
        print(f"   Name      : {v['full_name']}   (first {v['first_name']}, last {v['last_name']})")
        print(f"   Email     : {config.GMAIL_ADDRESS}")
        print(f"   Phone     : {v['phone']}   ← if a flag picker appears, choose 🇺🇸 United States (+1)")
        print(f"   Address   : {v['street']}, {v['city']}, {v['state']} {v['zip']}   (only if required)")
        print(f"   Service   : AC replacement / new system estimate")
        print(f"   Message   : (already copied, press Cmd+V) {v['message']}")
        subprocess.run(["pbcopy"], input=v["message"].encode(), check=False)
        subprocess.run(["open", url], check=False)
        answer = input("   → Fill in, solve the CAPTCHA, submit… then press Enter  (s + Enter = skip): ")
        if answer.strip().lower() == "s":
            print("   skipped")
            continue
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        db.add_contact(c["id"], "form", "success", now,
                       {"manual": True, "form_page": url, "email_used": config.GMAIL_ADDRESS,
                        "reason": "submitted by a person in their own browser (CAPTCHA rejects automated browsers)"})
        print(f"   ✅ recorded at {results.local(now)} (Miami time)")


def cmd_calls(args) -> None:
    number = pretty(config.ALLO_US_NUMBER) if config.ALLO_US_NUMBER else "[US number]"
    for c, phone, why in call_list():
        print(f"\n#{c['id']} {c['name']}  ->  call {pretty(phone)} from the Allo US line  ({why})")
        print("   " + persona.CALL_SCRIPT.format(first=c["persona_first_name"], phone=number))


def cmd_log_contact(args) -> None:
    """Record an outreach done by hand (e.g. a CAPTCHA-protected form submitted by a human)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    when = (datetime.strptime(args.time, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(config.LOCAL_TZ))
            if args.time else datetime.now(ZoneInfo(config.LOCAL_TZ)))
    iso = when.astimezone(ZoneInfo("UTC")).isoformat(timespec="seconds")
    db.add_contact(args.id, args.method, "success", iso, {"manual": True, "reason": args.note})
    print(f"#{args.id}: {args.method} logged at {when:%Y-%m-%d %H:%M} Miami time")


def cmd_sync(args) -> None:
    from .sync import sync

    print(sync())


def cmd_import_allo(args) -> None:
    from .sync import import_allo_file, sync

    print(f"{import_allo_file(args.json)} new call(s)/text(s) imported")
    print(sync())


def cmd_watch(args) -> None:
    from .sync import sync

    while True:
        print(time.strftime("%H:%M:%S"), sync())
        time.sleep(args.every)


def cmd_report(args) -> None:
    rows = results.all_results()
    if args.csv:
        Path(args.csv).write_text(results.to_csv(rows))
        print(f"wrote {args.csv}")
    if args.json:
        Path(args.json).write_text(results.to_json(rows))
        print(f"wrote {args.json}")
    if args.md:
        from datetime import datetime
        as_of = datetime.strptime(args.as_of, "%Y-%m-%d %H:%M").replace(tzinfo=results.TZ) if args.as_of else None
        Path(args.md).write_text(results.to_markdown(rows, as_of))
        print(f"wrote {args.md}")
    for r in rows:
        delay = r["response_delay_min"]
        print(f"{r['company'][:34]:<34} {r['contact_method']:<5} {r['contact_status']:<15} {r['contact_time']:<17} "
              f"{(str(delay) + ' min') if delay != '' else '-':>10} {r['response_channel']}")
    print(results.summary(rows))


def cmd_check(args) -> None:
    from . import allo, gmail, llm

    print("Allo API key:   ", "set" if config.ALLO_API_KEY else "MISSING")
    if config.ALLO_API_KEY:
        try:
            print("  /me:          ", allo.me())
            print("  numbers:      ", allo.numbers())
        except Exception as e:
            print("  error:        ", e)
    print("Allo US number: ", config.ALLO_US_NUMBER or "MISSING")
    print("Claude API:     ", f"set ({config.LLM_MODEL})" if llm.available() else "MISSING (rules only)")
    print("Gmail:          ", config.GMAIL_ADDRESS or "MISSING")
    if config.GMAIL_ADDRESS and config.GMAIL_APP_PASSWORD:
        try:
            from datetime import date, timedelta
            print("  inbox:        ", f"{len(gmail.fetch_since(date.today() - timedelta(days=2)))} message(s) in 2 days")
        except Exception as e:
            print("  error:        ", e)


def cmd_serve(args) -> None:
    import uvicorn

    uvicorn.run("stl.web:app", host="127.0.0.1", port=args.port, reload=False)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="stl", description="Speed-to-lead tester")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("import", help="import companies from a CSV (name,input_type,website,phone,area)")
    s.add_argument("csv")
    s.add_argument("--ids", help="only these ids from the CSV, comma-separated")
    s.set_defaults(func=cmd_import)

    s = sub.add_parser("add", help="add one company from a website URL or a phone number")
    s.add_argument("input")
    s.add_argument("--name")
    s.set_defaults(func=cmd_add)

    s = sub.add_parser("run", help="find, fill and submit the lead form of website companies")
    s.add_argument("--id", type=int, nargs="*")
    s.add_argument("--all", action="store_true")
    s.add_argument("--dry-run", action="store_true", help="fill but never submit")
    s.add_argument("--force", action="store_true", help="submit again even if already contacted")
    s.add_argument("--show-browser", action="store_true")
    s.add_argument("--llm", choices=["auto", "always", "never"], default="auto")
    s.set_defaults(func=cmd_run)

    sub.add_parser("calls", help="call sheet for phone-number companies").set_defaults(func=cmd_calls)
    s = sub.add_parser("handoff", help="let a person finish CAPTCHA-protected forms (visible browser)")
    s.add_argument("--id", type=int, nargs="*")
    s.add_argument("--llm", choices=["auto", "always", "never"], default="always")
    s.set_defaults(func=cmd_handoff)
    s = sub.add_parser("manual", help="submit CAPTCHA forms by hand in your own browser, time recorded on Enter")
    s.add_argument("--id", type=int, nargs="*")
    s.set_defaults(func=cmd_manual)
    s = sub.add_parser("log-contact", help="record an outreach done by hand")
    s.add_argument("id", type=int)
    s.add_argument("--method", choices=["form", "call", "text"], default="form")
    s.add_argument("--time", help="'YYYY-MM-DD HH:MM' Miami time (default: now)")
    s.add_argument("--note", default="submitted by hand (form protected by CAPTCHA)")
    s.set_defaults(func=cmd_log_contact)
    sub.add_parser("sync", help="pull calls/texts/emails and attribute them").set_defaults(func=cmd_sync)
    s = sub.add_parser("import-allo", help="import Allo calls/texts from a JSON file (when the API is unavailable)")
    s.add_argument("json")
    s.set_defaults(func=cmd_import_allo)
    s = sub.add_parser("watch", help="sync in a loop")
    s.add_argument("--every", type=int, default=600)
    s.set_defaults(func=cmd_watch)

    s = sub.add_parser("report", help="print results, optionally export CSV/JSON/Markdown")
    s.add_argument("--csv")
    s.add_argument("--json")
    s.add_argument("--md")
    s.add_argument("--as-of", help="'YYYY-MM-DD HH:MM' Miami time: when responses stopped being collected")
    s.set_defaults(func=cmd_report)

    sub.add_parser("check", help="check API keys and connections").set_defaults(func=cmd_check)
    s = sub.add_parser("serve", help="web dashboard")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(func=cmd_serve)

    args = p.parse_args(argv)
    args.func(args)

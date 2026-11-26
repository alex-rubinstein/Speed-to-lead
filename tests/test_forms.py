"""End-to-end test of the form engine on local pages.

Run: uv run python tests/test_forms.py   (add --llm to also exercise Claude on the hard form)
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="stl-test-"))
os.environ["STL_DB"] = str(TMP / "test.db")
os.environ["STL_SCREENSHOTS"] = str(TMP / "shots")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fixture_server  # noqa: E402
from stl import db  # noqa: E402
from stl.forms import run_form  # noqa: E402

USE_LLM = "--llm" in sys.argv

CASES = [
    # (page, expected status, what it checks)
    ("index.html", "success", "finds the contact page from the homepage, ignores the newsletter form"),
    ("quote_post.html", "success", "selects, consent checkbox, honeypot left empty, POST + redirect"),
    ("iframe_host.html", "success", "div-based form inside an iframe (GoHighLevel style)"),
    ("captcha.html", "blocked_captcha", "visible reCAPTCHA is never bypassed"),
    ("multistep.html", "success", "two-step form with a Next button"),
    ("validation.html", "success" if USE_LLM else "failed", "required field the rules can't map"),
]


def main() -> int:
    server, port = fixture_server.start()
    failures = 0
    for page, expected, what in CASES:
        url = f"http://127.0.0.1:{port}/{page}"
        company = db.add_company(page, "website", url, website=url)
        out = run_form(company, llm_mode="auto" if USE_LLM else "never")
        ok = out["status"] == expected
        failures += not ok
        d = out["details"]
        print(f"{'PASS' if ok else 'FAIL'}  {page:<18} -> {out['status']:<16} (expected {expected}) - {what}")
        print(f"      {d.get('evidence') or d.get('reason') or d.get('error') or ''}")
        if not ok:
            print("      details:", {k: v for k, v in d.items() if k not in {'persona'}})
    if fixture_server.SUBMISSIONS:
        sub = fixture_server.SUBMISSIONS[0]
        checks = {
            "service = replace": sub.get("service") == "replace",
            "source = Google": sub.get("source") == "Google",
            "consent ticked": sub.get("consent") == "on",
            "honeypot empty": not sub.get("hp_field"),
            "first name from persona": bool(sub.get("first_name")),
        }
        for name, ok in checks.items():
            failures += not ok
            print(f"{'PASS' if ok else 'FAIL'}  POST check: {name}  ({sub})" if not ok else f"PASS  POST check: {name}")
    else:
        failures += 1
        print("FAIL  the POST form never reached the server")
    server.shutdown()
    print(f"\n{len(CASES)} pages, {failures} failure(s). Screenshots in {TMP / 'shots'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

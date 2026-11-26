# Speed-to-lead tester ⚡

Give it a **website URL or a phone number**. It contacts the business as a homeowner asking for an
AC replacement quote, then measures **how many minutes the business takes to call or text back**.
Built to audit **your own business or a client who agreed to it**: see [Responsible use](#responsible-use).
Output: one structured row per company (CSV / JSON / Markdown / dashboard).

Tested on 20 HVAC companies in Miami-Dade (October 2026, results anonymized) → [results](results.md) ·
[cost per company](docs/costs.md) · [what breaks at 5,000](docs/scaling_5000.md)

## How it works

```
website ─► find the lead form ─► fill it as the prospect ─► submit ─► check the confirmation
           (contact/quote pages,   (rules first, Claude      (phone and email read back
            iframes, popups,        when rules aren't         before sending)
            multi-step forms)       enough)
           CAPTCHA? ─► never bypassed: the tool prepares the submission in the dashboard,
                       a person solves the CAPTCHA and clicks "I submitted it" (time recorded)

phone ───► call sheet: script + first name ─► call from the Allo line (logged from Allo)

callbacks and texts ─► Allo number, answered by Allo's AI receptionist (call screening)
emails ──────────────► the prospect's Gmail
                          │
                          ▼
   attribution: caller number ▸ Gmail spelling given to one company ▸ company name or
   prospect first name in the call/text ▸ Claude reads the transcript
                          │
                          ▼
   delay = first response − contact time  (any channel, and first human response)
```

**One prospect, many companies.** Every company sees the same family name but a different first
name and a different spelling of the same Gmail address (Gmail ignores dots), so each callback,
text or email can be traced back to the company that sent it.

## Output (one row per company)

| Column | Meaning |
|---|---|
| `company`, `input` | Name, and the website or phone number used as input |
| `contact_method`, `contact_succeeded` | form or call, and whether it worked |
| `contact_time` | When the form was submitted or the call placed (Miami time) |
| `first_callback`, `first_text_back`, `first_email_back` | First call / SMS / email from the company |
| `response_delay_min`, `response_channel` | Minutes to the first response and its channel (`(auto)` = auto-reply) |
| `first_human_delay_min`, `first_human_channel` | Same, ignoring automated replies |
| `answered_live` | Phone inputs: a person picked up our call |

## Run it

Requirements: macOS or Linux, [uv](https://docs.astral.sh/uv/), an Allo workspace with an API key
and a US number, an Anthropic API key, a Gmail account with an app password.

```bash
uv sync && uv run playwright install chromium
cp .env.example .env                              # fill in the keys
uv run python -m stl import data/companies_example.csv   # your own list, same columns
uv run python -m stl run --all --dry-run          # find and fill every form, never submit
uv run python -m stl run --all --llm always       # submit for real
uv run python -m stl serve                        # dashboard: http://127.0.0.1:8000
uv run python -m stl watch                        # pull and attribute responses every 10 min
uv run python -m stl report --csv results.csv --json results.json --md results.md
```

The dashboard also accepts a single URL or phone number, shows the call sheet for phone inputs,
and lists the CAPTCHA forms to finish by hand.

**Allo setup:** a US number, the AI Receptionist on that number for every call, set up as a
call screener for the prospect's family ("who's calling and from which company?"), and an API
key with read access to conversations.

## Code

| File | Role |
|---|---|
| `stl/forms.py` | Form discovery, field mapping, filling with read-back checks, CAPTCHA detection, submission check |
| `stl/sync.py` | Pull Allo calls/texts and Gmail emails, attribute each one, auto vs human |
| `stl/results.py` | One result per company, summary, CSV/JSON/Markdown |
| `stl/persona.py` | The prospect: names, Gmail spellings, message, call script |
| `stl/allo.py`, `stl/gmail.py`, `stl/llm.py` | Allo API, Gmail IMAP, Claude API |
| `stl/web.py`, `stl/cli.py` | Dashboard and command line |
| `tests/` | Local test pages (never touch a real business) and attribution tests |

## Responsible use

- Measure **your own company**, or a client who agreed in writing. Do not point it at businesses that did not agree.
- Each contact takes a real person's time. Keep volumes small and send a short "thanks, we found someone" message afterwards.
- Check the law before calling or texting: in the US, TCPA rules on calls and texts and state rules on recording
  (Florida, for example, requires the consent of everyone on the call). This is not legal advice.
- The October 2026 test published here is anonymized: no company names, websites or phone numbers.
- CAPTCHAs are never bypassed: a person solves them.

## License

MIT, see `LICENSE`.

"""Find the contact / quote form on a website, fill it in as the prospect, submit it.

Pipeline: visit the homepage and a few contact-like pages -> score every form
(including forms inside iframes) -> map fields to persona values with rules,
asking Claude only when rules are not enough -> fill -> refuse to touch visible
CAPTCHAs -> submit -> decide from the page whether the submission went through.
"""

from __future__ import annotations

import re
import resource
import time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

from playwright.sync_api import Frame, Page, sync_playwright
from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout

from . import config, db, llm, persona
from .phones import find_phones

# A huge open-files limit (some shells set ~1M) makes every subprocess spawn crawl,
# because the child closes each possible descriptor before starting the browser.
_soft, _hard = resource.getrlimit(resource.RLIMIT_NOFILE)
if _soft > 8192:
    resource.setrlimit(resource.RLIMIT_NOFILE, (8192, _hard))

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
)
MAX_PAGES = 5
MIN_FORM_SCORE = 5

CONTACT_LINK_RE = re.compile(
    r"contact|quote|estimate|schedule|request|appointment|get[-_ ]?started|book|service[-_ ]?call", re.I)
SKIP_LINK_RE = re.compile(r"blog|career|job|login|sign[-_ ]?in|privacy|terms|facebook|instagram|"
                          r"twitter|youtube|linkedin|tel:|mailto:|\.pdf$", re.I)

SUCCESS_RE = re.compile(
    r"thank(s| you)|received|we('| wi)ll (be in touch|contact you|get back|call you|reach out)|"
    r"(message|request|form|submission) (has been |was )?(sent|submitted|received)|"
    r"successfully|someone will (call|contact|reach)|gracias", re.I)
ERROR_RE = re.compile(
    r"(field|this) is required|is required|please (enter|fill|complete|correct|provide|select)|"
    r"invalid|not valid|error occurred|failed to send|try again", re.I)

PLATFORMS = {
    "leadconnectorhq": "GoHighLevel", "msgsndr": "GoHighLevel", "wpforms": "WPForms",
    "gform_": "Gravity Forms", "wpcf7": "Contact Form 7", "elementor-form": "Elementor",
    "hsforms": "HubSpot", "jotform": "Jotform", "wix.com": "Wix", "squarespace": "Squarespace",
    "servicetitan": "ServiceTitan", "housecallpro": "Housecall Pro", "getjobber": "Jobber",
    "ninja-forms": "Ninja Forms", "frm_forms": "Formidable", "typeform": "Typeform",
    "duda": "Duda", "godaddy": "GoDaddy Builder", "weebly": "Weebly", "webflow": "Webflow",
}
SITE_TOOLS = {
    "podium": "Podium", "birdeye": "Birdeye", "usehatchapp": "Hatch", "tidio": "Tidio",
    "intercom": "Intercom", "drift.com": "Drift", "leadconnectorhq.com/widget": "GHL chat",
    "callrail": "CallRail", "servicetitan": "ServiceTitan", "housecallpro": "Housecall Pro",
    "getjobber": "Jobber", "angi": "Angi", "nicejob": "NiceJob", "broadly": "Broadly",
}
BOOKING_RE = re.compile(r"servicetitan|st-scheduler|housecallpro\.com/book|book online|schedule online", re.I)

EXTRACT_JS = r"""
() => {
  const visible = el => {
    if (!el) return false;
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0';
  };
  const clean = t => (t || '').replace(/\s+/g, ' ').trim();
  const labelFor = el => {
    const parts = [];
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) parts.push(l.innerText); }
    const wrap = el.closest('label'); if (wrap) parts.push(wrap.innerText);
    if (el.getAttribute('aria-label')) parts.push(el.getAttribute('aria-label'));
    const lb = el.getAttribute('aria-labelledby');
    if (lb) lb.split(/\s+/).forEach(id => { const n = document.getElementById(id); if (n) parts.push(n.innerText); });
    if (el.placeholder) parts.push(el.placeholder);
    if (!parts.length) {
      let p = el.parentElement;
      for (let i = 0; i < 3 && p && !parts.length; i++, p = p.parentElement) {
        const t = clean(p.innerText); if (t && t.length < 80) parts.push(t);
      }
    }
    return clean(parts.join(' | ')).slice(0, 160);
  };
  const SKIP = ['hidden', 'submit', 'button', 'image', 'reset', 'file', 'password', 'search'];
  const usable = el => {
    const t = (el.type || '').toLowerCase();
    if (SKIP.includes(t)) return false;
    if (t === 'checkbox' || t === 'radio') return visible(el) || visible(el.closest('label')) || visible(el.parentElement);
    return visible(el) && !el.disabled && !el.readOnly;
  };
  const fieldsIn = root => [...root.querySelectorAll('input, select, textarea')].filter(usable);

  const containers = [...document.querySelectorAll('form')];
  const orphans = fieldsIn(document).filter(el => !el.closest('form'));
  if (orphans.length >= 3) {
    let anc = orphans[0].parentElement;
    while (anc && !orphans.every(o => anc.contains(o))) anc = anc.parentElement;
    if (anc && anc !== document.body && anc !== document.documentElement) containers.push(anc);
  }
  let n = 0;
  const out = [];
  containers.forEach((c, ci) => {
    const fields = fieldsIn(c);
    if (!fields.length) return;
    c.setAttribute('data-stl-form', String(ci));
    const fl = fields.map(el => {
      const id = 'f' + (n++);
      el.setAttribute('data-stl-id', id);
      const type = (el.tagName === 'INPUT' ? (el.type || 'text') : el.tagName).toLowerCase();
      const f = { id, tag: el.tagName.toLowerCase(), type, name: el.name || '', html_id: el.id || '',
        label: labelFor(el), required: !!(el.required || el.getAttribute('aria-required') === 'true'),
        value: el.value || '', checked: !!el.checked };
      if (el.tagName === 'SELECT') f.options = [...el.options].map(o => ({ value: o.value, text: clean(o.text) })).slice(0, 80);
      return f;
    });
    const buttons = [...c.querySelectorAll('button, input[type=submit], input[type=button], [role=button], a.button, a.btn')]
      .filter(visible).map(b => {
        const id = 'b' + (n++);
        b.setAttribute('data-stl-id', id);
        return { id, text: clean(b.innerText || b.value || b.getAttribute('aria-label')).slice(0, 60), type: (b.type || '').toLowerCase() };
      });
    // Fields of later steps of a multi-step form are in the DOM but hidden: count them for scoring.
    const all = [...c.querySelectorAll('input, select, textarea')]
      .filter(el => !SKIP.includes((el.type || '').toLowerCase()));
    const allSig = all.map(el => `${el.name || ''} ${el.placeholder || ''} ${el.type || el.tagName}`).join(' ').toLowerCase();
    out.push({ index: ci, tag: c.tagName.toLowerCase(), text: clean(c.innerText).slice(0, 400), fields: fl, buttons,
               all_sig: allSig.slice(0, 1500), all_count: all.length });
  });
  return out;
}
"""

MAPPING_SCHEMA = {
    "type": "object",
    "properties": {
        "is_lead_form": {"type": "boolean"},
        "fills": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"field_id": {"type": "string"}, "value": {"type": "string"}},
                "required": ["field_id", "value"],
                "additionalProperties": False,
            },
        },
        "submit_button_id": {"type": "string"},
        "notes": {"type": "string"},
    },
    "required": ["is_lead_form", "fills", "submit_button_id", "notes"],
    "additionalProperties": False,
}

MAPPING_SYSTEM = """You fill in website contact / quote request forms on behalf of a homeowner.
You receive the form's fields (id, type, label, options) and the homeowner's details.
Return the values to put in each field.

Rules:
- Use only the homeowner's details. For a required free-text question they don't cover, give a short answer consistent with them (e.g. "Not sure" for the brand of the current unit).
- For a select field, the value must be exactly one of the option "value" strings. Pick the option closest to an AC replacement / new system estimate for a residential home.
- For a checkbox or radio, use the value "check" to tick it. Tick consent boxes (terms, privacy, being contacted, receiving texts) and the service that matches an AC replacement or estimate. Do not tick newsletter-only boxes.
- Skip fields that are not part of a lead request (site search, newsletter-only, login, payment, file upload).
- If a date or time is required, prefer "as soon as possible"; if a specific date is required, use the date given in the details.
- is_lead_form is false if this is not a form to contact the business or request service (newsletter, search, login, job application) or if submitting would book a fixed appointment slot rather than request a callback.
- submit_button_id: the id of the button that sends the request (or goes to the next step), "" if none."""

VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["success", "failed", "unknown"]},
        "reason": {"type": "string"},
    },
    "required": ["verdict", "reason"],
    "additionalProperties": False,
}


class _Stop(Exception):
    """Ends a run early once its status is known (no form, CAPTCHA, dry run...)."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_local(url: str) -> bool:
    host = urlparse(url).hostname or ""
    return host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".localhost") or host.endswith(".test")


def _sig(field: dict) -> str:
    return f"{field['name']} {field['html_id']} {field['label']}".lower().replace("_", " ").replace("-", " ")


# --- scoring -----------------------------------------------------------------

def score_form(form: dict) -> int:
    sig = " ".join(_sig(f) + " " + f["type"] for f in form["fields"]) + " " + form.get("all_sig", "")
    types = {f["type"] for f in form["fields"]} | set(re.findall(r"\b(email|tel|textarea)\b", form.get("all_sig", "")))
    text = form["text"].lower()
    count = max(len(form["fields"]), form.get("all_count", 0))
    score = 0
    if "email" in types or "mail" in sig:
        score += 2
    if "tel" in types or re.search(r"phone|tel\b|mobile|cell", sig):
        score += 3
    if "name" in sig:
        score += 2
    if "textarea" in types or re.search(r"message|comment|detail|describe|help|inquiry", sig):
        score += 2
    if re.search(r"zip|postal|address", sig):
        score += 1
    if re.search(r"quote|estimate|contact|request|schedule|service|appointment|call", text):
        score += 1
    if count <= 2 and re.search(r"newsletter|subscribe|search|coupon", sig + text):
        score -= 5
    if re.search(r"password|log ?in|sign ?in|username", sig):
        score -= 10
    if count < 2:
        score -= 5
    return score


# --- rule-based mapping -------------------------------------------------------

TEXT_RULES = [
    (r"first.?name|fname|given", "first_name"),
    (r"last.?name|lname|surname|family name", "last_name"),
    (r"e.?mail", "email"),
    (r"phone|tel\b|mobile|cell", "phone"),
    (r"zip|postal", "zip"),
    (r"\bcity\b|town", "city"),
    (r"\bstate\b|province", "state"),
    (r"address|street", "street"),
    (r"subject|topic", "subject"),
    (r"message|comment|detail|describe|question|help|notes|project|inquiry|tell us|request", "message"),
    (r"full.?name|your.?name|\bname\b", "full_name"),
]

SELECT_RULES = [
    (r"\bstate\b", [r"^fl$|florida"]),
    (r"service|interest|type|reason|help|need|looking|inquiry|request", [
        r"replac|new (a/?c|ac|system|unit|install)|install", r"estimate|quote|sales",
        r"a/?c\b|air cond|cooling|hvac"]),
    (r"hear|source|referr|find us|found us", [r"google", r"internet|online|search|web"]),
    (r"contact|prefer|method|reach", [r"phone|call"]),
    (r"time|when|urgency|timeframe|soon", [r"any|asap|soon|morning|flexible|week"]),
    (r"property|residential|commercial|home type", [r"resid|home|house"]),
    (r"existing|current|customer|client", [r"^no|new"]),
]
CONSENT_RE = re.compile(r"agree|consent|terms|privacy|policy|accept|authori[sz]e|contact me|text messages|sms|opt.?in", re.I)
SERVICE_CHECK_RE = re.compile(r"replac|new system|install|estimate|quote", re.I)
SKIP_CHECK_RE = re.compile(r"newsletter|promotion|marketing emails|subscribe", re.I)


def _pick_option(options: list[dict], patterns: list[str]) -> str | None:
    real = [o for o in options if o["value"].strip() and not re.search(r"^(select|choose|--|please)", o["text"], re.I)]
    for pat in patterns:
        for o in real:
            if re.search(pat, o["text"], re.I) or re.search(pat, o["value"], re.I):
                return o["value"]
    return None


def rule_mapping(form: dict, values: dict) -> tuple[list[tuple[dict, str]], list[dict]]:
    """Map fields with simple rules. Returns (fills, unresolved required/choice fields)."""
    fills: list[tuple[dict, str]] = []
    unresolved: list[dict] = []
    radio_groups: dict[str, list[dict]] = {}
    for f in form["fields"]:
        sig = _sig(f)
        if f["type"] == "radio":
            radio_groups.setdefault(f["name"] or f["id"], []).append(f)
            continue
        if f["type"] == "checkbox":
            if SKIP_CHECK_RE.search(sig):
                continue
            if CONSENT_RE.search(sig) or SERVICE_CHECK_RE.search(sig):
                fills.append((f, "check"))
            elif f["required"]:
                unresolved.append(f)
            continue
        if f["tag"] == "select":
            choice = None
            for pat, prefs in SELECT_RULES:
                if re.search(pat, sig):
                    choice = _pick_option(f.get("options", []), prefs)
                    if choice:
                        break
            if choice:
                fills.append((f, choice))
            elif f["required"]:
                unresolved.append(f)
            continue
        if f["type"] == "email":
            fills.append((f, values["email"]))
            continue
        if f["type"] == "tel":
            fills.append((f, values["phone"]))
            continue
        if f["type"] in {"date", "time", "datetime-local", "number", "range", "color"}:
            if f["required"]:
                unresolved.append(f)
            continue
        key = next((k for pat, k in TEXT_RULES if re.search(pat, sig)), None)
        if key is None and f["tag"] == "textarea":
            key = "message"
        if key:
            fills.append((f, values[key]))
        elif f["required"]:
            unresolved.append(f)
    for group in radio_groups.values():
        label_text = " ".join(_sig(r) for r in group)
        chosen = None
        for pat, prefs in SELECT_RULES:
            if re.search(pat, label_text):
                for pref in prefs:
                    chosen = next((r for r in group if re.search(pref, r["label"], re.I)), None)
                    if chosen:
                        break
            if chosen:
                break
        if chosen:
            fills.append((chosen, "check"))
        elif any(r["required"] for r in group):
            unresolved.extend(group)
    return fills, unresolved


def llm_mapping(form: dict, values: dict, company_id: int | None) -> tuple[list[tuple[dict, str]], str, bool]:
    """Ask Claude for the full mapping. Returns (fills, submit_button_id, is_lead_form)."""
    lines = []
    for f in form["fields"]:
        desc = f"- id={f['id']} type={f['type']} name={f['name']!r} label={f['label']!r}"
        if f["required"]:
            desc += " REQUIRED"
        if f.get("options"):
            desc += " options=" + "; ".join(f"{o['value']!r}:{o['text']!r}" for o in f["options"][:40])
        lines.append(desc)
    buttons = "\n".join(f"- id={b['id']} text={b['text']!r} type={b['type']}" for b in form["buttons"]) or "(none)"
    soon = datetime.now().date().toordinal() + 3
    details = "\n".join(f"{k}: {v}" for k, v in values.items())
    prompt = (f"Form text: {form['text'][:300]!r}\n\nFields:\n" + "\n".join(lines) +
              f"\n\nButtons:\n{buttons}\n\nHomeowner details:\n{details}\n"
              f"specific_date_if_required: {datetime.fromordinal(soon).date().isoformat()}")
    answer = llm.ask_json(MAPPING_SYSTEM, prompt, MAPPING_SCHEMA, purpose="form_mapping",
                          company_id=company_id, effort="medium")
    if not answer:
        return [], "", True
    by_id = {f["id"]: f for f in form["fields"]}
    fills = [(by_id[x["field_id"]], x["value"]) for x in answer["fills"] if x["field_id"] in by_id]
    return fills, answer.get("submit_button_id", ""), bool(answer.get("is_lead_form", True))


# --- browser actions ----------------------------------------------------------

SKIP_FRAME_RE = re.compile(r"google\.com/maps|maps\.google|youtube|vimeo|doubleclick|googletagmanager|facebook|"
                           r"recaptcha|hcaptcha|challenges\.cloudflare|analytics|hotjar|tiktok|pinterest", re.I)


def extract_forms(page: Page) -> list[tuple[Frame, dict]]:
    found = []
    for frame in page.frames:
        if SKIP_FRAME_RE.search(frame.url or ""):
            continue
        try:
            # Locator.evaluate has a timeout; Frame.evaluate would wait forever on a frame that never loads.
            for form in frame.locator("html").evaluate(EXTRACT_JS, timeout=5000):
                found.append((frame, form))
        except PWError:
            continue
    return found


def visible_text(page: Page) -> str:
    chunks = []
    for frame in page.frames:
        try:
            chunks.append(frame.locator("body").inner_text(timeout=3000))
        except PWError:
            continue
    return "\n".join(chunks)


def captcha_blocker(page: Page) -> str | None:
    """Name of a CAPTCHA that needs a human, if any. We never try to solve one."""
    for frame in page.frames:
        url = frame.url
        if "recaptcha" in url and "/anchor" in url and "size=invisible" not in url:
            return "reCAPTCHA checkbox"
        if "hcaptcha.com" in url and "frame=checkbox" in url:
            return "hCaptcha"
    if any("challenges.cloudflare.com" in f.url for f in page.frames):
        try:
            page.wait_for_function(
                "() => [...document.querySelectorAll('input[name=\"cf-turnstile-response\"]')].some(i => i.value)",
                timeout=10000)
        except PWError:
            return "Cloudflare Turnstile"
    return None


def captcha_challenge_open(page: Page) -> bool:
    for frame in page.frames:
        if "recaptcha" in frame.url and "/bframe" in frame.url:
            try:
                if frame.frame_element().is_visible():
                    return True
            except PWError:
                continue
    return False


PHONE_VALUE_RE = re.compile(r"^\(\d{3}\) \d{3}-\d{4}$")
JS_SET_VALUE = """(el, v) => {
  const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, v);
  el.dispatchEvent(new Event('input', { bubbles: true }));
  el.dispatchEvent(new Event('change', { bubbles: true }));
  el.dispatchEvent(new Event('blur', { bubbles: true }));
}"""


def _digits(text: str) -> str:
    return "".join(ch for ch in text if ch.isdigit())


def value_ok(actual: str, expected: str) -> bool:
    """Does what the page now holds match what we meant to type?"""
    if PHONE_VALUE_RE.match(expected):  # phone: same 10 digits, an optional leading 1 is fine
        if actual.strip().startswith("+") and not actual.strip().startswith("+1"):
            return False  # a country picker set another country (seen: Italian flag)
        d = _digits(actual)
        return d == _digits(expected) or d == "1" + _digits(expected)
    if "@" in expected and " " not in expected:  # email: exact
        return actual.strip().lower() == expected.lower()
    return bool(actual.strip())  # free text may be truncated by maxlength


def fill_field(frame: Frame, field: dict, value: str) -> bool:
    """Fill one field and read it back. Phone masks get several strategies; a phone or
    email that still doesn't read back exactly is reported as a failure."""
    loc = frame.locator(f'[data-stl-id="{field["id"]}"]')
    try:
        if field["tag"] == "select":
            try:
                loc.select_option(value=value, timeout=4000)
            except PWError:
                loc.select_option(label=value, timeout=4000)
            return True
        if field["type"] in {"checkbox", "radio"}:
            if value.lower() in {"check", "true", "yes", "on", "1"} or field["type"] == "radio":
                try:
                    loc.check(timeout=3000)
                except PWError:
                    loc.check(force=True, timeout=3000)
            return True
    except PWError:
        return False

    digits = _digits(value)[-10:]
    if PHONE_VALUE_RE.match(value):
        try:  # international phone widgets (flag + dial code): typing +1 switches the flag to the US
            has_picker = loc.evaluate(
                "el => !!el.closest('.iti, .intl-tel-input, .react-tel-input, [class*=PhoneInput], [class*=phone-input]')"
                " || !!(el.parentElement && el.parentElement.querySelector('[class*=flag], select[name*=country]'))",
                timeout=3000)
        except PWError:
            has_picker = False
        strategies = [lambda: (loc.fill("", timeout=4000), loc.press_sequentially("+1" + digits, delay=60))] if has_picker else []
        strategies += [
            lambda: (loc.fill("", timeout=4000), loc.press_sequentially(digits, delay=60)),
            lambda: loc.fill(value, timeout=4000),
            lambda: (loc.fill("", timeout=4000), loc.press_sequentially("1" + digits, delay=60)),
            lambda: loc.evaluate(JS_SET_VALUE, value, timeout=4000),
        ]
    else:
        strategies = [lambda: loc.fill(value, timeout=4000),
                      lambda: loc.evaluate(JS_SET_VALUE, value, timeout=4000)]
    for attempt in strategies:
        try:
            attempt()
            if value_ok(loc.input_value(timeout=3000), value):
                return True
        except PWError:
            continue
    return False


def read_back(frame: Frame, field: dict) -> str:
    try:
        return frame.locator(f'[data-stl-id="{field["id"]}"]').input_value(timeout=3000)
    except PWError:
        return ""


def pick_button(form: dict, hint: str = "") -> tuple[dict | None, bool]:
    """Return (button, is_next_step)."""
    buttons = form["buttons"]
    chosen = next((b for b in buttons if b["id"] == hint), None)
    if not chosen:
        submit_re = re.compile(r"submit|send|get|request|quote|estimate|contact|book|schedule|go\b|claim|free|call me", re.I)
        chosen = (next((b for b in buttons if b["type"] == "submit" and b["text"]), None)
                  or next((b for b in buttons if submit_re.search(b["text"])), None)
                  or next((b for b in buttons if re.search(r"next|continue", b["text"], re.I)), None)
                  or next((b for b in buttons if b["type"] == "submit"), None))
    if not chosen:
        return None, False
    return chosen, bool(re.search(r"^\s*(next|continue)\b", chosen["text"], re.I))


def candidate_pages(page: Page, start_url: str) -> list[str]:
    base_host = (urlparse(start_url).hostname or "").removeprefix("www.")
    try:
        links = page.eval_on_selector_all(
            "a[href]", "els => els.map(a => [a.getAttribute('href'), (a.innerText || '').trim().slice(0, 60)])")
    except PWError:
        links = []
    urls = []
    for href, text in links:
        if not href or SKIP_LINK_RE.search(href):
            continue
        if not (CONTACT_LINK_RE.search(href) or CONTACT_LINK_RE.search(text)):
            continue
        url = urljoin(page.url, href).split("#")[0]
        host = (urlparse(url).hostname or "").removeprefix("www.")
        if host == base_host and url not in urls and url.rstrip("/") != start_url.rstrip("/"):
            urls.append(url)
    urls.sort(key=lambda u: 0 if re.search(r"quote|estimate", u, re.I) else 1 if "contact" in u.lower() else 2)
    return urls[: MAX_PAGES - 1]


POPUP_RE = re.compile(r"request (a |an )?(free )?(quote|estimate|service)|get (a |an |my |your )?(free )?(quote|estimate)|"
                      r"free (quote|estimate)|contact us", re.I)

POPUP_JS = r"""
() => [...document.querySelectorAll('a, button, [role=button]')]
  .filter(el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
  .map(el => ({ text: (el.innerText || el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().slice(0, 60),
                href: el.getAttribute('href') || '' }))
"""


def open_popup(page: Page, wanted: str | None = None) -> str | None:
    """Click in-page buttons like "Request a Quote" that open the form in a modal.

    Links to other pages are left to candidate_pages(); online booking buttons are never clicked.
    Returns the text of the button that revealed a lead form, or None.
    """
    try:
        candidates = page.locator("html").evaluate(POPUP_JS, timeout=5000)
    except PWError:
        return None
    tried: set[str] = set()
    for c in candidates:
        text, href = c["text"], c["href"]
        if not text or text in tried or re.search(r"book|schedule", text, re.I):
            continue
        if (wanted and text != wanted) or (not wanted and not POPUP_RE.search(text)):
            continue
        if href and not href.startswith(("#", "javascript")):
            continue
        tried.add(text)
        try:
            clickable = page.locator("a, button, [role=button]")
            clickable.filter(has_text=re.compile(rf"^\s*{re.escape(text)}\s*$", re.I)).first.click(timeout=3000)
        except PWError:
            continue
        for _ in range(5):  # embedded form widgets (GoHighLevel...) can take several seconds to load
            time.sleep(2)
            if any(score_form(f) >= MIN_FORM_SCORE for _, f in extract_forms(page)):
                return text
        if len(tried) >= 3:
            break
    return None


def _goto(page: Page, url: str) -> bool:
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
    except PWTimeout:
        pass
    except PWError:
        return False
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except PWError:
        pass
    time.sleep(1.5)
    return not page.url.startswith(("about:", "chrome-error:"))


def _shot(page: Page, company_id: int, stage: str) -> str:
    config.SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    path = config.SCREENSHOT_DIR / f"{company_id:03d}_{int(time.time())}_{stage}.png"
    try:
        page.screenshot(path=str(path), full_page=False)
    except PWError:
        return ""
    return str(path.relative_to(config.ROOT)) if path.is_relative_to(config.ROOT) else str(path)


def _signals(html: str) -> tuple[list[str], list[str]]:
    low = html.lower()
    platforms = sorted({name for key, name in PLATFORMS.items() if key in low})
    tools = sorted({name for key, name in SITE_TOOLS.items() if key in low})
    return platforms, tools


def judge_submission(before: str, after: str, url_before: str, url_after: str,
                     posts: list[tuple[str, int]], company_id: int) -> tuple[str, str]:
    before_lines = {l.strip() for l in before.splitlines() if l.strip()}
    new_lines = [l.strip() for l in after.splitlines() if l.strip() and l.strip() not in before_lines]
    new_text = "\n".join(new_lines)[:3000]
    url_changed = url_after.split("#")[0] != url_before.split("#")[0]
    if SUCCESS_RE.search(new_text):
        return "success", "confirmation text: " + SUCCESS_RE.search(new_text).group(0)
    if url_changed and re.search(r"thank|success|confirm|received|sent", url_after, re.I):
        return "success", f"redirected to {url_after}"
    if ERROR_RE.search(new_text):
        return "failed", "validation message: " + ERROR_RE.search(new_text).group(0)
    ok_posts = [u for u, s in posts if 200 <= s < 400]
    if llm.available() and (new_text or url_changed or ok_posts):
        answer = llm.ask_json(
            "You decide whether a website contact form was successfully submitted.",
            f"URL before: {url_before}\nURL after: {url_after}\n"
            f"POST requests after clicking submit (url, status): {posts[:10]}\n"
            f"Text that appeared on the page after clicking submit:\n{new_text or '(nothing new)'}",
            VERDICT_SCHEMA, purpose="submit_verdict", company_id=company_id, effort="low", max_tokens=2000)
        if answer and answer["verdict"] != "unknown":
            return answer["verdict"], "LLM: " + answer["reason"]
    if ok_posts:
        return "unconfirmed", f"form data posted ({len(ok_posts)} request(s) OK) but no confirmation message seen"
    return "unconfirmed", "no confirmation and no error detected"


# --- human hand-off (CAPTCHA) -------------------------------------------------------

WATCH_SUBMIT_JS = """() => {
  if (window.__stlWatching) return;
  window.__stlWatching = true;
  const mark = () => { if (!window.__stlSubmitted) window.__stlSubmitted = Date.now(); };
  document.addEventListener('submit', mark, true);
  document.addEventListener('click', e => {
    const b = e.target.closest('button, input[type=submit], [role=button], a');
    if (b && /submit|send|get|request|quote|estimate|contact|help|book|go/i.test(b.innerText || b.value || '')) mark();
  }, true);
}"""


def notify(title: str, message: str) -> None:
    """macOS notification with a sound (no-op elsewhere)."""
    import subprocess

    script = f'display notification {message!r} with title {title!r} sound name "Glass"'.replace("'", '"')
    subprocess.run(["osascript", "-e", script], check=False, capture_output=True)


def human_submit(page: Page, form_frame: Frame, button: dict | None, company: dict, details: dict,
                 wait_s: int = 300) -> tuple[str, str | None, dict]:
    """The form is filled; a person ticks the CAPTCHA and clicks submit in the visible window.

    We never touch the CAPTCHA. We only record the moment of the click and judge the result."""
    for frame in page.frames:
        try:
            frame.locator("html").evaluate(WATCH_SUBMIT_JS, timeout=3000)
        except PWError:
            continue
    try:
        form_frame.locator(f'[data-stl-id="{button["id"]}"]').scroll_into_view_if_needed(timeout=3000)
    except (PWError, TypeError):
        pass
    page.bring_to_front()
    notify(f"CAPTCHA: {company['name']}", "Solve the CAPTCHA, then click submit in the open window")
    print(f"      >>> waiting for you: solve the CAPTCHA and click submit (up to {wait_s // 60} min)", flush=True)
    before, url_before = visible_text(page), page.url
    posts: list[tuple[str, int]] = []
    page.on("response", lambda r: posts.append((r.url, r.status)) if r.request.method == "POST" else None)
    clicked_ms = None
    deadline = time.time() + wait_s
    while time.time() < deadline and clicked_ms is None:
        for frame in page.frames:
            try:
                clicked_ms = frame.locator("html").evaluate("() => window.__stlSubmitted || null", timeout=2000)
            except PWError:
                continue
            if clicked_ms:
                break
        time.sleep(1)
    details["handoff"] = True
    if not clicked_ms:
        details["reason"] = f"nobody submitted the form within {wait_s // 60} min"
        return "failed", None, details
    contact_time = datetime.fromtimestamp(clicked_ms / 1000, tz=timezone.utc).isoformat(timespec="seconds")
    # Wait for the confirmation (a CAPTCHA may still be solved after the first click)
    for _ in range(60):
        time.sleep(2)
        if SUCCESS_RE.search(visible_text(page)) and not SUCCESS_RE.search(before):
            break
    status, details["evidence"] = judge_submission(before, visible_text(page), url_before, page.url, posts,
                                                   company["id"])
    details["reason"] = "CAPTCHA solved and form submitted by a person (hand-off)"
    details["screenshot_after"] = _shot(page, company["id"], "after")
    return status, (contact_time if status != "failed" else None), details


# --- main entry point ---------------------------------------------------------

def run_form(company: dict, *, dry_run: bool = False, headless: bool = True, llm_mode: str = "auto",
             handoff: bool = False) -> dict:
    """Submit (or dry-run) the lead form for one company. Stores and returns the contact."""
    url = company["website"] or company["input_value"]
    if not url.startswith("http"):
        url = "https://" + url
    test = _is_local(url)
    if not dry_run and not test and not (config.ALLO_US_NUMBER and config.GMAIL_ADDRESS):
        raise RuntimeError("ALLO_US_NUMBER and GMAIL_ADDRESS must be set in .env before contacting a real business.")
    values = persona.for_company(company, test=test)
    details: dict = {"url": url, "pages_visited": [], "persona": values["full_name"], "phone_used": values["phone"],
                     "email_used": values["email"]}
    status, contact_time = "failed", None

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        context = browser.new_context(user_agent=USER_AGENT, locale="en-US", timezone_id=config.LOCAL_TZ,
                                      viewport={"width": 1366, "height": 900})
        page = context.new_page()
        try:
            if not _goto(page, url):
                host = urlparse(url).hostname or ""
                alt = url.replace(host, host[4:] if host.startswith("www.") else "www." + host, 1)
                if not _goto(page, alt):
                    raise RuntimeError(f"site unreachable: {url}")
            html = page.content()
            platforms, tools = _signals(html)
            phones = find_phones(visible_text(page))

            # 1. scan the homepage + contact-like pages, keep the best form
            pages = [page.url] + candidate_pages(page, page.url)
            best = None  # (score, page_url, popup_button_text)
            for i, page_url in enumerate(pages):
                if i > 0:
                    if not _goto(page, page_url):
                        continue
                    html = page.content()
                    more_p, more_t = _signals(html)
                    platforms, tools = sorted(set(platforms) | set(more_p)), sorted(set(tools) | set(more_t))
                    phones += [x for x in find_phones(visible_text(page)) if x not in phones]
                details["pages_visited"].append(page.url)
                scores = [score_form(form) for _, form in extract_forms(page)]
                popup = None
                if not any(s >= MIN_FORM_SCORE for s in scores):
                    popup = open_popup(page)  # "Request a Quote" buttons that open a form in a modal
                    if popup:
                        scores = [score_form(form) for _, form in extract_forms(page)]
                for s in scores:
                    if s >= MIN_FORM_SCORE and (best is None or s > best[0]):
                        best = (s, page.url, popup)
            details.update(platforms=platforms, site_tools=tools, phones_found=phones[:6])
            if phones:
                db.add_phones(company["id"], phones[:6])

            if best is None:
                status = "booking_only" if BOOKING_RE.search(html) else "no_form"
                details["reason"] = "no contact/quote form found on the pages visited"
                raise _Stop

            # 2. reopen the page holding the best form (and its popup, if it lives in one)
            if page.url != best[1] or best[2]:
                _goto(page, best[1])
            if best[2]:
                open_popup(page, wanted=best[2])
                details["popup_button"] = best[2]
            details["form_page"] = page.url
            filled: dict[str, str] = {}
            contact_fields: list[tuple[Frame, dict, str]] = []  # phone/email fields, re-checked before submit
            wrong: list[str] = []
            button, is_next, form_frame = None, False, None
            for step in range(4):
                candidates = [(f, fm) for f, fm in extract_forms(page) if score_form(fm) >= (MIN_FORM_SCORE if step == 0 else 0)]
                if not candidates:
                    break
                form_frame, form = max(candidates, key=lambda x: score_form(x[1]))
                form["fields"] = [f for f in form["fields"] if f"{f['name']}|{f['label']}" not in filled]
                fills, unresolved = rule_mapping(form, values)
                method, hint, is_lead = "rules", "", True
                if llm.available() and (llm_mode == "always" or (llm_mode == "auto" and unresolved)):
                    llm_fills, hint, is_lead = llm_mapping(form, values, company["id"])
                    if llm_fills:
                        fills, method = llm_fills, "llm"
                if not is_lead:
                    status, details["reason"] = "booking_only", "the form books a fixed slot or is not a lead form"
                    raise _Stop
                for field, value in fills:
                    key = f"{field['name']}|{field['label']}"
                    is_contact = bool(PHONE_VALUE_RE.match(value)) or ("@" in value and " " not in value)
                    if fill_field(form_frame, field, value):
                        filled[key] = value
                        if is_contact:
                            contact_fields.append((form_frame, field, value))
                    elif is_contact:
                        wrong.append(f"{field['label'] or field['name']}: got {read_back(form_frame, field)!r}")
                details.setdefault("mapping_methods", []).append(method)
                details["unresolved_fields"] = [f["label"] or f["name"] for f in unresolved] if method == "rules" else []
                button, is_next = pick_button(form, hint)
                if not is_next or dry_run:
                    break
                form_frame.locator(f'[data-stl-id="{button["id"]}"]').click(timeout=5000)
                time.sleep(2.5)
            details["fields_filled"] = {k.split("|", 1)[1] or k.split("|", 1)[0]: v for k, v in filled.items()}
            details["screenshot_filled"] = _shot(page, company["id"], "filled")

            # Never send a lead with a wrong callback number or email (input masks, scripts resetting fields...)
            for frame_, field, value in contact_fields:
                actual = read_back(frame_, field)
                if not value_ok(actual, value):
                    wrong.append(f"{field['label'] or field['name']}: got {actual!r}")
                else:
                    details.setdefault("contact_fields_read_back", {})[field["label"] or field["name"]] = actual
            if wrong:
                status, details["reason"] = "failed", "phone/email not typed correctly, not submitted: " + "; ".join(wrong)
                raise _Stop

            blocker = captcha_blocker(page)
            if blocker and not handoff:
                status, details["reason"] = "blocked_captcha", f"{blocker} needs a human; not bypassed"
                raise _Stop
            if not filled or button is None:
                status, details["reason"] = "failed", "could not fill the form or find its submit button"
                raise _Stop
            details["submit_button"] = button["text"]
            if dry_run:
                status, details["reason"] = "dry_run", "form found and filled, not submitted"
                raise _Stop

            if handoff:  # a person solves the CAPTCHA and clicks submit; we record when and check the result
                status, contact_time, details = human_submit(page, form_frame, button, company, details)
                raise _Stop

            # 3. submit and judge
            time.sleep(4)  # human pace: many anti-spam plugins reject instant submissions
            before, url_before = visible_text(page), page.url
            posts: list[tuple[str, int]] = []
            page.on("response", lambda r: posts.append((r.url, r.status)) if r.request.method == "POST" else None)
            contact_time = _now()
            try:
                form_frame.locator(f'[data-stl-id="{button["id"]}"]').click(timeout=6000)
            except PWError:
                form_frame.locator(f'[data-stl-id="{button["id"]}"]').click(force=True, timeout=6000)
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except PWError:
                pass
            time.sleep(3)
            late_blocker = captcha_blocker(page)  # e.g. Wix shows a reCAPTCHA checkbox only after "Submit"
            if captcha_challenge_open(page) or late_blocker:
                status, details["reason"] = "blocked_captcha", f"{late_blocker or 'a CAPTCHA'} opened on submit; not bypassed"
                contact_time = None
            else:
                status, details["evidence"] = judge_submission(before, visible_text(page), url_before, page.url,
                                                               posts, company["id"])
                if status == "failed":
                    contact_time = None
            details["screenshot_after"] = _shot(page, company["id"], "after")
        except _Stop:
            pass
        except Exception as e:  # keep going on the next company, but record what happened
            details["error"] = f"{type(e).__name__}: {e}"[:500]
            details["screenshot_error"] = _shot(page, company["id"], "error")
        finally:
            if status == "dry_run" and not headless:
                time.sleep(10)  # leave the filled form on screen
            context.close()
            browser.close()

    db.add_contact(company["id"], "form", status, contact_time, details)
    return {"company_id": company["id"], "status": status, "contact_time": contact_time, "details": details}

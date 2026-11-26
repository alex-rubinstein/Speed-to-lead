"""Phone number helpers (US numbers, E.164)."""

from __future__ import annotations

import re

import phonenumbers

PHONE_RE = re.compile(r"(?:\+?1[\s.\-]?)?\(?\b(\d{3})\)?[\s.\-]?(\d{3})[\s.\-]?(\d{4})\b")


def normalize(raw: str | None, region: str = "US") -> str | None:
    """Return the E.164 form of a phone number, or None if it isn't one."""
    if not raw:
        return None
    try:
        num = phonenumbers.parse(str(raw), region)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_possible_number(num):
        return None
    return phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164)


def pretty(e164: str) -> str:
    """(305) 555-0123 style, as a homeowner would type it."""
    digits = "".join(ch for ch in e164 if ch.isdigit())[-10:]
    if len(digits) != 10:
        return e164
    return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"


def looks_like_phone(text: str) -> bool:
    text = text.strip()
    return bool(text) and not re.search(r"[a-zA-Z]", text) and normalize(text) is not None


def find_phones(text: str) -> list[str]:
    """US phone numbers found in free text (e.g. a website), E.164, deduplicated."""
    found: list[str] = []
    for m in PHONE_RE.finditer(text or ""):
        e164 = normalize("".join(m.groups()))
        if e164 and e164 not in found:
            found.append(e164)
    return found

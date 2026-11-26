"""The fake prospect: one family (the Carters), one first name per company.

The first name and the email variant are the attribution keys when several
companies share the same callback number and mailbox.
"""

from __future__ import annotations

from itertools import combinations

from . import config
from .phones import pretty

LAST_NAME = "Carter"
# Plausible but uncommon among technicians' own first names, so "Hi Laura" can't be
# confused with "this is Mike from ...".
FIRST_NAMES = [
    "Laura", "Derek", "Megan", "Trevor", "Rachel", "Wesley", "Nicole", "Grant", "Amanda", "Colin",
    "Heather", "Spencer", "Vanessa", "Garrett", "Brooke", "Dustin", "Natalie", "Preston", "Lindsey", "Russell",
    "Monica", "Bradley", "Erin", "Clayton", "Tara", "Marcus", "Hannah", "Lucas", "Claire", "Owen",
]

CITY = "Miami"
NEIGHBORHOOD = "Kendall"
STATE = "FL"
ZIP = "33176"
STREET = "SW 88th St"

# The number is repeated in the message because some forms have no phone field.
MESSAGE = (
    "Hi, our central AC is about 15 years old and isn't keeping up anymore, so we're thinking "
    "about replacing it. Could someone give me a call at {phone} to go over options and pricing? "
    "Thanks! {first}"
)
SUBJECT = "AC replacement quote"

CALL_SCRIPT = (
    "Hi, this is {first} Carter, I'm in Kendall. Quick heads-up, I record my calls for my notes. "
    "Our central AC is about 15 years old and isn't keeping up, so we're thinking about replacing it. "
    "Could someone call me back with options and a quote? My number is {phone}. Thanks!"
)


def first_name(index: int) -> str:
    return FIRST_NAMES[index % len(FIRST_NAMES)]


def email_variants(address: str, count: int) -> list[str]:
    """Distinct spellings of one Gmail address (Gmail ignores dots).

    Each company gets its own spelling, so the To: header of a reply tells us
    which company answered. Non-Gmail addresses are returned unchanged.
    """
    if not address or "@" not in address:
        return [address] * count
    local, domain = address.split("@", 1)
    if domain.lower() not in {"gmail.com", "googlemail.com"}:
        return [address] * count

    letters = local.replace(".", "")
    natural, pos = [], 0
    for ch in local:
        if ch == ".":
            natural.append(pos)
        else:
            pos += 1
    positions = natural + [p for p in range(2, len(letters) - 1) if p not in natural]

    def spell(cuts: tuple[int, ...]) -> str:
        out, prev = [], 0
        for cut in sorted(cuts):
            out.append(letters[prev:cut])
            prev = cut
        out.append(letters[prev:])
        return ".".join(out) + "@" + domain

    variants = [address]
    seen = {address.lower()}
    for size in (1, 2, 3):
        for cuts in combinations(positions, size):
            if any(b - a < 2 for a, b in zip(sorted(cuts), sorted(cuts)[1:])):
                continue
            v = spell(cuts)
            if v.lower() not in seen:
                seen.add(v.lower())
                variants.append(v)
            if len(variants) >= count:
                return variants
    while len(variants) < count:
        variants.append(address)
    return variants


def for_company(company: dict, *, test: bool = False) -> dict:
    """Values the form filler can use for this company."""
    phone = config.TEST_PHONE if test or not config.ALLO_US_NUMBER else config.ALLO_US_NUMBER
    email = config.TEST_EMAIL if test else (company.get("persona_email") or config.GMAIL_ADDRESS)
    first = company.get("persona_first_name") or FIRST_NAMES[0]
    return {
        "first_name": first,
        "last_name": LAST_NAME,
        "full_name": f"{first} {LAST_NAME}",
        "email": email,
        "phone": pretty(phone),
        "phone_digits": "".join(ch for ch in phone if ch.isdigit())[-10:],
        "street": STREET,
        "city": CITY,
        "neighborhood": NEIGHBORHOOD,
        "state": STATE,
        "state_full": "Florida",
        "zip": ZIP,
        "subject": SUBJECT,
        "message": MESSAGE.format(phone=pretty(phone), first=first),
        "service_wanted": "AC replacement / new system installation (estimate)",
        "property_type": "Residential (single-family home)",
        "preferred_contact": "Phone call",
        "best_time": "Anytime",
        "heard_about_us": "Google",
        "is_existing_customer": "No",
    }

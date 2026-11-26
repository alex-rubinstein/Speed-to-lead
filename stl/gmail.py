"""Read the prospect's Gmail inbox (and spam folder) over IMAP."""

from __future__ import annotations

import email
import imaplib
import re
from datetime import date, timezone
from email.header import decode_header, make_header
from email.utils import getaddresses, parsedate_to_datetime

from . import config

TAG_RE = re.compile(r"<[^>]+>")


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _body(msg: email.message.Message) -> str:
    plain, html = "", ""
    for part in msg.walk() if msg.is_multipart() else [msg]:
        ctype = part.get_content_type()
        if part.get_content_disposition() == "attachment":
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        if ctype == "text/plain" and not plain:
            plain = text
        elif ctype == "text/html" and not html:
            html = TAG_RE.sub(" ", text)
    return re.sub(r"\s+", " ", plain or html).strip()


def _folders(conn: imaplib.IMAP4_SSL) -> list[str]:
    folders = ["INBOX"]
    _, listing = conn.list()
    for raw in listing or []:
        line = raw.decode(errors="replace")
        if "\\Junk" in line:
            folders.append(line.split(' "/" ')[-1])
    return folders


def fetch_since(since: date) -> list[dict]:
    if not (config.GMAIL_ADDRESS and config.GMAIL_APP_PASSWORD):
        return []
    conn = imaplib.IMAP4_SSL("imap.gmail.com")
    conn.login(config.GMAIL_ADDRESS, config.GMAIL_APP_PASSWORD)
    messages = []
    try:
        for folder in _folders(conn):
            if conn.select(folder, readonly=True)[0] != "OK":
                continue
            _, data = conn.search(None, f'(SINCE {since.strftime("%d-%b-%Y")})')
            for num in (data[0] or b"").split():
                _, msg_data = conn.fetch(num, "(RFC822)")
                msg = email.message_from_bytes(msg_data[0][1])
                try:
                    sent = parsedate_to_datetime(msg["Date"]).astimezone(timezone.utc)
                except Exception:
                    continue
                sender = getaddresses([msg.get("From", "")])
                to = [a for _, a in getaddresses(msg.get_all("To", []) + msg.get_all("Delivered-To", []))]
                messages.append({
                    "id": msg.get("Message-ID") or f"{folder}:{num.decode()}",
                    "date": sent.isoformat(timespec="seconds"),
                    "from_name": _decode(sender[0][0]) if sender else "",
                    "from_email": (sender[0][1] if sender else "").lower(),
                    "to": [a.lower() for a in to],
                    "subject": _decode(msg.get("Subject")),
                    "body": _body(msg)[:4000],
                    "folder": folder,
                })
    finally:
        conn.logout()
    return messages

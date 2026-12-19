"""Read-only Gmail helper for ATS email verification codes.

Only reads/searches messages. There is deliberately no send, draft, label, or delete
function in this module. Message fetching is delegated to a read-only reader callable
(e.g. a Gmail connector search) supplied by the caller.
"""
from __future__ import annotations

import re
from typing import Callable

ATS_SENDERS = {
    "greenhouse": ["greenhouse.io", "greenhouse-mail.io"],
    "ashby": ["ashbyhq.com"],
    "lever": ["lever.co", "hire.lever.co"],
}

CODE_PATTERNS = [
    r"(?:security|verification|confirmation|one[- ]time)\s+code(?:\s+is)?[:\s]+([A-Za-z0-9]{6,8})\b",
    r"\bcode[:\s]+([A-Za-z0-9]{6,8})\b",
    r"\b([A-Za-z0-9]{8})\b(?=[^\n]{0,40}(?:verification|security) code)",
]


def extract_code(text: str) -> str | None:
    if not text:
        return None
    for pat in CODE_PATTERNS:
        for m in re.finditer(pat, text, re.I):
            code = m.group(1)
            if re.search(r"\d", code) or code.isupper() or code.islower():
                if code.lower() in {"security", "required", "below", "please"}:
                    continue
                return code
    return None


def search_query(ats: str, newer_than: str = "1d") -> str:
    senders = ATS_SENDERS.get(ats, [])
    frm = " OR ".join(f"from:{s}" for s in senders) or "code"
    return f"({frm}) (code OR verification) newer_than:{newer_than}"


def find_verification_code(ats: str, reader: Callable[[str], list[dict]]) -> dict | None:
    """reader(query) -> list of {id, from, subject, body, date}; must be read-only."""
    msgs = reader(search_query(ats)) or []
    for m in msgs:  # reader returns newest first
        code = extract_code((m.get("subject") or "") + "\n" + (m.get("body") or ""))
        if code:
            return {"code": code, "message_id": m.get("id"), "from": m.get("from"), "date": m.get("date")}
    return None

"""Banned-term validation and dealbreaker detection."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEALBREAKERS = ROOT / "config" / "dealbreakers.json"

BANNED_PATTERNS = {
    "Kubernetes": r"\bkubernetes\b|\bk8s\b",
    "CUI": r"\bcui\b",
    "UCSD": r"\bucsd\b|uc san diego|university of california,? san diego",
}

# Forms of the G2 title that must not appear; the title is "Senior Software Engineer".
G2_TITLE_BAD = (r"g2[^\n.]{0,80}\b(lead|principal|staff|junior|jr\.?)\s+(\w+\s+)?engineer"
                r"|\b(lead|principal|staff|junior|jr\.?)\s+(\w+\s+)?engineer\b[^\n.]{0,40}\b(at|with) g2")


def check_banned(text: str | None) -> list[str]:
    if not text:
        return []
    hits = [name for name, pat in BANNED_PATTERNS.items() if re.search(pat, text, re.I)]
    if re.search(G2_TITLE_BAD, text, re.I):
        hits.append("G2 title must be Senior Software Engineer")
    return hits


def validate_draft(text: str | None) -> dict:
    hits = check_banned(text)
    return {"ok": not hits, "violations": hits}


def load_dealbreakers(path: Path = DEALBREAKERS) -> dict:
    return json.loads(path.read_text())


def _money(s: str) -> list[float]:
    vals = []
    for m in re.finditer(r"\$\s?(\d{2,3}(?:[,.]\d{3})|\d{2,3}(?:\.\d+)?)\s*([kK])?", s or ""):
        num = m.group(1).replace(",", "")
        v = float(num)
        if m.group(2) or v < 1000:
            v *= 1000
        vals.append(v)
    return vals


def _onsite_is_travel_only(blob: str, m) -> bool:
    """True when an onsite/hybrid mention only describes occasional travel or events,
    e.g. "Travel up to 25% of the time for onsite test and integration events"."""
    start = max(blob.rfind(".", 0, m.start()), blob.rfind("\n", 0, m.start())) + 1
    ends = [i for i in (blob.find(".", m.end()), blob.find("\n", m.end())) if i != -1]
    end = min(ends) if ends else len(blob)
    sent = blob[start:end]
    if not re.search(r"\btravel", sent, re.I):
        return False
    after = blob[m.end():end]
    before = blob[start:m.start()]
    # "onsite <place>" / "hybrid role" style location statements still count
    if re.search(r"^\s*(in|at|from|near)\b", after, re.I):
        return False
    if re.search(r"\b(role|position|job|schedule|policy|requirement)\b", after[:25], re.I):
        return False
    if re.search(r"(must|required to|expected to)\s+(be|work)\s*$", before[-30:], re.I):
        return False
    if re.search(r"\bdays?\s+(a|per)\s+week", sent, re.I):
        return False
    event_after = re.search(r"^[^.;]{0,40}\b(events?|visits?|trips?|meetings?|offsites?|sessions?|testing|tests?|integration)\b", after, re.I)
    travel_event = re.search(r"\b(events?|visits?|trips?|offsites?)\b", sent, re.I) and re.search(r"\d+\s*%|occasional|periodic|sometimes", sent, re.I)
    return bool(event_after or travel_event)


def find_dealbreakers(form_texts: list[str], posting_text: str = "", pay: str = "",
                      location: str = "", cfg: dict | None = None) -> list[dict]:
    cfg = cfg or load_dealbreakers()
    flags = []
    form_blob = "\n".join(t for t in form_texts if t)
    for rule in cfg["rules"]:
        scopes = rule.get("scope", ["form", "posting"])
        blobs = []
        if "form" in scopes:
            blobs.append(("form", form_blob))
        if "posting" in scopes:
            blobs.append(("posting", (posting_text or "") + "\n" + (location or "")))
        for scope, blob in blobs:
            for pat in rule["patterns"]:
                for m in re.finditer(pat, blob, re.I):
                    window = blob[max(0, m.start() - 160): m.end() + 160]
                    if rule.get("requires_required_context") and scope == "posting":
                        if not any(re.search(c, window, re.I) for c in rule.get("context_patterns", [])):
                            continue
                    if rule["id"] == "onsite_outside_san_diego" and _onsite_is_travel_only(blob, m):
                        continue
                    if rule.get("unless_patterns") and any(re.search(u, window, re.I) for u in rule["unless_patterns"]):
                        continue
                    if rule["id"] == "onsite_outside_san_diego" and scope == "form":
                        # a form asking about onsite/relocation is only a flag if it names a place
                        pass
                    flags.append({
                        "rule": rule["id"], "severity": rule["severity"], "scope": scope,
                        "message": rule["message"],
                        "evidence": re.sub(r"\s+", " ", window).strip()[:240],
                    })
                    break
                else:
                    continue
                break
    floor = cfg.get("salary_floor_usd", 150000)
    vals = _money(pay)
    if vals and max(vals) < floor:
        flags.append({"rule": "salary_below_floor", "severity": "block", "scope": "sheet",
                      "message": f"Listed pay tops out below ${floor:,}", "evidence": pay})
    # dedupe by rule+scope
    seen, out = set(), []
    for f in flags:
        k = (f["rule"], f["scope"])
        if k not in seen:
            seen.add(k)
            out.append(f)
    return out

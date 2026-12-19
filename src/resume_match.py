"""Match tracker roles to tailored resume PDFs by normalized company/role filename.

The resume manifest's row numbers are stale (rows were removed from the sheet), so
matching uses company + title. When one company/title maps to several resumes (e.g.
two Vannevar Labs "Senior Software Engineer" roles), the posting text / URL is used to
pick one; if that is not decisive the result is AMBIGUOUS with the candidates listed.
"""
from __future__ import annotations

import difflib
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

TAILORED_DIR = Path(os.environ.get("JOB_APPLIER_RESUMES_DIR", ROOT / "resumes" / "tailored"))
PREFIX = os.environ.get("JOB_APPLIER_RESUME_PREFIX", "Jane_Doe_Resume_")
JDS = TAILORED_DIR / "work" / "jds.json"


def norm(s: str) -> str:
    s = s.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", "_", s)
    return s.strip("_")


def list_resumes(directory: Path = TAILORED_DIR) -> list[dict]:
    out = []
    for p in sorted(directory.glob(PREFIX + "*.pdf")):
        slug = p.stem[len(PREFIX):]
        out.append({"slug": slug, "norm": norm(slug), "path": str(p)})
    return out


def _jd_text_for_url(url: str) -> str:
    try:
        d = json.loads(JDS.read_text())
    except Exception:
        return ""
    key = url.split("?")[0].rstrip("/")
    for v in d.values():
        if str(v.get("url", "")).split("?")[0].rstrip("/") == key:
            return v.get("jd", "") or ""
    # match by job id when hosts differ (embedded boards)
    ids = re.findall(r"\d{6,}|[0-9a-f]{8}-[0-9a-f-]{27}", url)
    for v in d.values():
        if ids and any(i in str(v.get("url", "")) for i in ids):
            return v.get("jd", "") or ""
    return ""


def match_resume(company: str, title: str, url: str = "", posting_text: str = "",
                 directory: Path = TAILORED_DIR) -> dict:
    resumes = list_resumes(directory)
    target = norm(f"{company} {title}")
    exact = [r for r in resumes if r["norm"] == target]
    if exact:
        return {"status": "matched", "path": exact[0]["path"], "method": "exact", "candidates": []}

    co = norm(company)
    # company prefix, then title similarity
    pool = [r for r in resumes if r["norm"].startswith(co + "_") or r["norm"] == co]
    if not pool:
        first = co.split("_")[0]
        pool = [r for r in resumes if r["norm"].split("_")[0] == first]
    tnorm = norm(title)
    scored = []
    for r in pool:
        rest = r["norm"][len(co):].strip("_") if r["norm"].startswith(co) else r["norm"]
        ratio = difflib.SequenceMatcher(None, tnorm, rest).ratio()
        prefix = rest.startswith(tnorm) or tnorm.startswith(rest)
        scored.append((ratio + (0.3 if prefix else 0), r, rest, prefix))
    scored.sort(key=lambda x: -x[0])
    good = [s for s in scored if s[0] >= 0.75]
    if not good:
        return {"status": "MISSING", "path": None, "method": "none",
                "candidates": [s[1]["path"] for s in scored[:3]]}
    # candidates that extend the title with a suffix (e.g. _Geospatial) are ambiguous
    top = good[0]
    ties = [s for s in good if s[3] and (s[2].startswith(tnorm) or tnorm.startswith(s[2]))]
    if len(good) > 1 and abs(good[0][0] - good[1][0]) < 0.08:
        ties = ties or good[:2]
    if len(ties) > 1:
        text = (posting_text or "") + " " + _jd_text_for_url(url)
        text_n = norm(text)
        picks = []
        for s in ties:
            suffix = s[2][len(tnorm):].strip("_") if s[2].startswith(tnorm) else ""
            words = [w for w in suffix.split("_") if len(w) > 3]
            hits = sum(text_n.count(w) for w in words)
            picks.append((hits, s))
        picks.sort(key=lambda x: -x[0])
        if picks and picks[0][0] > 0 and (len(picks) == 1 or picks[0][0] > picks[1][0]):
            return {"status": "matched", "path": picks[0][1][1]["path"],
                    "method": "disambiguated_by_posting_text", "candidates": [s[1]["path"] for s in ties]}
        return {"status": "AMBIGUOUS", "path": None, "method": "tie",
                "candidates": [s[1]["path"] for s in ties]}
    return {"status": "matched", "path": top[1]["path"], "method": "fuzzy", "candidates": []}

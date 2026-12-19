"""Pass 1 (Scout, read-only).

Reads "Not applied" rows from the tracker, opens each posting in headless Chromium
with a read-only network guard, checks whether it is live, detects the ATS, and
scrapes the application form fields and custom questions into data/scout_queue.json.

Nothing is typed into a form, no file is uploaded, and no button is clicked except
opening a dropdown to read its options.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ats as atsmod  # noqa: E402
import sheet_source as sheet  # noqa: E402
from safety import NetworkGuard  # noqa: E402

SRC = Path(__file__).resolve().parent
DATA = sheet.DATA_DIR
SCRAPE_JS = (SRC / "scrape_fields.js").read_text()
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140 Safari/537.36"

CLOSED_PATTERNS = [
    r"job (posting )?(you're looking for )?(might have|has been) closed",
    r"no longer (accepting|available|open)",
    r"position (has been|is) (filled|closed)",
    r"job not found", r"posting not found", r"couldn't find anything here",
    r"this job is no longer", r"job you are looking for is no longer",
    r"page not found", r"404 error",
]

STANDARD_LABELS = [
    r"^(first|last|full|preferred|legal) name", r"^name$", r"e-?mail", r"^phone", r"resume|\bcv\b",
    r"cover letter", r"linkedin", r"github", r"website|portfolio|other website", r"^country", r"location",
    r"^(current )?company$", r"preferred name", r"^city", r"address", r"pronouns",
]
EEO_LABELS = [
    r"gender", r"hispanic|latino", r"race|ethnic", r"veteran", r"disabilit", r"sexual orientation",
    r"transgender", r"self-identif", r"pronouns",
]


def http_json(url: str, timeout: int = 20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return None, None


def classify_field(f: dict) -> str:
    lab = (f.get("label") or "").lower()
    if any(re.search(p, lab) for p in EEO_LABELS):
        return "eeo"
    if any(re.search(p, lab) for p in STANDARD_LABELS):
        return "standard"
    if f.get("kind") in ("textarea",):
        return "custom_question"
    if f.get("kind") in ("text", "email", "url") and len(lab) > 60:
        return "custom_question"
    return "screening_question"


def resolve_greenhouse_board(job: sheet.JobRow, job_id: str) -> tuple[str | None, dict | None, int | None]:
    cands = []
    slug = re.sub(r"[^a-z0-9]", "", job.company.lower())
    cands += [slug, slug.replace("labs", ""), slug + "s"]
    host = re.sub(r"^(www|careers|jobs)\.", "", urllib.parse.urlparse(job.url).netloc.lower())
    cands.append(host.split(".")[0])
    for b in dict.fromkeys(c for c in cands if c):
        st, data = http_json(f"https://boards-api.greenhouse.io/v1/boards/{b}/jobs/{job_id}?questions=true")
        if st == 200 and data:
            return b, data, st
    return None, None, st if cands else None


import urllib.parse  # noqa: E402
import urllib.error  # noqa: E402


def greenhouse_api_fields(data: dict) -> list[dict]:
    out = []
    type_map = {
        "input_text": "text", "textarea": "textarea", "input_file": "file",
        "multi_value_single_select": "combobox", "multi_value_multi_select": "checkbox_group",
    }

    def add(q, section):
        files = [f for f in q.get("fields", [])]
        if not files:
            return
        f0 = files[0]
        if f0["type"] == "input_file":
            kind = "file"
        else:
            kind = type_map.get(f0["type"], f0["type"])
        label = q.get("label", "").strip()
        if label in ("VeteranStatus",):
            label = "Veteran Status"
        out.append({
            "label": label, "kind": kind, "type": f0["type"], "id": f0.get("name", ""),
            "name": f0.get("name", ""), "required": bool(q.get("required")),
            "options": [v["label"] for v in f0.get("values", [])], "section": section,
        })

    for q in data.get("questions", []):
        add(q, "application")
    for q in data.get("location_questions", []) or []:
        add(q, "location")
    for block in data.get("compliance", []) or []:
        for q in block.get("questions", []):
            add(q, "eeo")
    demo = data.get("demographic_questions") or {}
    for q in demo.get("questions", []) or []:
        out.append({
            "label": q.get("label", "").strip(), "kind": q.get("type", ""), "type": q.get("type", ""),
            "id": "", "name": "", "required": bool(q.get("required")),
            "options": [o.get("label") for o in q.get("answer_options", [])], "section": "demographic",
        })
    return out


def combobox_options(page, locator) -> list[str]:
    try:
        locator.scroll_into_view_if_needed(timeout=2000)
        locator.click(timeout=3000)
        page.wait_for_timeout(500)
        opts = page.locator("[role=option]:visible")
        vals = [re.sub(r"\s+", " ", t).strip() for t in opts.all_inner_texts()]
        page.keyboard.press("Escape")
        page.wait_for_timeout(150)
        return [v for v in vals if v][:200]
    except Exception:
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        return []


def check_live(status: int | None, final_url: str, text: str, original_url: str) -> tuple[str, str]:
    if status in (404, 410):
        return "closed", f"HTTP {status}"
    if status and status >= 500:
        return "unknown", f"HTTP {status}"
    low = text.lower()
    for p in CLOSED_PATTERNS:
        if re.search(p, low):
            return "closed", f"page says: {p}"
    # redirected to a listing page that dropped the job id
    ids = re.findall(r"\d{6,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", original_url)
    if ids and not any(i.lower() in final_url.lower() for i in ids):
        return "closed", f"redirected to {final_url}"
    return "live", f"HTTP {status}"


def find_form_frame(page):
    best, best_n = page.main_frame, 0
    for fr in page.frames:
        try:
            n = fr.locator("input:not([type=hidden]), textarea, select").count()
        except Exception:
            n = 0
        if n > best_n:
            best, best_n = fr, n
    return best, best_n


def scout_one(ctx, job: sheet.JobRow, read_options: bool = True) -> dict:
    entry = job.to_dict()
    ats = atsmod.detect_ats(job.url)
    entry.update({"ats": ats, "status_live": "unknown", "live_reason": "", "fields": [],
                  "custom_questions": [], "field_count": 0, "custom_question_count": 0,
                  "posting_text": "", "errors": []})
    board = None
    gh_data = None

    if ats == "greenhouse":
        b, jid = atsmod.greenhouse_ids(job.url)
        if jid:
            if b:
                st, gh_data = http_json(f"https://boards-api.greenhouse.io/v1/boards/{b}/jobs/{jid}?questions=true")
                board = b if st == 200 else None
                if st in (404,):
                    entry["status_live"], entry["live_reason"] = "closed", "Greenhouse API HTTP 404"
            else:
                board, gh_data, st = resolve_greenhouse_board(job, jid)
                if not board:
                    entry["greenhouse_board"] = None
        entry["greenhouse_board"] = board
    if ats == "ashby":
        org, jid = atsmod.ashby_ids(job.url)
        st, data = http_json(f"https://api.ashbyhq.com/posting-api/job-board/{org}")
        if st == 200 and data is not None:
            ids = {j.get("id") for j in data.get("jobs", [])}
            if jid not in ids:
                entry["status_live"], entry["live_reason"] = "closed", "not in Ashby public job board list"
            else:
                j = next(x for x in data["jobs"] if x.get("id") == jid)
                entry["posting_text"] = (j.get("descriptionPlain") or "")[:20000]
                entry["ashby_location"] = j.get("location")
    if ats == "lever":
        org, jid = atsmod.lever_ids(job.url)
        st, data = http_json(f"https://api.lever.co/v0/postings/{org}/{jid}")
        if st == 404:
            entry["status_live"], entry["live_reason"] = "closed", "Lever API HTTP 404"
        elif st == 200 and data:
            entry["posting_text"] = (data.get("descriptionPlain") or "")[:20000]

    app_url = atsmod.application_url(ats, job.url, board)
    if ats == "workable" and not urllib.parse.urlparse(app_url).path.rstrip("/").endswith("/apply"):
        app_url = app_url.rstrip("/") + "/apply/"
    entry["application_url"] = app_url
    if ats == "greenhouse" and "greenhouse.io" not in job.url and not board:
        # try the company page; embedded form may be in an iframe
        app_url = job.url

    page = ctx.new_page()
    guard = ctx._guard  # type: ignore[attr-defined]
    before = len(guard.blocked)
    try:
        resp = page.goto(app_url, wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_selector("input, textarea, select", timeout=12000)
        except Exception:
            pass
        page.wait_for_timeout(2500)
        status = resp.status if resp else None
        text = page.inner_text("body") if page.locator("body").count() else ""
        entry["http_status"] = status
        entry["final_url"] = page.url
        if entry["status_live"] == "unknown" or entry["status_live"] == "live":
            live, reason = check_live(status, page.url, text, job.url if ats != "greenhouse" else app_url)
            if entry["status_live"] != "closed":
                entry["status_live"], entry["live_reason"] = live, reason
        if ats == "custom" or ats in ("icims", "workable"):
            html = page.content()
            detected = atsmod.detect_ats(job.url, html + " ".join(f.url for f in page.frames))
            if detected != "custom":
                entry["ats"] = ats = detected
        if not entry["posting_text"]:
            entry["posting_text"] = text[:20000]
        if gh_data and not entry["posting_text"]:
            pass

        fr, n = find_form_frame(page)
        fields = fr.evaluate(SCRAPE_JS) if n else []
        if gh_data:
            api_fields = greenhouse_api_fields(gh_data)
            # prefer API fields (they include options); keep DOM-only extras
            api_labels = {f["label"].lower() for f in api_fields}
            extras = [f for f in fields if f["label"].lower() not in api_labels and f["kind"] != "file"
                      and not any(f["label"].lower().startswith(a[:25]) for a in api_labels if a)]
            fields = api_fields + extras
            entry["fields_source"] = "greenhouse_api+dom"
        else:
            entry["fields_source"] = "dom"
            if read_options:
                combos = fr.locator("input[role=combobox]")
                for i in range(combos.count()):
                    c = combos.nth(i)
                    cid = c.get_attribute("id") or ""
                    if "search" in cid:
                        continue
                    opts = combobox_options(fr, c)
                    if not opts:
                        continue
                    # match to field by label
                    lab = fr.evaluate("(e) => { const l = e.id && document.querySelector(`label[for='${CSS.escape(e.id)}']`); if (l) return l.innerText; const fe = e.closest('.ashby-application-form-field-entry'); const l2 = fe && fe.querySelector('label'); return l2 ? l2.innerText : (e.getAttribute('aria-label') || ''); }", c.element_handle())
                    lab_c = re.sub(r"\s+", " ", lab or "").replace("*", "").strip().lower()
                    for f in fields:
                        if f["kind"] == "combobox" and f["label"].lower().strip() == lab_c and not f["options"]:
                            f["options"] = opts
                            break
                    else:
                        for f in fields:
                            if not f["label"] and f["kind"] == "combobox":
                                f["options"] = opts
                                break
        fields = [f for f in fields if f.get("type") != "input_hidden"
                  and not (f["label"].strip().lower() == "search" and "iti" in (f.get("id") or ""))]
        for f in fields:
            f["category"] = classify_field(f)
            if f.get("section") in ("eeo", "demographic"):
                f["category"] = "eeo"
        entry["fields"] = fields
        entry["custom_questions"] = [f for f in fields if f["category"] in ("custom_question", "screening_question")]
        entry["field_count"] = len(fields)
        entry["custom_question_count"] = len(entry["custom_questions"])
        if entry["status_live"] == "live" and not fields and ats in atsmod.SUPPORTED:
            entry["errors"].append("no form fields found")
    except Exception as e:
        entry["errors"].append(f"{type(e).__name__}: {str(e)[:200]}")
    finally:
        entry["blocked_requests"] = guard.blocked[before:]
        page.close()
    entry["automation"] = "supported" if ats in atsmod.SUPPORTED else "assisted_manual"
    return entry


def main(argv=None):
    ap = argparse.ArgumentParser(description="Pass 1: read-only scout of Not applied postings")
    ap.add_argument("--csv", default=str(sheet.DEFAULT_CSV))
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--ats", default=None, help="comma list, e.g. greenhouse,ashby,lever")
    ap.add_argument("--rows", default=None, help="comma list of sheet row numbers to scout")
    ap.add_argument("--out", default=str(DATA / "scout_queue.json"))
    ap.add_argument("--no-options", action="store_true", help="skip opening dropdowns to read options")
    ap.add_argument("--headed", action="store_true")
    a = ap.parse_args(argv)

    rows = sheet.not_applied(sheet.load_csv(a.csv))
    if a.rows:
        want = {int(x) for x in a.rows.split(",")}
        rows = [r for r in rows if r.row in want]
    if a.ats:
        want_ats = {x.strip().lower() for x in a.ats.split(",")}
        rows = [r for r in rows if atsmod.detect_ats(r.url) in want_ats]
    if a.limit:
        rows = rows[: a.limit]

    from playwright.sync_api import sync_playwright
    results = []
    with sync_playwright() as p:
        b = p.chromium.launch(headless=not a.headed)
        ctx = b.new_context(user_agent=UA, viewport={"width": 1280, "height": 1600})
        guard = NetworkGuard("readonly")
        guard.install(ctx)
        ctx._guard = guard  # type: ignore[attr-defined]
        for r in rows:
            e = scout_one(ctx, r, read_options=not a.no_options)
            results.append(e)
            print(f"row {r.row:>3} {r.company:<22} {e['ats']:<10} {e['status_live']:<8} "
                  f"fields={e['field_count']:<3} custom={e['custom_question_count']:<3} "
                  f"blocked={len(e['blocked_requests'])} {e['live_reason']}", flush=True)
        b.close()

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": a.csv, "read_only": True, "count": len(results), "roles": results,
    }, indent=2))
    print(f"wrote {out} ({len(results)} roles)")


if __name__ == "__main__":
    main()

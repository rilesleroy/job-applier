"""Pass 3: Playwright filler for Greenhouse, Ashby and Lever.

Default mode is fill-and-pause (dry run): the tailored resume is uploaded FIRST, the
ATS auto-parse is allowed to settle, fields are filled/overwritten, a full-page
pre-submit screenshot is saved, and the run stops before Submit.

Clicking Submit is only possible when ALL THREE are true:
  1. --allow-submit is passed,
  2. ALLOW_REAL_SUBMIT=1 is set in the environment,
  3. the role has "approved_for_submit": true in the queue.
Otherwise the browser context runs behind a read-only network guard that aborts every
non-GET request except Ashby's read-only GraphQL queries, and a DOM guard that
cancels form submit events.

icims / workable / custom roles are not filled; they are written out as
assisted_manual with the matched resume and drafted answers.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sheet_source as sheet  # noqa: E402
from safety import NetworkGuard, SubmitBlocked, submit_gate  # noqa: E402
from validators import check_banned  # noqa: E402

DATA = sheet.DATA_DIR
SHOTS = DATA / "screenshots"
SUPPORTED = ("greenhouse", "ashby", "lever")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140 Safari/537.36"


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def fillable_values(role: dict) -> tuple[list[dict], list[dict]]:
    """Return (text/choice fields to fill, skipped fields with reasons)."""
    todo, skipped = [], []
    for m in role.get("mapped_fields", []):
        if m.get("profile_key") in ("resume_file", "cover_letter"):
            continue
        if m.get("status") == "ok" and m.get("value") not in (None, ""):
            todo.append(m)
        else:
            skipped.append({"label": m.get("label"), "reason": m.get("status")})
    for q in role.get("questions", []):
        val = q.get("answer") if q.get("answer") is not None else q.get("value")
        if val not in (None, "") and q.get("status") in ("approved", "needs_review", "ok"):
            todo.append({**q, "value": val})
        else:
            skipped.append({"label": q.get("label"), "reason": q.get("status")})
    for e in role.get("eeo_fields", []):
        if e.get("status") == "ok" and e.get("value"):
            todo.append(e)
        else:
            skipped.append({"label": e.get("label"), "reason": e.get("status")})
    return todo, skipped


class Filler:
    ats = "generic"

    def __init__(self, page, frame, log: list):
        self.page = page
        self.fr = frame
        self.log = log

    # ---- resume
    def resume_input(self):
        raise NotImplementedError

    def upload_resume(self, path: str) -> None:
        inp = self.resume_input()
        inp.set_input_files(path)
        self.log.append({"action": "upload_resume", "file": Path(path).name})

    def wait_for_parse(self, timeout_ms: int = 8000) -> None:
        # Wait until the resume filename shows up and auto-filled values stop changing.
        self.page.wait_for_timeout(1500)
        last = None
        stable = 0
        waited = 1500
        while waited < timeout_ms:
            snap = self.fr.evaluate(
                "() => [...document.querySelectorAll('input[type=text],input[type=email],input[type=tel]')].map(i => i.value).join('|')"
                " + '#' + document.body.innerText.length")
            if snap == last:
                stable += 1
                if stable >= 3:
                    break
            else:
                stable = 0
            last = snap
            self.page.wait_for_timeout(500)
            waited += 500
        self.log.append({"action": "parse_settled", "waited_ms": waited})

    # ---- locating
    def locate(self, field: dict):
        """Return a locator for the field, by id/name first, then by label."""
        fid = field.get("id") or ""
        name = field.get("name") or ""
        if fid:
            loc = self.fr.locator(f"[id={json.dumps(fid)}]")
            if loc.count():
                return loc.first
        if name:
            loc = self.fr.locator(f"[name={json.dumps(name)}]")
            if loc.count() == 1:
                return loc.first
        label = field.get("label") or ""
        return self.locate_by_label(label)

    def locate_by_label(self, label: str):
        lab = self.fr.get_by_label(re.compile(r"^\s*" + re.escape(label), re.I))
        if lab.count():
            return lab.first
        return None

    def container_for_label(self, label: str):
        return None

    # ---- filling
    def fill_field(self, field: dict) -> dict:
        value = str(field["value"])
        kind = field.get("kind")
        label = field.get("label") or ""
        res = {"label": label, "kind": kind, "value": value}
        try:
            if kind == "combobox":
                ok = self.fill_combobox(field, value)
            elif kind == "select":
                ok = self.fill_select(field, value)
            elif kind in ("radio", "checkbox_group"):
                ok = self.fill_choice(field, value)
            elif kind == "yesno":
                ok = self.fill_yesno(field, value)
            elif kind == "checkbox":
                ok = self.fill_checkbox(field, value)
            else:
                loc = self.locate(field)
                if loc is None:
                    ok = False
                else:
                    loc.fill("")
                    loc.fill(value)
                    ok = loc.input_value() == value
            res["ok"] = bool(ok)
        except Exception as e:
            res["ok"] = False
            res["error"] = f"{type(e).__name__}: {str(e)[:160]}"
        self.log.append({"action": "fill", **res})
        return res

    def fill_combobox(self, field, value) -> bool:
        loc = self.locate(field)
        if loc is None:
            return False
        loc.scroll_into_view_if_needed()
        loc.click()
        self.page.wait_for_timeout(300)
        try:
            loc.fill(value)
            self.page.wait_for_timeout(400)
        except Exception:
            pass
        opts = self.fr.locator("[role=option]:visible")
        n = opts.count()
        target = None
        for i in range(n):
            t = norm(opts.nth(i).inner_text())
            if t == norm(value):
                target = opts.nth(i)
                break
        if target is None:
            for i in range(n):
                if norm(opts.nth(i).inner_text()).startswith(norm(value)):
                    target = opts.nth(i)
                    break
        if target is None:
            self.page.keyboard.press("Escape")
            return False
        target.click()
        self.page.wait_for_timeout(250)
        shown = self.combobox_value(loc)
        return norm(value) in norm(shown) if shown else True

    def combobox_value(self, loc) -> str:
        try:
            return loc.evaluate(
                "e => { const c = e.closest('.select__control, [class*=control], .select');"
                " const v = c && c.querySelector('[class*=single-value], [class*=singleValue]');"
                " return v ? v.innerText : (e.dataset.value || e.value || ''); }")
        except Exception:
            return ""

    def fill_select(self, field, value) -> bool:
        loc = self.locate(field)
        if loc is None:
            return False
        try:
            loc.select_option(label=value)
        except Exception:
            opts = loc.locator("option")
            for i in range(opts.count()):
                if norm(opts.nth(i).inner_text()).startswith(norm(value)):
                    loc.select_option(index=i)
                    break
            else:
                return False
        return True

    def _group(self, field):
        raise NotImplementedError

    def fill_choice(self, field, value) -> bool:
        grp = self._group(field)
        if grp is None:
            return False
        inputs = grp.locator("input[type=radio], input[type=checkbox]")
        for i in range(inputs.count()):
            inp = inputs.nth(i)
            lab = inp.evaluate(
                "e => { const l = e.id && document.querySelector(`label[for='${CSS.escape(e.id)}']`);"
                " if (l) return l.innerText; const w = e.closest('label'); return w ? w.innerText : (e.value || ''); }")
            if norm(lab) == norm(value) or norm(lab).startswith(norm(value)):
                inp.check(force=True)
                return inp.is_checked()
        return False

    def fill_yesno(self, field, value) -> bool:
        return self.fill_choice(field, value)

    def fill_checkbox(self, field, value) -> bool:
        loc = self.locate(field)
        if loc is None:
            return False
        want = norm(value) in ("yes", "true", "checked", "on")
        if want:
            loc.check(force=True)
        else:
            loc.uncheck(force=True)
        return loc.is_checked() == want

    # ---- submit
    def submit_locator(self):
        raise NotImplementedError


class GreenhouseFiller(Filler):
    ats = "greenhouse"

    def resume_input(self):
        loc = self.fr.locator("input#resume")
        if loc.count():
            return loc.first
        return self.fr.locator("input[type=file]").first

    def submit_locator(self):
        return self.fr.locator("button[type=submit], input[type=submit], #submit_app").first

    def _group(self, field):
        lab = field["label"]
        c = self.fr.locator("fieldset, .field").filter(has_text=lab)
        return c.first if c.count() else None


class AshbyFiller(Filler):
    ats = "ashby"

    def resume_input(self):
        loc = self.fr.locator("input#_systemfield_resume")
        if loc.count():
            return loc.first
        return self.fr.locator(".ashby-application-form-field-entry input[type=file]").first

    def entry(self, label: str):
        entries = self.fr.locator(".ashby-application-form-field-entry")
        for i in range(entries.count()):
            t = entries.nth(i).locator("label.ashby-application-form-question-title")
            if t.count() and norm(t.first.inner_text()).rstrip("*") .strip() == norm(label):
                return entries.nth(i)
        for i in range(entries.count()):
            t = entries.nth(i).locator("label.ashby-application-form-question-title")
            if t.count() and norm(label) and norm(label)[:40] in norm(t.first.inner_text()):
                return entries.nth(i)
        return None

    def locate(self, field):
        fid = field.get("id") or ""
        if fid:
            loc = self.fr.locator(f"[id={json.dumps(fid)}]")
            if loc.count():
                return loc.first
        e = self.entry(field.get("label") or "")
        if e is not None:
            inp = e.locator("input:not([type=hidden]):not([type=file]), textarea, select")
            if inp.count():
                return inp.first
        if (field.get("label") or "").lower() == "phone":
            t = self.fr.locator("input[type=tel]")
            if t.count():
                return t.first
        return None

    def _group(self, field):
        return self.entry(field.get("label") or "")

    def fill_yesno(self, field, value) -> bool:
        e = self.entry(field.get("label") or "")
        if e is None:
            return False
        btn = e.locator(".ashby-application-form-input-yesno button").filter(
            has_text=re.compile(r"^\s*" + re.escape(value) + r"\s*$", re.I))
        if not btn.count():
            return False
        btn.first.click()
        self.page.wait_for_timeout(200)
        return btn.first.get_attribute("aria-pressed") == "true"

    def combobox_value(self, loc) -> str:
        try:
            return loc.input_value()
        except Exception:
            return ""

    def fill_combobox(self, field, value) -> bool:
        loc = self.locate(field)
        if loc is None:
            return False
        loc.click()
        loc.fill("")
        loc.type(value, delay=40)
        self.page.wait_for_timeout(1200)
        opts = self.page.locator("[role=option]:visible")
        for i in range(opts.count()):
            if norm(value) in norm(opts.nth(i).inner_text()):
                opts.nth(i).click()
                self.page.wait_for_timeout(300)
                return True
        self.page.keyboard.press("Escape")
        return False

    def submit_locator(self):
        return self.fr.locator(".ashby-application-form-submit-button, button:has-text('Submit Application')").first


class LeverFiller(Filler):
    ats = "lever"

    def resume_input(self):
        loc = self.fr.locator("input#resume-upload-input, input[name=resume]")
        return loc.first

    def locate(self, field):
        name = field.get("name") or ""
        if name:
            loc = self.fr.locator(f"[name={json.dumps(name)}]")
            if loc.count():
                return loc.first
        label = norm(field.get("label"))
        qs = self.fr.locator("li.application-question, .application-question")
        for i in range(qs.count()):
            q = qs.nth(i)
            l = q.locator(".application-label")
            if l.count() and norm(l.first.inner_text()).replace("\u2731", "").strip() == label:
                inp = q.locator("input:not([type=hidden]):not([type=file]), textarea, select")
                if inp.count():
                    return inp.first
        return None

    def _group(self, field):
        label = norm(field.get("label"))
        qs = self.fr.locator("li.application-question, .application-question")
        for i in range(qs.count()):
            q = qs.nth(i)
            l = q.locator(".application-label")
            if l.count() and label[:40] in norm(l.first.inner_text()):
                return q
        return None

    def wait_for_parse(self, timeout_ms: int = 8000) -> None:
        try:
            self.fr.locator(".resume-upload-success, .resume-upload-filename").first.wait_for(timeout=timeout_ms)
        except Exception:
            pass
        super().wait_for_parse(timeout_ms)

    def submit_locator(self):
        return self.fr.locator("#btn-submit, button[type=submit], .template-btn-submit").first


FILLERS = {"greenhouse": GreenhouseFiller, "ashby": AshbyFiller, "lever": LeverFiller}


def find_form_frame(page):
    best, best_n = page.main_frame, 0
    for fr in page.frames:
        try:
            n = fr.locator("input:not([type=hidden]), textarea, select").count()
        except Exception:
            n = 0
        if n > best_n:
            best, best_n = fr, n
    return best


def process_role(browser, role: dict, mode: str, allow_submit: bool, url_override: str | None = None,
                 shots_dir: Path = SHOTS, headless: bool = True) -> dict:
    ats = role.get("ats")
    result = {"row": role.get("row"), "company": role.get("company"), "title": role.get("title"),
              "ats": ats, "url": url_override or role.get("application_url") or role.get("url"),
              "mode": mode, "actions": [], "filled": [], "skipped": [], "errors": []}
    resume = (role.get("resume") or {}).get("path")
    if ats not in SUPPORTED:
        result.update({"result": "assisted_manual", "resume_path": resume,
                       "drafted_answers": [{"label": q.get("label"), "answer": q.get("answer") or q.get("value")}
                                           for q in role.get("questions", [])]})
        return result
    if not resume or not Path(resume).exists():
        result.update({"result": "skipped", "errors": ["resume MISSING"]})
        return result

    wants_submit = mode == "batch-approve-submit"
    gate_ok, gate_missing = submit_gate(allow_submit, role)
    may_submit = wants_submit and gate_ok
    result["submit_gate"] = {"requested": wants_submit, "open": gate_ok, "missing": gate_missing,
                             "will_submit": may_submit}

    # banned-term check before typing anything
    todo, skipped = fillable_values(role)
    bad = [{"label": f.get("label"), "terms": check_banned(str(f.get("value")))} for f in todo if check_banned(str(f.get("value")))]
    if bad:
        result.update({"result": "blocked_banned_term", "banned": bad})
        return result

    guard = NetworkGuard("live" if may_submit else "readonly")
    ctx = browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 1600})
    guard.install(ctx)
    page = ctx.new_page()
    try:
        page.goto(result["url"], wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_selector("input, textarea", timeout=15000)
        except Exception:
            pass
        page.wait_for_timeout(1500)
        fr = find_form_frame(page)
        filler = FILLERS[ats](page, fr, result["actions"])

        # 1) resume FIRST
        filler.upload_resume(resume)
        filler.wait_for_parse()

        # 2) then overwrite/fill everything else
        for f in todo:
            result["filled"].append(filler.fill_field(f))
        result["skipped"] = skipped

        # 3) pre-submit screenshot
        shots_dir.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        shot = shots_dir / f"row{role.get('row')}_{re.sub(r'[^A-Za-z0-9]+', '_', role.get('company') or '')}_{ats}_{'presubmit'}_{stamp}.png"
        page.screenshot(path=str(shot), full_page=True)
        result["screenshot"] = str(shot)

        # 4) submit only if the gate is open
        if may_submit:
            filler.submit_locator().click()
            page.wait_for_timeout(4000)
            result["result"] = "submitted"
            conf = shots_dir / shot.name.replace("presubmit", "confirmation")
            page.screenshot(path=str(conf), full_page=True)
            result["confirmation_screenshot"] = str(conf)
        else:
            result["result"] = "filled_paused_before_submit"
            # prove nothing was submitted: try nothing, just record guard state
        try:
            result["dom_submit_attempts_blocked"] = page.evaluate("() => window.__submitAttempts || 0")
        except Exception:
            pass
    except Exception as e:
        result["result"] = "error"
        result["errors"].append(f"{type(e).__name__}: {str(e)[:300]}")
    finally:
        result["blocked_requests"] = guard.blocked
        result["write_requests_allowed"] = guard.allowed_writes
        ctx.close()
    result["submit_post_blocked"] = [b for b in guard.blocked if b["method"] != "GET"]
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description="Pass 3: fill applications (default: fill-and-pause, never submits)")
    ap.add_argument("--queue", default=str(DATA / "draft_queue.json"))
    ap.add_argument("--mode", choices=["fill-and-pause", "batch-approve-submit"], default="fill-and-pause")
    ap.add_argument("--allow-submit", action="store_true", help="one of three conditions required to submit")
    ap.add_argument("--rows", default=None)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--url-override", default=None, help="use this URL instead (local mock testing)")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--log", default=str(sheet.SUBMISSION_LOG))
    a = ap.parse_args(argv)

    q = json.loads(Path(a.queue).read_text())
    roles = q["roles"]
    if a.rows:
        want = {int(x) for x in a.rows.split(",")}
        roles = [r for r in roles if r["row"] in want]
    if a.limit:
        roles = roles[: a.limit]

    from playwright.sync_api import sync_playwright
    results = []
    with sync_playwright() as p:
        b = p.chromium.launch(headless=not a.headed)
        for r in roles:
            res = process_role(b, r, a.mode, a.allow_submit, a.url_override, headless=not a.headed)
            results.append(res)
            entry = {**{k: res.get(k) for k in ("row", "company", "title", "ats", "mode", "result", "screenshot", "url")}}
            if res.get("result") == "submitted":
                entry.update({"new_status": "Applied", "date_applied": dt.date.today().isoformat()})
            else:
                entry.update({"log_note": f"dry-run: {res.get('result')}"})
            sheet.append_submission_log(entry, Path(a.log))
            print(f"row {res['row']} {res['company']} [{res['ats']}] -> {res['result']} "
                  f"filled={sum(1 for f in res['filled'] if f.get('ok'))}/{len(res['filled'])} "
                  f"blocked_writes={len(res.get('submit_post_blocked', []))} shot={res.get('screenshot')}")
        b.close()
    out = DATA / "fill_results.json"
    out.write_text(json.dumps(results, indent=2))
    updates = sheet.prepare_sheet_updates(sheet.load_submission_log(Path(a.log)))
    (DATA / "sheet_updates_prepared.json").write_text(json.dumps(updates, indent=2))
    sheet.export_log_csv(Path(a.log))
    print(f"wrote {out}; prepared (not applied) sheet updates: {len(updates)}")


if __name__ == "__main__":
    main()

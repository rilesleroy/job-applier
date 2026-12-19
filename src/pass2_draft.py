"""Pass 2: draft and field mapping.

For each scouted role:
  * match the tailored resume PDF,
  * map each form field label to a profile key (or EEO / custom question),
  * flag hidden dealbreakers,
  * draft answers to custom questions (answer bank first; optional LLM if a key is
    configured; otherwise a scaffold marked NEEDS_DRAFT),
  * validate every drafted answer for banned terms.

Outputs data/draft_queue.json and data/review_summary.md. Nothing is submitted and
the live sheet is not touched. Every role is written with approved_for_submit=false.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import resume_match  # noqa: E402
import sheet_source as sheet  # noqa: E402
from validators import check_banned, find_dealbreakers, load_dealbreakers  # noqa: E402

ROOT = sheet.ROOT
DATA = sheet.DATA_DIR
CONFIG = ROOT / "config"

# (regex on label, profile key). Order matters: first match wins.
FIELD_MAP: list[tuple[str, str]] = [
    (r"^(first|legal first) name", "contact.first_name"),
    (r"^(last|legal last) name|surname|family name", "contact.last_name"),
    (r"^(full |legal )?name$", "contact.full_name"),
    (r"preferred (first )?name|name you.d prefer|preferred first and last", "contact.preferred_name"),
    (r"e-?mail", "contact.email"),
    (r"phone|mobile", "contact.phone"),
    (r"linkedin", "links.linkedin"),
    (r"github", "links.github"),
    (r"website|portfolio|personal site|other website", "links.website"),
    (r"resume|\bcv\b", "resume_file"),
    (r"cover letter", "cover_letter"),
    (r"sponsorship|require.*visa|visa.*require", "work_authorization.requires_sponsorship_now_or_future"),
    (r"authori[sz]ed to work|legally authori|eligible to work|work authori[sz]ation|right to work", "work_authorization.authorized_to_work_us"),
    # citizenship-eligibility questions mention "clearance" too, so they must be checked first
    (r"citizenship|citizen", "work_authorization.citizenship_or_clearance_eligibility"),
    (r"clearance", "clearance"),
    (r"relocat", "location.willing_to_relocate"),
    (r"country", "location.country"),
    (r"located in the us or canada|located in the united states", "location.country"),
    (r"location|city|where are you (located|based)|address", "location.city_state"),
    (r"salary|compensation expectation|desired pay|expected pay", "compensation.salary_expectation"),
    (r"^(what is your )?current (company|employer)\??$", "experience.current_company"),
    (r"previously (worked|been employed)|worked (at|for) .* before|ever worked at|former employee", "employment_history_questions.previously_worked_at_company_default"),
    (r"employment agreements|non-?compete|post-employment restrictions|restrictive covenant", "employment_history_questions.subject_to_noncompete_or_restrictions"),
    (r"how did you (hear|learn)|referred by|referral source", "employment_history_questions.how_did_you_hear_default"),
    (r"start date|notice period|available to start", "start_date_or_notice"),
]
EEO_MAP = [
    (r"hispanic|latino", "eeo_self_id.hispanic_latino"),
    (r"gender", "eeo_self_id.gender"),
    (r"race|ethnic", "eeo_self_id.race_ethnicity"),
    (r"veteran", "eeo_self_id.veteran_status"),
    (r"disabilit", "eeo_self_id.disability_status"),
    (r"pronouns", "eeo_self_id.pronouns"),
]


def load_json(p: Path) -> dict:
    return json.loads(Path(p).read_text())


def get_path(d: dict, key: str):
    cur = d
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def is_placeholder(v) -> bool:
    return v is None or (isinstance(v, str) and (v.strip() == "" or v.strip().upper().startswith(("CONFIRM", "LEAVE_BLANK"))))


def map_field(f: dict) -> str | None:
    lab = (f.get("label") or "").lower().strip()
    # long free-text prompts are questions even if they mention GitHub/LinkedIn
    if f.get("kind") == "textarea" and len(lab) > 80 and f.get("category") != "eeo":
        return None
    if f.get("category") == "eeo":
        for pat, key in EEO_MAP:
            if re.search(pat, lab):
                return key
        return "eeo_self_id"
    for pat, key in FIELD_MAP:
        if re.search(pat, lab):
            return key
    return None


def profile_value(profile: dict, key: str):
    if key == "location.city_state":
        c, s = get_path(profile, "location.city"), get_path(profile, "location.state")
        return f"{c}, {s}" if c and s else None
    if key == "clearance":
        lvl, st = get_path(profile, "clearance.level"), get_path(profile, "clearance.status")
        return f"{st} {lvl}" if lvl else None
    return get_path(profile, key)


def choose_option(value: str, options: list[str]) -> str | None:
    """Pick the option that matches a yes/no/profile value, if options exist."""
    if not options:
        return value
    v = str(value).strip().lower()
    for o in options:
        if o.strip().lower() == v:
            return o
    if v in ("yes", "no"):
        yn = [o for o in options if o.strip().lower().startswith(v)]
        if v == "no":
            yn = [o for o in yn if o.strip().lower() == "no"] or yn
        if yn:
            return yn[0]
    if "united states" in v or v in ("us", "usa"):
        for o in options:
            if o.strip().lower() in ("united states", "united states of america", "usa", "us"):
                return o
    return None


def bank_lookup(bank: dict, label: str) -> dict | None:
    low = label.lower()
    for e in bank.get("entries", []):
        if any(m.lower() in low for m in e.get("match", [])):
            return e
    return None


# ------------------------------------------------------------------ LLM drafting

def llm_config() -> dict | None:
    if os.environ.get("OPENAI_API_KEY"):
        return {"provider": "openai", "key": os.environ["OPENAI_API_KEY"],
                "base": os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
                "model": os.environ.get("DRAFT_MODEL", "gpt-4o-mini")}
    if os.environ.get("XAI_API_KEY"):
        return {"provider": "xai", "key": os.environ["XAI_API_KEY"],
                "base": os.environ.get("XAI_BASE_URL", "https://api.x.ai/v1"),
                "model": os.environ.get("DRAFT_MODEL", "grok-4")}
    return None


SYSTEM_PROMPT = (
    "You draft job application answers for the candidate. Voice: direct, plain, no AI slop, no buzzword "
    "filler, do not just copy resume lines, explain second-order effects. Never invent facts; use only "
    "the facts given. Never mention Kubernetes, CUI, or UCSD. The candidate's title at G2 Software Systems is "
    "Senior Software Engineer. Keep answers under 180 words."
)


def llm_draft(cfg: dict, question: str, role: dict, facts: str) -> str | None:
    body = {
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Company: {role['company']}\nRole: {role['title']}\n"
                                        f"Posting excerpt:\n{(role.get('posting_text') or '')[:3000]}\n\n"
                                        f"Facts about the candidate:\n{facts}\n\nQuestion: {question}"},
        ],
        "temperature": 0.4,
    }
    req = urllib.request.Request(cfg["base"].rstrip("/") + "/chat/completions",
                                 data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {cfg['key']}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())["choices"][0]["message"]["content"].strip()
    except Exception:
        return None


def resume_facts(resume_path: str | None) -> str:
    if not resume_path:
        return ""
    md = Path(resume_path).with_suffix(".md")
    return md.read_text()[:6000] if md.exists() else ""


LINK_ONLY_PROMPT = re.compile(r"^\s*(please\s+)?(share|provide|paste|include|add|list)?\s*(us\s+)?(links?|urls?)\b", re.I)
NARRATIVE_ASK = re.compile(
    r"\b(note|describe|explain|tell us|walk us|your role|involved|what each|how you|why|moment|story|context)\b", re.I)


def is_open_ended(question: str, kind: str | None = None) -> bool:
    """True for multi-part / open-ended prompts that need a written answer, not a bare profile link.

    A plain "share links of your open source projects" request is NOT open-ended.
    """
    q = (question or "").strip()
    if LINK_ONLY_PROMPT.search(q) and not NARRATIVE_ASK.search(q):
        return False
    asks_for_several = re.search(r"\bshare\s+(\d|\d\s*[-\u2013]\s*\d)|\b\d\s*[-\u2013]\s*\d\b", q, re.I)
    if asks_for_several and (NARRATIVE_ASK.search(q) or len(q) > 100):
        return True
    sentences = [x for x in re.split(r"[.?!]\s+", q) if x.strip()]
    if len(q) > 120 and len(sentences) >= 2 and NARRATIVE_ASK.search(q):
        return True
    return False


def draft_custom(question: str, role: dict, bank: dict, facts: str, llm: dict | None) -> dict:
    e = bank_lookup(bank, question)
    if e and e.get("answer") and is_open_ended(question):
        # a bare bank value (e.g. a GitHub URL) does not answer an open-ended prompt
        e = {**e, "answer": None}
    if e and e.get("answer"):
        return {"answer": e["answer"], "source": f"answer_bank:{e['id']}",
                "status": "approved" if e.get("approved") else "needs_review"}
    if llm:
        text = llm_draft(llm, question, role, facts)
        if text:
            if check_banned(text):
                return {"answer": None, "source": f"llm:{llm['provider']}", "status": "rejected_banned_term",
                        "violations": check_banned(text), "rejected_text": text}
            return {"answer": text, "source": f"llm:{llm['provider']}", "status": "needs_review"}
    scaffold = e.get("scaffold") if e else None
    return {"answer": None, "source": "scaffold" if scaffold else "none",
            "scaffold": scaffold.replace("{company}", role["company"]) if scaffold else None,
            "status": "NEEDS_DRAFT"}


# ------------------------------------------------------------------ main

def process_role(role: dict, profile: dict, bank: dict, dcfg: dict, llm: dict | None) -> dict:
    rm = resume_match.match_resume(role["company"], role["title"], role.get("url", ""), role.get("posting_text", ""))
    facts = resume_facts(rm.get("path"))
    mapped, custom, needs_confirm, eeo = [], [], [], []
    fields = role.get("fields", []) if role.get("status_live") == "live" else []
    for f in fields:
        key = map_field(f)
        item = {"label": f.get("label"), "kind": f.get("kind"), "id": f.get("id"), "name": f.get("name"),
                "required": f.get("required"), "options": f.get("options", []), "profile_key": key}
        if f.get("kind") == "file" and key == "cover_letter":
            item.update({"value": None, "status": "skip_optional"})
            mapped.append(item); continue
        if key == "cover_letter" and f.get("kind") != "file":
            item.update({"value": None, "status": "skip_optional" if not f.get("required") else "NEEDS_DRAFT"})
            mapped.append(item); continue
        if key == "resume_file":
            item.update({"value": rm.get("path"), "status": "ok" if rm["status"] == "matched" else rm["status"]})
            mapped.append(item); continue
        if key and key.startswith("eeo_self_id"):
            v = profile_value(profile, key) if key != "eeo_self_id" else None
            if is_placeholder(v):
                item.update({"value": None, "status": "leave_blank_until_user_decides"})
            else:
                item.update({"value": choose_option(v, f.get("options", [])), "status": "ok"})
            eeo.append(item); continue
        if key:
            v = profile_value(profile, key)
            if key == "links.website" and is_placeholder(v):
                item.update({"value": None, "status": "skip_optional" if not f.get("required") else "NEEDS_CONFIRM"})
            elif is_placeholder(v):
                item.update({"value": None, "status": "NEEDS_CONFIRM"})
                needs_confirm.append({"label": f.get("label"), "profile_key": key, "required": f.get("required")})
            else:
                if key == "location.country" and re.search(r"located in the us|located in the united states", (f.get("label") or "").lower()):
                    v = "Yes" if str(v).lower() in ("united states", "usa", "us") else v
                chosen = choose_option(str(v), f.get("options", [])) if f.get("kind") in ("combobox", "select", "radio", "yesno", "checkbox_group") else v
                if chosen is None:
                    item.update({"value": None, "status": "OPTION_NOT_MATCHED", "profile_value": v})
                else:
                    item.update({"value": chosen, "status": "ok"})
            mapped.append(item); continue
        # unmapped: treat as a question
        if f.get("kind") in ("textarea",) or f.get("category") == "custom_question" or (
                f.get("kind") in ("text",) and len(f.get("label") or "") > 50):
            d = draft_custom(f.get("label") or "", role, bank, facts, llm)
            item.update(d)
            custom.append(item)
        else:
            be = bank_lookup(bank, f.get("label") or "")
            if be and be.get("answer"):
                item.update({"value": choose_option(be["answer"], f.get("options", [])) or be["answer"],
                             "status": "approved" if be.get("approved") else "needs_review",
                             "source": f"answer_bank:{be['id']}"})
            else:
                item.update({"value": None, "status": "NEEDS_ANSWER" if f.get("required") else "optional_unanswered"})
            custom.append(item)

    form_texts = []
    for f in fields:
        form_texts.append(f.get("label") or "")
        form_texts.append(f.get("description") or "")
        form_texts.extend(f.get("options") or [])
    flags = find_dealbreakers(form_texts, role.get("posting_text", ""), role.get("pay", ""),
                              role.get("location", ""), dcfg)

    violations = []
    for c in custom:
        for k in ("answer", "value"):
            hits = check_banned(c.get(k))
            if hits:
                violations.append({"label": c["label"], "terms": hits})
                c["status"] = "rejected_banned_term"
                c[k] = None
    for m in mapped:
        hits = check_banned(str(m.get("value") or ""))
        if hits and m.get("profile_key") != "resume_file":
            violations.append({"label": m["label"], "terms": hits})

    blockers = []
    if role.get("status_live") != "live":
        blockers.append(f"posting {role.get('status_live')}")
    if rm["status"] != "matched":
        blockers.append(f"resume {rm['status']}")
    if any(x["required"] for x in needs_confirm):
        blockers.append("required profile answers unconfirmed")
    if any(c.get("status") in ("NEEDS_DRAFT", "NEEDS_ANSWER") and c.get("required") for c in custom):
        blockers.append("required questions unanswered")
    if any(fl["severity"] == "block" for fl in flags):
        blockers.append("dealbreaker flagged")
    if violations:
        blockers.append("banned term")

    return {
        "row": role["row"], "company": role["company"], "title": role["title"], "url": role.get("url"),
        "application_url": role.get("application_url"), "ats": role.get("ats"),
        "automation": role.get("automation"), "status_live": role.get("status_live"),
        "live_reason": role.get("live_reason"),
        "resume": rm, "mapped_fields": mapped, "eeo_fields": eeo, "questions": custom,
        "needs_confirm": needs_confirm, "dealbreakers": flags, "banned_term_violations": violations,
        "blockers": blockers, "ready_for_fill": not blockers,
        "approved_for_submit": False,
    }


def write_review(drafts: list[dict], path: Path, profile_path: str, llm_used: str) -> None:
    L = ["# Application review summary", "",
         f"Generated {dt.datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')} · profile: `{profile_path}` · drafting: {llm_used}", "",
         "Nothing has been submitted. Every role has `approved_for_submit: false`.", "",
         "| Row | Company | Role | ATS | Live | Resume | Dealbreakers | Blockers |", "|---|---|---|---|---|---|---|---|"]
    for d in drafts:
        res = Path(d["resume"]["path"]).name if d["resume"].get("path") else d["resume"]["status"]
        L.append(f"| {d['row']} | {d['company']} | {d['title']} | {d['ats']} | {d['status_live']} | {res} | "
                 f"{len(d['dealbreakers'])} | {', '.join(d['blockers']) or '-'} |")
    for d in drafts:
        L += ["", f"## Row {d['row']}: {d['company']} - {d['title']}", "",
              f"- URL: {d['url']}", f"- ATS: {d['ats']} ({d['automation']}); posting: {d['status_live']} ({d['live_reason']})",
              f"- Resume: {d['resume'].get('path') or d['resume']['status']} ({d['resume']['method']})"]
        if d["resume"]["status"] != "matched":
            L.append(f"  - candidates: {d['resume'].get('candidates')}")
        if d["dealbreakers"]:
            L.append("- Dealbreakers:")
            for fl in d["dealbreakers"]:
                L.append(f"  - **{fl['severity']}** {fl['message']} [{fl['scope']}]: {fl['evidence']}")
        L.append("- Mapped fields:")
        for m in d["mapped_fields"]:
            val = m.get("value")
            if m.get("profile_key") == "resume_file" and val:
                val = Path(val).name
            L.append(f"  - {m['label']} -> {m['profile_key']}: {val if val is not None else '-'} [{m['status']}]")
        if d["questions"]:
            L.append("- Questions:")
            for q in d["questions"]:
                ans = q.get("answer") if q.get("answer") is not None else q.get("value")
                req = "required" if q.get("required") else "optional"
                L.append(f"  - ({req}) {q['label']}")
                if q.get("options"):
                    L.append(f"    - options: {', '.join(q['options'][:12])}")
                L.append(f"    - answer: {ans if ans is not None else '-'} [{q.get('status')}]"
                         + (f" (source {q['source']})" if q.get("source") else ""))
                if q.get("scaffold"):
                    L.append(f"    - scaffold: {q['scaffold']}")
        if d["eeo_fields"]:
            L.append("- EEO / self-ID (left blank unless the user sets an answer):")
            for e in d["eeo_fields"]:
                L.append(f"  - {e['label']}: {e.get('value') or '-'} [{e['status']}]")
        L.append(f"- Banned-term check: {'FAIL ' + json.dumps(d['banned_term_violations']) if d['banned_term_violations'] else 'pass'}")
    path.write_text("\n".join(L) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Pass 2: draft and field mapping")
    ap.add_argument("--scout", default=str(DATA / "scout_queue.json"))
    ap.add_argument("--profile", default=None, help="defaults to config/profile.json if present, else profile.template.json")
    ap.add_argument("--bank", default=str(CONFIG / "answer_bank.json"))
    ap.add_argument("--dealbreakers", default=str(CONFIG / "dealbreakers.json"))
    ap.add_argument("--out", default=str(DATA / "draft_queue.json"))
    ap.add_argument("--review", default=str(DATA / "review_summary.md"))
    ap.add_argument("--no-llm", action="store_true")
    a = ap.parse_args(argv)

    prof_path = Path(a.profile) if a.profile else (CONFIG / "profile.json" if (CONFIG / "profile.json").exists() else CONFIG / "profile.template.json")
    profile = load_json(prof_path)
    bank = load_json(Path(a.bank))
    dcfg = load_dealbreakers(Path(a.dealbreakers))
    llm = None if a.no_llm else llm_config()
    scout = load_json(Path(a.scout))
    drafts = [process_role(r, profile, bank, dcfg, llm) for r in scout["roles"]]

    # config files themselves must not contain banned terms in answer text
    cfg_hits = []
    for e in bank.get("entries", []):
        for k in ("answer", "scaffold"):
            h = check_banned(e.get(k))
            if h:
                cfg_hits.append({"entry": e["id"], "field": k, "terms": h})

    out = Path(a.out)
    out.write_text(json.dumps({
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "profile": str(prof_path), "drafting": f"llm:{llm['provider']}" if llm else "offline (answer bank + scaffolds)",
        "config_banned_term_hits": cfg_hits, "roles": drafts}, indent=2))
    write_review(drafts, Path(a.review), str(prof_path), f"llm:{llm['provider']}" if llm else "offline (answer bank + scaffolds)")
    for d in drafts:
        res = Path(d["resume"]["path"]).name if d["resume"].get("path") else d["resume"]["status"]
        print(f"row {d['row']:>3} {d['company']:<18} resume={res} dealbreakers={len(d['dealbreakers'])} "
              f"questions={len(d['questions'])} banned={len(d['banned_term_violations'])} blockers={d['blockers']}")
    print(f"wrote {out} and {a.review}; config banned-term hits: {len(cfg_hits)}")


if __name__ == "__main__":
    main()

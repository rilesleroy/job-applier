"""Pipeline tests. All browser tests run against local mock HTML served on localhost;
no real application is ever opened or submitted."""
from __future__ import annotations

import json
import os
import sys
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import resume_match  # noqa: E402
import sheet_source as sheet  # noqa: E402
from safety import submit_gate  # noqa: E402
from validators import check_banned, find_dealbreakers  # noqa: E402
import pass2_draft  # noqa: E402
import pass3_filler  # noqa: E402
import gmail_codes  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures"
SAMPLE_CSV = FIX / "tracker_sample.csv"
SAMPLE_RESUMES = FIX / "resumes"
TMP = ROOT / "data" / "test_runs"
POSTS: list[dict] = []


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(FIX), **k)

    def do_POST(self):  # records any POST that reaches the server
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        POSTS.append({"path": self.path})
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


def setUpModule():
    global SERVER
    SERVER = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()
    TMP.mkdir(parents=True, exist_ok=True)


def tearDownModule():
    SERVER.shutdown()


def base_url():
    return f"http://127.0.0.1:{SERVER.server_address[1]}"


class TestSheet(unittest.TestCase):
    def test_csv_header_lookup_and_order(self):
        rows = sheet.load_csv(SAMPLE_CSV)
        self.assertEqual(rows[0].row, 2)
        self.assertEqual([r.row for r in rows], sorted(r.row for r in rows))
        na = sheet.not_applied(rows)
        self.assertGreater(len(na), 0)
        self.assertEqual([r.row for r in na], sorted(r.row for r in na))
        # header order must not matter
        vals = [["Listing URL", "Status", "Company", "Job Title"],
                ["u3", "Not applied", "C3", "T3"],
                ["u4", "Applied", "C4", "T4"],
                ["u5", "Not applied", "C5", "T5"]]
        got = sheet.not_applied(sheet.rows_from_values(vals))
        self.assertEqual([(r.row, r.company, r.url) for r in got], [(2, "C3", "u3"), (4, "C5", "u5")])

    def test_google_sheet_reader_interface_readonly(self):
        calls = []

        def reader(sid, rng):
            calls.append((sid, rng))
            return [["Company", "Job Title", "Status", "Listing URL"], ["A", "T", "Not applied", "u"]]

        rows = sheet.load_google_sheet(reader=reader)
        self.assertEqual(calls[0][0], sheet.SHEET_ID)
        self.assertTrue(calls[0][1].startswith("Applications!"))
        self.assertEqual(rows[0].company, "A")
        with self.assertRaises(RuntimeError):
            sheet.load_google_sheet()


class TestResumeMatch(unittest.TestCase):
    def test_all_not_applied_match(self):
        missing = []
        for r in sheet.not_applied(sheet.load_csv(SAMPLE_CSV)):
            m = resume_match.match_resume(r.company, r.title, r.url, directory=SAMPLE_RESUMES)
            if m["status"] != "matched" or not Path(m["path"]).exists():
                missing.append((r.row, r.company, m["status"]))
        self.assertEqual(missing, [])

    def test_vannevar_disambiguation(self):
        rows = {r.row: r for r in sheet.load_csv(SAMPLE_CSV)}
        a = resume_match.match_resume(rows[33].company, rows[33].title, rows[33].url, directory=SAMPLE_RESUMES)
        b = resume_match.match_resume(rows[38].company, rows[38].title, rows[38].url, directory=SAMPLE_RESUMES)
        self.assertIn("Geospatial", a["path"])
        self.assertIn("Mission_Apps", b["path"])

    def test_missing(self):
        m = resume_match.match_resume("NoSuchCompany", "Nope Engineer", "", directory=SAMPLE_RESUMES)
        self.assertEqual(m["status"], "MISSING")
        self.assertIsNone(m["path"])


class TestValidators(unittest.TestCase):
    def test_banned_terms(self):
        for t in ["I ran Kubernetes clusters", "worked with k8s", "handled CUI data", "Studied at UCSD", "ucsd grad"]:
            self.assertTrue(check_banned(t), t)
        self.assertEqual(check_banned("Senior Software Engineer at G2 Software Systems, Python and Docker"), [])
        self.assertTrue(check_banned("I was Lead Engineer at G2 Software Systems"))
        # substrings should not trigger
        self.assertEqual(check_banned("circuit cuisine"), [])

    def test_config_files_clean(self):
        bank = json.loads((ROOT / "config" / "answer_bank.json").read_text())
        for e in bank["entries"]:
            self.assertEqual(check_banned(e.get("answer")), [], e["id"])
            self.assertEqual(check_banned(e.get("scaffold")), [], e["id"])

    def test_dealbreakers(self):
        f = find_dealbreakers(["Do you have 3+ years of Kubernetes experience?*"], "", "")
        self.assertIn("kubernetes_required", [x["rule"] for x in f])
        f = find_dealbreakers([], "This role is onsite 5 days a week in Austin, TX.", "")
        self.assertIn("onsite_outside_san_diego", [x["rule"] for x in f])
        f = find_dealbreakers([], "Hybrid, San Diego (in office Mon/Wed/Thu)", "")
        self.assertNotIn("onsite_outside_san_diego", [x["rule"] for x in f])
        f = find_dealbreakers([], "PhD in Computer Science required.", "")
        self.assertIn("advanced_degree_required", [x["rule"] for x in f])
        f = find_dealbreakers(["Are you willing to relocate?"], "", "")
        self.assertIn("relocation_required", [x["rule"] for x in f])
        f = find_dealbreakers([], "", "$120K-$140K")
        self.assertIn("salary_below_floor", [x["rule"] for x in f])
        f = find_dealbreakers([], "", "$139.2K-$235.2K")
        self.assertNotIn("salary_below_floor", [x["rule"] for x in f])


class TestSafetyGate(unittest.TestCase):
    def test_three_conditions(self):
        ok = {"approved_for_submit": True}
        self.assertFalse(submit_gate(False, ok, {"ALLOW_REAL_SUBMIT": "1"})[0])
        self.assertFalse(submit_gate(True, ok, {})[0])
        self.assertFalse(submit_gate(True, {"approved_for_submit": False}, {"ALLOW_REAL_SUBMIT": "1"})[0])
        self.assertFalse(submit_gate(True, {"approved_for_submit": "true"}, {"ALLOW_REAL_SUBMIT": "1"})[0])
        self.assertTrue(submit_gate(True, ok, {"ALLOW_REAL_SUBMIT": "1"})[0])


class TestGmailCodes(unittest.TestCase):
    def test_extract(self):
        self.assertEqual(gmail_codes.extract_code("Your security code is: 8fK2pQ1z"), "8fK2pQ1z")
        self.assertEqual(gmail_codes.extract_code("Enter this verification code: 482913"), "482913")

    def test_no_write_functions(self):
        names = [n for n in dir(gmail_codes) if not n.startswith("_")]
        for bad in ("send", "draft", "delete", "modify", "trash", "label"):
            self.assertFalse(any(n.lower().startswith(bad) for n in names), bad)


def mock_role(ats: str, approved: bool = False) -> dict:
    resume = str(FIX / "resumes" / "Jane_Doe_Resume_GitLab_Senior_Backend_Engineer.pdf")
    common_q = []
    if ats == "greenhouse":
        mapped = [
            {"label": "First Name", "kind": "text", "id": "first_name", "profile_key": "contact.first_name", "value": "Jane", "status": "ok"},
            {"label": "Last Name", "kind": "text", "id": "last_name", "profile_key": "contact.last_name", "value": "Doe", "status": "ok"},
            {"label": "Email", "kind": "text", "id": "email", "profile_key": "contact.email", "value": "jane@example.com", "status": "ok"},
            {"label": "Phone", "kind": "tel", "id": "phone", "profile_key": "contact.phone", "value": "(555) 555-0100", "status": "ok"},
            {"label": "LinkedIn Profile", "kind": "text", "id": "question_1", "profile_key": "links.linkedin", "value": "https://linkedin.com/in/example", "status": "ok"},
            {"label": "Will you now or in the future require sponsorship for a visa?", "kind": "combobox", "id": "question_2", "profile_key": "x", "value": "No", "status": "ok", "options": ["No", "Yes"]},
            {"label": "Have you previously worked at MockCo?", "kind": "combobox", "id": "question_3", "profile_key": "x", "value": "No", "status": "ok", "options": ["Yes", "No"]},
        ]
        common_q = [{"label": "Why do you want to work at MockCo?", "kind": "textarea", "id": "question_4",
                     "answer": "MockCo builds developer tools, and my backend work maps to that.", "status": "approved"}]
    elif ats == "ashby":
        mapped = [
            {"label": "Name", "kind": "text", "id": "_systemfield_name", "profile_key": "contact.full_name", "value": "Jane Doe", "status": "ok"},
            {"label": "Email", "kind": "email", "id": "_systemfield_email", "profile_key": "contact.email", "value": "jane@example.com", "status": "ok"},
            {"label": "Phone", "kind": "tel", "id": "phone1", "profile_key": "contact.phone", "value": "(555) 555-0100", "status": "ok"},
            {"label": "Linkedin URL", "kind": "text", "id": "li1", "profile_key": "links.linkedin", "value": "https://linkedin.com/in/example", "status": "ok"},
            {"label": "Are you legally authorized to work in the United States?", "kind": "yesno", "name": "auth1", "profile_key": "x", "value": "Yes", "status": "ok", "options": ["Yes", "No"]},
        ]
        common_q = [{"label": "Pick one project you built end to end. What happened next?", "kind": "textarea", "id": "q1",
                     "answer": "On the marine robotics team we cleaned comms noise out of sensor data, and model accuracy improved more than from model changes.", "status": "approved"}]
    else:
        mapped = [
            {"label": "Full name", "kind": "text", "name": "name", "profile_key": "contact.full_name", "value": "Jane Doe", "status": "ok"},
            {"label": "Email", "kind": "email", "name": "email", "profile_key": "contact.email", "value": "jane@example.com", "status": "ok"},
            {"label": "Phone", "kind": "text", "name": "phone", "profile_key": "contact.phone", "value": "(555) 555-0100", "status": "ok"},
            {"label": "Current location", "kind": "text", "name": "location", "profile_key": "location.city_state", "value": "San Diego, CA", "status": "ok"},
            {"label": "LinkedIn URL", "kind": "text", "name": "urls[LinkedIn]", "profile_key": "links.linkedin", "value": "https://linkedin.com/in/example", "status": "ok"},
            {"label": "GitHub URL", "kind": "text", "name": "urls[GitHub]", "profile_key": "links.github", "value": "https://github.com/janedoe", "status": "ok"},
            {"label": "Are you legally authorized to work in the United States?", "kind": "select", "name": "cards[abc][field0]", "profile_key": "x", "value": "Yes", "status": "ok", "options": ["Yes", "No"]},
        ]
        common_q = [{"label": "Why are you interested in this role?", "kind": "textarea", "name": "cards[abc][field1]",
                     "answer": "Autonomy software that runs on the vehicle is where my robotics data work fits.", "status": "approved"}]
    return {"row": 999, "company": f"Mock{ats.title()}", "title": "Mock Role", "ats": ats,
            "application_url": f"{base_url()}/{ats}_mock.html", "resume": {"path": resume, "status": "matched"},
            "mapped_fields": mapped, "questions": common_q,
            "eeo_fields": [{"label": "Gender", "kind": "combobox", "value": None, "status": "leave_blank_until_user_decides"}],
            "approved_for_submit": approved}


READ_VALUES_JS = {
    "greenhouse": """() => ({first: first_name.value, last: last_name.value, email: email.value, phone: phone.value,
        li: question_1.value, sponsor: document.querySelector('#question_2').dataset.value || '',
        prev: document.querySelector('#question_3').dataset.value || '', why: question_4.value,
        gender: document.querySelector('#gender').dataset.value || '', resume: resume.files.length ? resume.files[0].name : '',
        events: window.__events})""",
    "ashby": """() => ({name: _systemfield_name.value, email: _systemfield_email.value, phone: phone1.value,
        li: li1.value, auth: window.__auth, why: q1.value, resume: _systemfield_resume.files.length ? _systemfield_resume.files[0].name : '',
        gender: [...document.querySelectorAll('input[name=eeoc_gender]')].some(i => i.checked), events: window.__events})""",
    "lever": """() => ({name: document.querySelector('input[name=name]').value, email: document.querySelector('input[name=email]').value,
        phone: document.querySelector('input[name=phone]').value, loc: document.querySelector('input[name=location]').value,
        li: document.querySelector('input[name="urls[LinkedIn]"]').value, gh: document.querySelector('input[name="urls[GitHub]"]').value,
        auth: document.querySelector('select[name="cards[abc][field0]"]').value, why: document.querySelector('textarea').value,
        gender: document.querySelector('select[name="eeo[gender]"]').value,
        resume: document.querySelector('#resume-upload-input').files.length ? document.querySelector('#resume-upload-input').files[0].name : '',
        events: window.__events})""",
}


class TestPass3Mocks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def _inspect(self, ats, url, click_submit=False):
        """Open the mock page in a fresh guarded context? No: re-read state is lost after close.
        Instead we inspect via events recorded by the filler result and by re-running with a hook."""

    def run_and_capture(self, ats, role, mode, allow_submit, try_submit_click=False):
        """Run process_role but keep the page open long enough to read DOM state.
        We monkeypatch context.close to snapshot values first."""
        captured = {}
        orig = pass3_filler.find_form_frame

        pages = []
        orig_process = pass3_filler.NetworkGuard.install

        def install(self, context):
            orig_process(self, context)
            context.on("page", lambda p: pages.append(p))

        pass3_filler.NetworkGuard.install = install
        orig_close_marker = {}
        try:
            # wrap BrowserContext.close via patching on the class at runtime
            from playwright.sync_api import BrowserContext
            real_close = BrowserContext.close

            def close(ctx, *a, **k):
                for p in ctx.pages:
                    try:
                        captured.update(p.evaluate(READ_VALUES_JS[ats]))
                        if try_submit_click:
                            sel = {"greenhouse": "#submit_app", "ashby": ".ashby-application-form-submit-button",
                                   "lever": "#btn-submit"}[ats]
                            p.click(sel, timeout=3000)
                            p.wait_for_timeout(800)
                            captured["events_after_click"] = p.evaluate("() => window.__events")
                            try:
                                p.evaluate("() => { const f = document.querySelector('form'); if (f) f.requestSubmit(); }")
                                p.wait_for_timeout(500)
                            except Exception as e:
                                captured["request_submit_err"] = str(e)[:100]
                            p.wait_for_timeout(300)
                            captured["events_after_click"] = p.evaluate("() => window.__events")
                    except Exception as e:
                        captured["inspect_error"] = str(e)
                return real_close(ctx, *a, **k)

            BrowserContext.close = close
            try:
                res = pass3_filler.process_role(self.browser, role, mode, allow_submit,
                                                shots_dir=TMP / "screenshots")
            finally:
                BrowserContext.close = real_close
        finally:
            pass3_filler.NetworkGuard.install = orig_process
        return res, captured

    def check_common(self, ats, res, cap):
        self.assertEqual(res["result"], "filled_paused_before_submit", res)
        # (a) resume uploaded first, before any text input
        ev = cap["events"]
        self.assertTrue(any(e.startswith("resume_selected:") for e in ev), ev)
        i_resume = next(i for i, e in enumerate(ev) if e.startswith("resume_selected:"))
        inputs = [i for i, e in enumerate(ev) if e.startswith("input:")]
        self.assertTrue(inputs, ev)
        self.assertLess(i_resume, min(inputs), ev)
        self.assertIn("resume_parsed", ev)
        self.assertLess(ev.index("resume_parsed"), min(inputs), "fields must be filled after parse settles")
        self.assertTrue(cap["resume"].endswith(".pdf"))
        acts = [a["action"] for a in res["actions"]]
        self.assertEqual(acts[0], "upload_resume")
        # (b) all fields filled ok
        self.assertTrue(all(f["ok"] for f in res["filled"]), res["filled"])
        # (c) screenshot saved
        self.assertTrue(res.get("screenshot") and Path(res["screenshot"]).exists())
        self.assertGreater(Path(res["screenshot"]).stat().st_size, 5000)
        # (d) no submit
        self.assertNotIn("submit_event", ev)
        self.assertNotIn("submit_click", ev)

    def test_greenhouse_dry_run(self):
        POSTS.clear()
        res, cap = self.run_and_capture("greenhouse", mock_role("greenhouse"), "fill-and-pause", False, try_submit_click=True)
        self.check_common("greenhouse", res, cap)
        self.assertEqual(cap["first"], "Jane")  # overwrote ParsedFirst
        self.assertEqual(cap["last"], "Doe")
        self.assertEqual(cap["email"], "jane@example.com")
        self.assertEqual(cap["phone"], "(555) 555-0100")
        self.assertEqual(cap["sponsor"], "No")
        self.assertEqual(cap["prev"], "No")
        self.assertIn("developer tools", cap["why"])
        self.assertEqual(cap["gender"], "")  # EEO untouched
        self.assertEqual(POSTS, [], "a submit POST reached the server")
        self.assertNotIn("submit_event", cap["events_after_click"])

    def test_ashby_dry_run(self):
        POSTS.clear()
        res, cap = self.run_and_capture("ashby", mock_role("ashby"), "fill-and-pause", False, try_submit_click=True)
        self.check_common("ashby", res, cap)
        self.assertEqual(cap["name"], "Jane Doe")
        self.assertEqual(cap["email"], "jane@example.com")
        self.assertEqual((cap["auth"] or "").lower(), "yes")
        self.assertIn("marine robotics", cap["why"])
        self.assertFalse(cap["gender"])
        self.assertEqual(POSTS, [], "a POST (resume parse or submit) reached the server")
        self.assertTrue(any("parse-resume" in b["url"] for b in res["blocked_requests"]), res["blocked_requests"])

    def test_lever_dry_run(self):
        POSTS.clear()
        res, cap = self.run_and_capture("lever", mock_role("lever"), "fill-and-pause", False, try_submit_click=True)
        self.check_common("lever", res, cap)
        self.assertEqual(cap["name"], "Jane Doe")
        self.assertEqual(cap["loc"], "San Diego, CA")
        self.assertEqual((cap["auth"] or "").lower(), "yes")
        self.assertEqual(cap["gh"], "https://github.com/janedoe")
        self.assertIn("robotics", cap["why"])
        self.assertEqual(cap["gender"], "")
        self.assertEqual(POSTS, [])

    def test_batch_mode_without_all_conditions_never_submits(self):
        POSTS.clear()
        old = os.environ.pop("ALLOW_REAL_SUBMIT", None)
        try:
            for allow, approved, env in [(True, True, None), (False, True, "1"), (True, False, "1")]:
                if env:
                    os.environ["ALLOW_REAL_SUBMIT"] = env
                else:
                    os.environ.pop("ALLOW_REAL_SUBMIT", None)
                res, cap = self.run_and_capture("lever", mock_role("lever", approved), "batch-approve-submit", allow, try_submit_click=True)
                self.assertEqual(res["result"], "filled_paused_before_submit", (allow, approved, env))
                self.assertFalse(res["submit_gate"]["will_submit"])
            self.assertEqual(POSTS, [])
        finally:
            os.environ.pop("ALLOW_REAL_SUBMIT", None)
            if old:
                os.environ["ALLOW_REAL_SUBMIT"] = old

    def test_gate_opens_only_with_all_three_on_mock(self):
        """With all three conditions the filler may submit - verified ONLY against the local mock."""
        POSTS.clear()
        os.environ["ALLOW_REAL_SUBMIT"] = "1"
        try:
            res, cap = self.run_and_capture("greenhouse", mock_role("greenhouse", True), "batch-approve-submit", True)
        finally:
            os.environ.pop("ALLOW_REAL_SUBMIT", None)
        self.assertEqual(res["result"], "submitted", res)
        self.assertTrue(any(p["path"] == "/submit" for p in POSTS))

    def test_banned_answer_blocks_fill(self):
        role = mock_role("lever")
        role["questions"][0]["answer"] = "I have Kubernetes experience"
        res = pass3_filler.process_role(self.browser, role, "fill-and-pause", False, shots_dir=TMP / "screenshots")
        self.assertEqual(res["result"], "blocked_banned_term")

    def test_assisted_manual(self):
        role = mock_role("lever")
        role["ats"] = "workable"
        res = pass3_filler.process_role(self.browser, role, "fill-and-pause", False)
        self.assertEqual(res["result"], "assisted_manual")
        self.assertTrue(res["resume_path"])


class TestPass2(unittest.TestCase):
    def test_mapping_and_drafting_offline(self):
        profile = json.loads((ROOT / "config" / "profile.template.json").read_text())
        bank = json.loads((ROOT / "config" / "answer_bank.json").read_text())
        from validators import load_dealbreakers
        role = {"row": 2, "company": "GitLab", "title": "Senior Backend Engineer",
                "url": "https://job-boards.greenhouse.io/gitlab/jobs/8952874002", "ats": "greenhouse",
                "status_live": "live", "pay": "$139.2K-$235.2K", "location": "Remote",
                "fields": [
                    {"label": "First Name", "kind": "text", "required": True, "category": "standard"},
                    {"label": "LinkedIn Profile", "kind": "text", "required": False, "category": "standard"},
                    {"label": "Resume/CV", "kind": "file", "required": True, "category": "standard"},
                    {"label": "Will you now or in the future require sponsorship for a visa?", "kind": "combobox", "required": True, "options": ["No", "Yes"], "category": "screening_question"},
                    {"label": "Why do you want to work at GitLab?", "kind": "textarea", "required": True, "category": "custom_question"},
                    {"label": "Do you have Kubernetes experience?", "kind": "yesno", "required": True, "options": ["Yes", "No"], "category": "screening_question"},
                    {"label": "Gender", "kind": "combobox", "required": False, "category": "eeo"},
                ]}
        d = pass2_draft.process_role(role, profile, bank, load_dealbreakers(), None)
        self.assertIn("GitLab_Senior_Backend_Engineer", d["resume"]["path"])
        keys = {m["label"]: m["profile_key"] for m in d["mapped_fields"]}
        self.assertEqual(keys["First Name"], "contact.first_name")
        self.assertEqual(keys["LinkedIn Profile"], "links.linkedin")
        spons = [m for m in d["mapped_fields"] if "sponsorship" in m["label"]][0]
        self.assertEqual(spons["status"], "NEEDS_CONFIRM")
        self.assertIn("kubernetes_required", [f["rule"] for f in d["dealbreakers"]])
        why = [q for q in d["questions"] if q["label"].startswith("Why")][0]
        self.assertEqual(why["status"], "NEEDS_DRAFT")
        self.assertIn("GitLab", why["scaffold"])
        self.assertEqual(d["eeo_fields"][0]["status"], "leave_blank_until_user_decides")
        self.assertFalse(d["approved_for_submit"])


class TestRegressionFixes(unittest.TestCase):
    """Regressions for the three Pass 2 / dealbreaker fixes."""

    def _draft(self, fields, posting_text="", company="Swarm Aero", title="Software Engineer, Autonomy"):
        profile = json.loads((ROOT / "config" / "profile.template.json").read_text())
        bank = json.loads((ROOT / "config" / "answer_bank.json").read_text())
        from validators import load_dealbreakers
        role = {"row": 15, "company": company, "title": title, "url": "", "ats": "ashby",
                "status_live": "live", "pay": "", "location": "Remote", "posting_text": posting_text,
                "fields": fields}
        return pass2_draft.process_role(role, profile, bank, load_dealbreakers(), None)

    def test_citizenship_clearance_question_mapping(self):
        self.assertEqual(pass2_draft.map_field(
            {"label": "Do you meet the citizenship requirements to obtain a U.S. security clearance?", "kind": "yesno"}),
            "work_authorization.citizenship_or_clearance_eligibility")
        self.assertEqual(pass2_draft.map_field({"label": "Do you hold an active security clearance?", "kind": "yesno"}),
                         "clearance")
        d = self._draft([{"label": "Do you meet the citizenship requirements to obtain a U.S. security clearance?",
                          "kind": "yesno", "required": True, "options": ["Yes", "No"], "category": "screening_question"}])
        m = d["mapped_fields"][0]
        self.assertEqual(m["profile_key"], "work_authorization.citizenship_or_clearance_eligibility")
        self.assertEqual(m["status"], "NEEDS_CONFIRM")

    def test_open_ended_open_source_prompt_needs_draft(self):
        hf = ("Share 2–3 of your open-source contributions with links (GitHub PRs, issues, or projects you maintain), "
              "and a quick note on your role and what each one involved. This one really matters to us.")
        d = self._draft([{"label": hf, "kind": "textarea", "required": True, "category": "standard"}],
                        company="Hugging Face", title="Senior Open-Source Python Engineer, ML Developer Tools - US Remote")
        q = d["questions"][0]
        self.assertEqual(q["status"], "NEEDS_DRAFT")
        self.assertIsNone(q.get("answer"))
        # plain link request still uses the GitHub URL from the answer bank
        d2 = self._draft([{"label": "Please share links of any open source projects you own or have made contributions to",
                           "kind": "textarea", "required": True, "category": "custom_question"}])
        self.assertEqual(d2["questions"][0].get("answer"), "https://github.com/janedoe")

    def test_onsite_travel_events_not_dealbreaker(self):
        rules = lambda t: [f["rule"] for f in find_dealbreakers([], t, "")]
        self.assertNotIn("onsite_outside_san_diego",
                         rules("Travel up to 25% of the time for onsite test and integration events."))
        for t in ["This role is onsite in Austin, TX.",
                  "This position is onsite in Seattle, with occasional travel.",
                  "Hybrid role, 3 days a week in office; travel to customer events.",
                  "Must work onsite; travel up to 20% for customer events."]:
            self.assertIn("onsite_outside_san_diego", rules(t), t)
        d = self._draft([], posting_text="Travel up to 25% of the time for onsite test and integration events.")
        self.assertEqual(d["dealbreakers"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)

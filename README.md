# Job Applier

A three-pass pipeline that turns "Not applied" rows in a job tracker into filled-in application forms on **Greenhouse**, **Ashby**, and **Lever**, and then **stops before Submit**. The default is fill-and-pause: the pipeline fills the form, saves a pre-submit screenshot, and leaves the final click to you.

This repository is a sanitized export. Every personal detail has been replaced with placeholders (`Jane Doe`, `jane@example.com`, `(555) 555-0100`, `https://linkedin.com/in/example`), and the sample resumes and tracker are synthetic.

> Automating job applications may be restricted by some job sites' terms. Review each site's terms, and always review every filled form before submitting it.

## Screenshots

### Read-only dashboard: overview

Header, dry-run badge, summary cards, and the scouted-roles review table.

![Dashboard overview](docs/screenshots/dashboard-overview.png)

### Read-only dashboard: pre-submit gallery

The gallery of mock pre-submit screenshots. Click any role row to expand its mapped fields, confirmation items, and question drafts.

![Dashboard gallery](docs/screenshots/dashboard-gallery.png)

### Mock ATS forms, filled and paused before Submit

These come from local mock Greenhouse, Ashby, and Lever forms, filled in fill-and-pause mode with placeholder identity. Contact fields are redacted, and no form was submitted (0 POSTs recorded).

| Greenhouse | Ashby | Lever |
|---|---|---|
| ![Greenhouse mock pre-submit](docs/screenshots/greenhouse_presubmit_redacted.png) | ![Ashby mock pre-submit](docs/screenshots/ashby_presubmit_redacted.png) | ![Lever mock pre-submit](docs/screenshots/lever_presubmit_redacted.png) |

## Three-pass architecture

```
tracker CSV ──► Pass 1 Scout ──► data/scout_queue.json
                     │
                     ▼
                Pass 2 Draft ──► data/draft_queue.json + data/review_summary.md
                     │
                     ▼
                Pass 3 Fill  ──► filled form + pre-submit screenshot ──► STOP
```

### Pass 1: Scout (`src/pass1_scout.py`), read-only
- Picks rows whose `Status` is `Not applied`. Options: `--limit N`, `--ats greenhouse,ashby,lever`, `--rows 2,34`.
- Checks whether each posting is still live: HTTP status, closed-posting text, redirects, and the Greenhouse, Ashby, and Lever public board APIs.
- Detects the ATS (`greenhouse`, `ashby`, `lever`, `icims`, `workable`, `custom`) and scrapes every form field: label, kind, required flag, and options.
- Network guard: only GET/HEAD requests are allowed, plus Ashby's read-only `Api*` GraphQL queries. Nothing is typed, uploaded, or submitted.

### Pass 2: Draft and field mapping (`src/pass2_draft.py`)
- Matches a tailored resume PDF to each role by company and role in the filename (`src/resume_match.py`). If the match is ambiguous, the posting text decides. Otherwise the result is `AMBIGUOUS`, and `MISSING` means no resume was found.
- Maps each form label to a profile key. Profile values still marked `CONFIRM` become `NEEDS_CONFIRM`.
- EEO and self-ID fields stay blank unless you set an answer yourself.
- Custom questions use the answer bank first. If `OPENAI_API_KEY` or `XAI_API_KEY` is set, an LLM drafts the answer. Otherwise the question gets a scaffold and is marked `NEEDS_DRAFT`.
- Flags dealbreakers (`config/dealbreakers.json`): required Kubernetes, onsite/hybrid/relocation outside the home area, MS/PhD required, relocation, international travel, non-Pacific hours, contract roles, and pay below the salary floor.
- Runs the banned-term validator (see below).
- Writes `data/draft_queue.json`, where every role has `approved_for_submit: false`, and `data/review_summary.md`.

### Pass 3: Filler (`src/pass3_filler.py`)
- Has adapters for Greenhouse, Ashby, and Lever.
- Uploads the resume **first**, waits for the ATS auto-parse to settle, then fills or overwrites the fields: text inputs, comboboxes, selects, radio and checkbox groups, Ashby Yes/No buttons, and approved custom answers.
- Saves a full-page pre-submit screenshot to `data/screenshots/`.
- Roles on `icims`, `workable`, or `custom` sites are not filled automatically. They are listed as `assisted_manual`, with the matched resume and drafted answers, so you can fill them by hand.
- Writes `data/fill_results.json` and `data/submission_log.json`. Proposed tracker updates go to `data/sheet_updates_prepared.json` and are never applied automatically.

## Safety guardrails

### Three-part submit gate (`src/safety.py`)
Submit is clicked only when **all three** of these are true:

1. `--allow-submit` is passed on the command line,
2. `ALLOW_REAL_SUBMIT=1` is set in the environment,
3. the role has `"approved_for_submit": true` in the queue.

If any one is missing, the browser context is read-only. Every non-GET request is aborted (except Ashby's read-only queries), and form submit events are cancelled in the page.

### Default fill-and-pause
`--mode fill-and-pause` is the default. It fills the form, takes the screenshot, and stops before Submit so you can review it. `--mode batch-approve-submit` still needs all three gate conditions for each role.

### Banned-term validator (`src/validators.py`)
Drafts and answers are checked for banned terms (`Kubernetes`/`k8s`, `CUI`, `UCSD`, case-insensitive) and for an incorrect former-employer title. A fill is refused if any answer contains a banned term.

### Other guards
- The Google Sheet and tracker are only read, never written. Sheet updates are only prepared as a file.
- `src/gmail_codes.py` only reads. It builds search queries and extracts verification codes through a caller-supplied read-only reader. It has no send, draft, or modify functions.
- The dashboard accepts only GET and HEAD requests. Every other method gets `405`.

## Local usage

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium

# 1. Your data (kept out of git by .gitignore)
cp config/profile.template.json config/profile.json   # replace placeholders, resolve every CONFIRM
cp /path/to/tracker.csv data/job_application_tracker.csv
# put tailored resumes in resumes/tailored/ as Jane_Doe_Resume_<Company>_<Role>.pdf
# (or set JOB_APPLIER_RESUMES_DIR and JOB_APPLIER_RESUME_PREFIX)

# 2. Run the passes
.venv/bin/python src/pass1_scout.py --limit 5 --ats greenhouse,ashby,lever
.venv/bin/python src/pass2_draft.py --no-llm          # writes data/review_summary.md
# review data/review_summary.md and fill in config/profile.json
.venv/bin/python src/pass3_filler.py --rows 2          # fill-and-pause (default)

# 3. Tests (local mock forms only, never a real application)
.venv/bin/python -m pytest -q tests/test_pipeline.py
```

Environment overrides:

| Variable | Default | Purpose |
|---|---|---|
| `JOB_APPLIER_TRACKER_CSV` | `data/job_application_tracker.csv` | Tracker CSV mirror |
| `JOB_APPLIER_SHEET_ID` | empty | Your Google Sheet id, used only with a read-only reader you supply |
| `JOB_APPLIER_RESUMES_DIR` | `resumes/tailored` | Folder of tailored resume PDFs |
| `JOB_APPLIER_RESUME_PREFIX` | `Jane_Doe_Resume_` | Resume filename prefix |
| `ALLOW_REAL_SUBMIT` | unset | Second part of the submit gate |

Configuration files:
- `config/profile.template.json`: placeholder profile. Copy it to `config/profile.json` and fill it in.
- `config/answer_bank.json`: reusable answers and scaffolds. An answer is filled without review only after you set `"approved": true`.
- `config/dealbreakers.json`: dealbreaker rules and salary floor.

## Read-only dashboard (`dashboard/`)

`dashboard/` is a small standard-library Python web app. It shows a static, sanitized snapshot of one dry run: summary cards, the scouted-roles table with expandable details, and the gallery of mock pre-submit screenshots. It has no submit logic and no Gmail or Sheets access, and it only answers GET and HEAD.

Run it locally:

```bash
cd dashboard
PORT=8080 python3 app.py
# open http://127.0.0.1:8080/
```

Routes: `/` (dashboard), `/health`, `/queue.json` (the sanitized snapshot), and `/screenshots/<name>` (the three mock screenshots).

Run it with Docker:

```bash
cd dashboard
docker build -t job-applier-dashboard .
docker run --rm -p 8080:8080 job-applier-dashboard
```

`fly.toml` is included for deploying to Fly.io. Change the `app` name to your own before deploying.

## Repository layout

```
src/                 pipeline passes, ATS adapters, safety gate, validators, resume matching
config/              profile.template.json, answer_bank.json, dealbreakers.json
tests/               pytest suite + local mock ATS forms + synthetic tracker and resumes
resumes/tailored/    sample placeholder resume PDFs
dashboard/           read-only web dashboard (app.py, Dockerfile, fly.toml, static data)
docs/screenshots/    dashboard and mock-form screenshots used in this README
PLAN.md              design notes and known limits
```

## Known limits
- The Lever adapter has been verified only against the local mock form.
- Pass 3 has only been run against local mock forms.
- In dry-run mode, the network guard also blocks Ashby's and Lever's resume-parse uploads, so those sites may not auto-fill from the resume. The filler still writes every mapped field afterwards.

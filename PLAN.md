# Job application pipeline: plan and usage

Three passes turn "Not applied" rows in your tracker into filled application forms that stop before Submit. Nothing is submitted unless you explicitly open the three-part gate, and the live Google Sheet and Gmail are never modified.

## Inputs

- Tracker: `data/job_application_tracker.csv` (override with `JOB_APPLIER_TRACKER_CSV`), a local mirror of your Google Sheet (id from `JOB_APPLIER_SHEET_ID`), tab `Applications`. Columns are found by header name (`Company`, `Job Title`, `Status`, `Listing URL`, ...) and rows keep their sheet row numbers. Rows are never re-sorted.
- Tailored resumes: `resumes/tailored/Jane_Doe_Resume_<Company>_<Role>.pdf` (directory override `JOB_APPLIER_RESUMES_DIR`, filename prefix override `JOB_APPLIER_RESUME_PREFIX`). Matching uses normalized company + role from the filename, because the row numbers in `work/manifest.json` are stale. When one company/role has two resumes (the two Vannevar Labs Senior Software Engineer roles), the posting text decides; if it can't, the result is `AMBIGUOUS`. No match gives `MISSING`.
- Config: `config/profile.template.json` (or `config/profile.json` once you fill it in), `config/answer_bank.json`, `config/dealbreakers.json`.

## Pass 1: Scout (read-only), `src/pass1_scout.py`

- Selects `Status == "Not applied"`. Options: `--limit N`, `--ats greenhouse,ashby,lever`, `--rows 2,34`.
- Live check: HTTP status, closed-posting text, redirects that drop the job id, the Greenhouse boards API (404 means closed), the Ashby public job-board list, and the Lever postings API.
- ATS detection: `greenhouse`, `ashby`, `lever`, `icims`, `workable`, `custom`. Company career pages with `gh_jid=` count as Greenhouse and are opened through the Greenhouse embed form.
- Field scrape: label, kind (text, textarea, select, combobox, radio, checkbox, yes/no, file), required flag, and options. Each field is tagged standard, screening/custom question, or EEO.
- Output: `data/scout_queue.json`.
- Network guard: only GET/HEAD requests go through. The one exception is Ashby's read-only `Api*` GraphQL queries, because Ashby loads postings with POST queries. Nothing is typed, uploaded, or submitted.

## Pass 2: Draft and field mapping, `src/pass2_draft.py`

- Matches the tailored resume.
- Maps each label to a profile key (contact, links, location, work authorization, citizenship/clearance eligibility, clearance, compensation, employment-history questions). Unconfirmed profile values become `NEEDS_CONFIRM`.
- EEO/self-ID fields stay blank unless you set an answer.
- Custom questions: uses the answer bank first, then an LLM if `OPENAI_API_KEY` or `XAI_API_KEY` is set, otherwise a scaffold marked `NEEDS_DRAFT`. Open-ended prompts (for example "Share 2-3 contributions ... and a quick note on your role") always go to drafting, never to a bare link. Plain "share links" requests can still use the GitHub URL.
- Dealbreakers: required Kubernetes, onsite/hybrid/relocation outside San Diego, MS/PhD required, relocation, international travel, non-Pacific hours, contract roles, and listed pay topping out below $150K. "Onsite" that only refers to travel or events (for example "travel up to 25% for onsite test and integration events") is ignored.
- Validator: rejects any draft containing `Kubernetes`/`k8s`, `CUI`, or `UCSD` (case-insensitive), and any G2 title other than Senior Software Engineer.
- Output: `data/draft_queue.json` (every role has `approved_for_submit: false`) and `data/review_summary.md` for your review.

## Pass 3: Filler, `src/pass3_filler.py`

- Adapters for **Greenhouse**, **Ashby**, and **Lever**.
  - Resume upload comes FIRST. The filler then waits for the auto-parse to settle and overwrites the parsed values.
  - It fills text fields, Greenhouse/Ashby comboboxes, native selects, radio/checkbox groups, and Ashby Yes/No buttons, plus approved custom answers.
  - It saves a full-page pre-submit screenshot to `data/screenshots/`.
- **Assisted long tail** (`icims`, `workable`, `custom`): not filled automatically. These are listed as `assisted_manual` with the matched resume path and drafted answers, so you or an assistant can fill them by hand.
- Results go to `data/fill_results.json` and `data/submission_log.json` (+ CSV). Proposed Sheet updates by row and header are written to `data/sheet_updates_prepared.json` and are never applied automatically.

## Safety gate

Submit is clicked only when **all three** are true:

1. `--allow-submit` is passed on the command line,
2. `ALLOW_REAL_SUBMIT=1` is set in the environment,
3. the role has `"approved_for_submit": true` in the queue.

Otherwise the browser context is read-only. Non-GET requests are aborted (except Ashby's read-only queries), and form submit events are cancelled in the page. A fill is also refused if any answer contains a banned term.

**Side effect:** in dry-run mode the guard also blocks Ashby's and Lever's resume-parse upload requests, so those sites may not auto-fill from the resume. The filler still writes every mapped field afterwards.

**Gmail** (`src/gmail_codes.py`) is read-only. It builds search queries and extracts 6-8 character verification codes from Greenhouse/Ashby/Lever emails through a caller-supplied read-only reader. It has no send, draft, or modify functions.

## Review modes

- `fill-and-pause` (default): fills the form, takes the pre-submit screenshot, and stops before Submit. You review the screenshot and submit it yourself, or approve it.
- `batch-approve-submit`: attempts Submit only for roles that pass the three-part gate. It stays off unless you turn it on.

## Usage

```bash
cd job-applier
.venv/bin/python src/pass1_scout.py --limit 5 --ats greenhouse,ashby,lever
.venv/bin/python src/pass2_draft.py --no-llm          # writes data/review_summary.md
# review data/review_summary.md and fill config/profile.json
.venv/bin/python src/pass3_filler.py --rows 2          # fill-and-pause (default)
.venv/bin/python -m pytest -q tests/test_pipeline.py
```

## Known limits

- None of the current "Not applied" rows is on Lever. The Lever adapter is verified only on the local mock.
- The iCIMS pages returned HTTP 504 during scouting, so their live status is unknown.
- Pass 3 has only been run against local mock forms.

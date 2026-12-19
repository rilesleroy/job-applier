"""Read job rows from the local tracker CSV or the Google Sheet, and log statuses locally.

Rows are addressed by sheet row number (header is row 1, first data row is row 2) and
columns are looked up by header name. Nothing here ever re-sorts rows, and nothing in
this module writes to the live Google Sheet.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CSV = Path(os.environ.get("JOB_APPLIER_TRACKER_CSV", ROOT / "data" / "job_application_tracker.csv"))
SHEET_ID = os.environ.get("JOB_APPLIER_SHEET_ID", "")  # set to your own Google Sheet id
SHEET_TAB = "Applications"
DATA_DIR = ROOT / "data"
SUBMISSION_LOG = DATA_DIR / "submission_log.json"

REQUIRED_HEADERS = ["Company", "Job Title", "Status", "Listing URL"]


@dataclass
class JobRow:
    row: int  # sheet row number, preserved from the source order
    company: str
    title: str
    status: str
    url: str
    pay: str = ""
    location: str = ""
    notes: str = ""
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("raw", None)
        return d


def _header_index(headers: list[str]) -> dict[str, int]:
    return {h.strip().lower(): i for i, h in enumerate(headers)}


def rows_from_values(values: list[list[str]]) -> list[JobRow]:
    """Turn a 2D values array (first row = headers) into JobRows in source order."""
    if not values:
        return []
    headers = [str(h) for h in values[0]]
    idx = _header_index(headers)
    missing = [h for h in REQUIRED_HEADERS if h.lower() not in idx]
    if missing:
        raise ValueError(f"Tracker is missing headers: {missing}; found {headers}")

    def get(r: list[str], name: str) -> str:
        i = idx.get(name.lower())
        if i is None or i >= len(r):
            return ""
        v = r[i]
        return str(v if v is not None else "").strip()

    out: list[JobRow] = []
    for n, r in enumerate(values[1:], start=2):
        if not any(str(c).strip() for c in r):
            continue
        out.append(JobRow(
            row=n,
            company=get(r, "Company"),
            title=get(r, "Job Title"),
            status=get(r, "Status"),
            url=get(r, "Listing URL"),
            pay=get(r, "Pay"),
            location=get(r, "Location / Remote"),
            notes=get(r, "Notes"),
            raw={h: get(r, h) for h in headers},
        ))
    return out


def load_csv(path: str | os.PathLike = DEFAULT_CSV) -> list[JobRow]:
    with open(path, newline="", encoding="utf-8") as f:
        values = list(csv.reader(f))
    return rows_from_values(values)


def load_google_sheet(sheet_id: str = SHEET_ID, tab: str = SHEET_TAB, reader=None) -> list[JobRow]:
    """Read the Google Sheet read-only.

    `reader` is an optional callable (sheet_id, range) -> list[list[str]] so the
    caller can plug in a read-only connector. Without one this raises; the local
    CSV mirror is the default source.
    """
    if reader is None:
        raise RuntimeError(
            "No Google Sheet reader configured. Use the local CSV mirror "
            f"({DEFAULT_CSV}) or pass a read-only reader callable."
        )
    values = reader(sheet_id, f"{tab}!A1:Z")
    return rows_from_values(values)


def not_applied(rows: Iterable[JobRow]) -> list[JobRow]:
    return [r for r in rows if r.status.strip().lower() == "not applied"]


# ---------------------------------------------------------------- local logging

def load_submission_log(path: Path = SUBMISSION_LOG) -> list[dict]:
    if not path.exists():
        return []
    return json.loads(path.read_text() or "[]")


def append_submission_log(entry: dict, path: Path = SUBMISSION_LOG) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    log = load_submission_log(path)
    entry = dict(entry)
    entry.setdefault("logged_at", dt.datetime.now().astimezone().isoformat(timespec="seconds"))
    log.append(entry)
    path.write_text(json.dumps(log, indent=2))


def prepare_sheet_updates(entries: list[dict]) -> list[dict]:
    """Build per-row cell updates keyed by header name. Sheet row order is never changed.

    Returns [{row, header, value}]. Nothing is written to the live Sheet.
    """
    mapping = {"Status": "new_status", "Date Applied": "date_applied", "Notes": "log_note"}
    updates = []
    for e in sorted(entries, key=lambda x: x.get("row", 0)):
        for h, key in mapping.items():
            if e.get(key) not in (None, ""):
                updates.append({"row": e["row"], "header": h, "value": e[key]})
    return updates


def export_log_csv(path: Path = SUBMISSION_LOG, out: Path | None = None) -> Path:
    out = out or path.with_suffix(".csv")
    log = load_submission_log(path)
    cols = ["logged_at", "row", "company", "title", "ats", "mode", "result", "screenshot", "url"]
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for e in log:
            w.writerow(e)
    return out

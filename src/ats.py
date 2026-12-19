"""ATS detection and application-URL resolution."""
from __future__ import annotations

import re
from urllib.parse import urlparse, parse_qs

SUPPORTED = ("greenhouse", "ashby", "lever")
ASSISTED = ("icims", "workable", "custom")


def detect_ats(url: str, page_html: str = "") -> str:
    u = url.lower()
    host = urlparse(u).netloc
    q = parse_qs(urlparse(url).query)
    if "ashbyhq.com" in host:
        return "ashby"
    if "lever.co" in host:
        return "lever"
    if "greenhouse.io" in host or "gh_jid" in q:
        return "greenhouse"
    if "icims.com" in host:
        return "icims"
    if "workable.com" in host:
        return "workable"
    h = page_html.lower()
    if "greenhouse.io/embed" in h or "boards.greenhouse.io" in h or "job-boards.greenhouse.io" in h:
        return "greenhouse"
    if "ashbyhq.com" in h:
        return "ashby"
    if "jobs.lever.co" in h:
        return "lever"
    if "icims.com" in h:
        return "icims"
    if "workable.com" in h:
        return "workable"
    return "custom"


def greenhouse_ids(url: str) -> tuple[str | None, str | None]:
    """Return (board, job_id) when they can be read from the URL."""
    p = urlparse(url)
    q = parse_qs(p.query)
    m = re.search(r"greenhouse\.io/(?:embed/job_app\?for=)?([^/?#]+)/jobs/(\d+)", url)
    if m:
        return m.group(1), m.group(2)
    m = re.search(r"embed/job_app", url)
    if m and "for" in q:
        return q["for"][0], (q.get("token") or [None])[0]
    if "gh_jid" in q:
        return None, q["gh_jid"][0]
    return None, None


def ashby_ids(url: str) -> tuple[str | None, str | None]:
    m = re.search(r"ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})", url, re.I)
    return (m.group(1), m.group(2)) if m else (None, None)


def lever_ids(url: str) -> tuple[str | None, str | None]:
    m = re.search(r"lever\.co/([^/?#]+)/([0-9a-f-]{36})", url, re.I)
    return (m.group(1), m.group(2)) if m else (None, None)


def application_url(ats: str, url: str, board: str | None = None) -> str:
    if ats == "ashby":
        org, jid = ashby_ids(url)
        return f"https://jobs.ashbyhq.com/{org}/{jid}/application" if org else url
    if ats == "lever":
        org, jid = lever_ids(url)
        return f"https://jobs.lever.co/{org}/{jid}/apply" if org else url
    if ats == "greenhouse":
        b, jid = greenhouse_ids(url)
        b = b or board
        if b and jid and "greenhouse.io" not in urlparse(url).netloc:
            return f"https://job-boards.greenhouse.io/embed/job_app?for={b}&token={jid}"
        return url
    return url

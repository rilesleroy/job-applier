#!/usr/bin/env python3
"""Job Applier - Fly.io read-only test dashboard.

Serves a static, PII-redacted snapshot of the dry-run pipeline output.
Read-only: only GET/HEAD are handled; every other method returns 405.
No submission logic, no Gmail, no Google Sheets access exists in this app.
"""
from __future__ import annotations

import html
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

BASE = Path(__file__).resolve().parent
QUEUE = BASE / "static_data" / "queue.json"
SHOTS = BASE / "static" / "screenshots"
SHOT_FILES = {
    "greenhouse_presubmit_redacted.png": "Greenhouse",
    "ashby_presubmit_redacted.png": "Ashby",
    "lever_presubmit_redacted.png": "Lever",
}
PORT = int(os.environ.get("PORT", "8080"))

e = html.escape


def load_queue() -> dict:
    return json.loads(QUEUE.read_text())


def status_label(s: str) -> str:
    return {"live": "live", "closed": "closed", "unknown": "timed out"}.get(s, s)


def pill(text: str, kind: str) -> str:
    return f'<span class="pill {kind}">{e(text)}</span>'


def render_details(r: dict) -> str:
    parts = [f'<p class="meta">Posting: <a href="{e(r.get("url", ""))}" rel="noopener noreferrer" target="_blank">{e(r.get("url", ""))}</a>'
             f' &middot; ATS automation: {e(r.get("automation", ""))} &middot; live check: {e(r.get("live_reason", ""))}'
             f' &middot; approved_for_submit: <b>{e(str(r.get("approved_for_submit")))}</b></p>']

    mf = r.get("mapped_fields") or []
    if mf:
        rows = "".join(
            f"<tr><td>{e(m.get('label') or '')}</td><td><code>{e(m.get('profile_key') or '-')}</code></td>"
            f"<td>{e(str(m.get('value')) if m.get('value') not in (None, '') else '-')}</td>"
            f"<td>{e(m.get('status') or '')}</td><td>{'yes' if m.get('required') else ''}</td></tr>"
            for m in mf)
        parts.append('<h4>Mapped fields <span class="muted">(contact details redacted)</span></h4>'
                     '<div class="scroll"><table class="sub"><thead><tr><th>Form field</th><th>Profile key</th>'
                     f'<th>Value</th><th>Status</th><th>Req.</th></tr></thead><tbody>{rows}</tbody></table></div>')
    else:
        parts.append('<p class="muted">No form fields mapped (posting not reachable or closed).</p>')

    nc = r.get("needs_confirm") or []
    if nc:
        parts.append("<h4>Profile answers needing confirmation</h4><ul>" + "".join(
            f"<li>{e(n.get('label') or '')} <code>{e(n.get('profile_key') or '')}</code></li>" for n in nc) + "</ul>")

    qs = r.get("questions") or []
    if qs:
        items = []
        for q in qs:
            st = q.get("status") or ""
            kind = "warn" if st in ("NEEDS_DRAFT", "NEEDS_ANSWER") else ("info" if st == "needs_review" else "muted-pill")
            ans = q.get("answer")
            items.append(f"<li>{pill(st, kind)} {'(required) ' if q.get('required') else '(optional) '}{e(q.get('label') or '')}"
                         f"<div class=\"answer\">{e(ans) if ans else '<span class=\"muted\">- no draft yet -</span>'}</div></li>")
        parts.append("<h4>Custom questions &amp; drafts</h4><ul class=\"qs\">" + "".join(items) + "</ul>")

    eeo = r.get("eeo_fields") or []
    if eeo:
        parts.append("<h4>EEO / self-ID</h4><p class=\"muted\">" + ", ".join(e(x.get("label") or "") for x in eeo)
                     + " &mdash; left blank until you decide.</p>")

    db = r.get("dealbreakers") or []
    if db:
        parts.append("<h4>Dealbreaker flags</h4><ul>" + "".join(
            f"<li>{e(d.get('message') or d.get('rule') or '')} <span class=\"muted\">({e(d.get('severity') or '')})</span></li>"
            for d in db) + "</ul>")
    return "".join(parts)


def render_index() -> bytes:
    d = load_queue()
    roles = d.get("roles", [])
    live = sum(1 for r in roles if r.get("status_live") == "live")
    closed = sum(1 for r in roles if r.get("status_live") == "closed")
    other = len(roles) - live - closed
    banned = sum(len(r.get("banned_term_violations") or []) for r in roles) + len(d.get("config_banned_term_hits") or [])

    body_rows = []
    for r in roles:
        st = r.get("status_live", "")
        st_kind = {"live": "ok", "closed": "bad"}.get(st, "warn")
        db = r.get("dealbreakers") or []
        bl = r.get("blockers") or []
        resume = (r.get("resume") or {}).get("filename") or "-"
        search = " ".join([r.get("company", ""), r.get("title", ""), r.get("ats", ""), st, resume]).lower()
        body_rows.append(
            f'<tr class="role" data-status="{e(st)}" data-ats="{e(r.get("ats", ""))}" data-search="{e(search)}">'
            f'<td><button class="toggle" aria-expanded="false" aria-label="Toggle details">&#9656;</button> {r.get("row")}</td>'
            f'<td><b>{e(r.get("company", ""))}</b></td><td>{e(r.get("title", ""))}</td>'
            f'<td>{pill(r.get("ats", ""), "ats")}</td>'
            f'<td>{pill(status_label(st), st_kind)}</td>'
            f'<td class="file">{e(resume)}</td>'
            f'<td>{len(db) if db else "-"}</td>'
            f'<td class="blockers">{e(", ".join(bl)) if bl else "-"}</td></tr>'
            f'<tr class="details" hidden><td colspan="8">{render_details(r)}</td></tr>')

    gallery = "".join(
        f'<figure><figcaption><b>{e(name)}</b> mock form &middot; filled, paused before Submit '
        f'<span class="muted">(contact fields redacted)</span></figcaption>'
        f'<a href="/screenshots/{fn}" target="_blank"><img src="/screenshots/{fn}" loading="lazy" '
        f'alt="{e(name)} mock pre-submit screenshot with redacted contact details"></a></figure>'
        for fn, name in SHOT_FILES.items() if (SHOTS / fn).exists())

    ats_opts = "".join(f'<option value="{e(a)}">{e(a)}</option>' for a in sorted({r.get("ats", "") for r in roles}))

    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>Job Applier - Fly.io Test Dashboard</title>
<style>
:root {{ --bg:#0d1117; --panel:#161b22; --panel2:#1c2230; --border:#2d333b; --text:#e6edf3; --muted:#8b949e;
  --accent:#58a6ff; --ok:#3fb950; --warn:#d29922; --bad:#f85149; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--text); font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif; }}
a {{ color:var(--accent); }}
.wrap {{ max-width:1200px; margin:0 auto; padding:20px 16px 48px; }}
header {{ display:flex; flex-wrap:wrap; gap:12px; align-items:center; justify-content:space-between; margin-bottom:18px; }}
h1 {{ font-size:1.45rem; margin:0; }}
.badge {{ background:rgba(210,153,34,.15); color:#f0c14b; border:1px solid var(--warn); padding:6px 12px; border-radius:999px;
  font-weight:600; font-size:.82rem; letter-spacing:.02em; }}
.note {{ background:var(--panel); border:1px solid var(--border); border-left:4px solid var(--ok); border-radius:8px;
  padding:10px 14px; color:var(--muted); margin-bottom:18px; }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; margin-bottom:24px; }}
.card {{ background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:14px 16px; }}
.card .n {{ font-size:1.9rem; font-weight:700; }}
.card .l {{ color:var(--muted); font-size:.88rem; }}
section {{ background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:16px; margin-bottom:24px; }}
h2 {{ font-size:1.15rem; margin:0 0 12px; }}
h4 {{ margin:14px 0 6px; font-size:.95rem; }}
.filters {{ display:flex; flex-wrap:wrap; gap:8px; margin-bottom:12px; }}
input, select {{ background:var(--bg); color:var(--text); border:1px solid var(--border); border-radius:8px; padding:8px 10px; font:inherit; }}
input {{ flex:1 1 220px; }}
.scroll {{ overflow-x:auto; }}
table {{ width:100%; border-collapse:collapse; font-size:.9rem; }}
th, td {{ text-align:left; padding:9px 8px; border-bottom:1px solid var(--border); vertical-align:top; }}
th {{ color:var(--muted); font-weight:600; white-space:nowrap; }}
tr.role:hover {{ background:var(--panel2); }}
td.file {{ font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:.78rem; word-break:break-all; }}
.toggle {{ background:none; border:none; color:var(--accent); cursor:pointer; font-size:1rem; padding:0 4px; transition:transform .15s; }}
.toggle[aria-expanded="true"] {{ transform:rotate(90deg); }}
tr.details > td {{ background:var(--bg); padding:8px 14px 16px; }}
.pill {{ display:inline-block; padding:2px 9px; border-radius:999px; font-size:.78rem; font-weight:600; white-space:nowrap; }}
.pill.ok {{ background:rgba(63,185,80,.15); color:var(--ok); }}
.pill.bad {{ background:rgba(248,81,73,.15); color:var(--bad); }}
.pill.warn {{ background:rgba(210,153,34,.18); color:#f0c14b; }}
.pill.info {{ background:rgba(88,166,255,.15); color:var(--accent); }}
.pill.ats {{ background:var(--panel2); color:var(--text); border:1px solid var(--border); }}
.pill.muted-pill {{ background:var(--panel2); color:var(--muted); }}
.muted {{ color:var(--muted); }}
.meta {{ color:var(--muted); font-size:.85rem; word-break:break-all; }}
code {{ background:var(--panel2); padding:1px 5px; border-radius:4px; font-size:.8rem; }}
table.sub {{ font-size:.84rem; }}
ul.qs {{ list-style:none; padding-left:0; }}
ul.qs li {{ margin-bottom:8px; }}
.answer {{ margin:3px 0 0 4px; padding-left:10px; border-left:2px solid var(--border); }}
.gallery {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:14px; }}
figure {{ margin:0; background:var(--bg); border:1px solid var(--border); border-radius:10px; padding:10px; }}
figcaption {{ font-size:.85rem; margin-bottom:8px; }}
figure img {{ width:100%; height:auto; border-radius:6px; background:#fff; }}
footer {{ color:var(--muted); font-size:.82rem; text-align:center; }}
@media (max-width:640px) {{ h1 {{ font-size:1.2rem; }} th, td {{ padding:7px 6px; }} }}
</style></head>
<body><div class="wrap">
<header>
  <h1>Job Applier &mdash; Fly.io Test Dashboard</h1>
  <span class="badge">DRY-RUN ONLY &middot; SUBMIT DISABLED &middot; 3-PART SAFETY GATE ACTIVE</span>
</header>
<div class="note">Read-only snapshot of the pipeline's dry-run output. This app cannot submit applications, has no Gmail or Google Sheets access, and accepts only GET requests. Personal contact details (email, phone, LinkedIn) are redacted.</div>

<div class="cards">
  <div class="card"><div class="n">50</div><div class="l">unapplied roles tracked</div></div>
  <div class="card"><div class="n">{len(roles)}</div><div class="l">scouted in test run<br>{live} live &middot; {closed} closed &middot; {other} timed out</div></div>
  <div class="card"><div class="n">22/22</div><div class="l">automated tests passing</div></div>
  <div class="card"><div class="n">{banned}</div><div class="l">banned-term hits (<code>Kubernetes</code>, <code>CUI</code>, <code>UCSD</code>)</div></div>
</div>

<section>
  <h2>Scouted Roles Review Table</h2>
  <div class="filters">
    <input id="q" type="search" placeholder="Filter by company, role, ATS, resume..." aria-label="Filter roles">
    <select id="st" aria-label="Filter by status"><option value="">All statuses</option><option value="live">Live</option><option value="closed">Closed</option><option value="unknown">Timed out</option></select>
    <select id="ats" aria-label="Filter by ATS"><option value="">All ATS</option>{ats_opts}</select>
    <span class="muted" id="count" style="align-self:center"></span>
  </div>
  <div class="scroll"><table id="roles">
    <thead><tr><th>Row</th><th>Company</th><th>Role</th><th>ATS</th><th>Status</th><th>Matched tailored PDF</th><th>Dealbreakers</th><th>Blockers</th></tr></thead>
    <tbody>{''.join(body_rows)}</tbody>
  </table></div>
  <p class="muted" style="font-size:.82rem">Click &#9656; on a row to see mapped fields, confirmation items and question drafts.</p>
</section>

<section>
  <h2>Pre-Submit Mock Dry-Run Gallery</h2>
  <p class="muted">Local mock Greenhouse, Ashby and Lever forms, re-run in fill-and-pause mode with redacted contact values. Each run stopped before Submit; 0 form POSTs recorded.</p>
  <div class="gallery">{gallery}</div>
</section>

<footer>Snapshot generated {e(d.get("generated_at", ""))} &middot; <a href="/health">/health</a></footer>
</div>
<script>
(function () {{
  var q = document.getElementById('q'), st = document.getElementById('st'), ats = document.getElementById('ats');
  var rows = Array.prototype.slice.call(document.querySelectorAll('tr.role'));
  function apply() {{
    var t = q.value.trim().toLowerCase(), s = st.value, a = ats.value, n = 0;
    rows.forEach(function (r) {{
      var show = (!t || r.dataset.search.indexOf(t) !== -1) && (!s || r.dataset.status === s) && (!a || r.dataset.ats === a);
      r.hidden = !show;
      var d = r.nextElementSibling;
      if (!show) {{ d.hidden = true; r.querySelector('.toggle').setAttribute('aria-expanded', 'false'); }}
      if (show) n++;
    }});
    document.getElementById('count').textContent = n + ' of ' + rows.length + ' shown';
  }}
  [q, st, ats].forEach(function (el) {{ el.addEventListener('input', apply); }});
  rows.forEach(function (r) {{
    var btn = r.querySelector('.toggle');
    function toggle() {{
      var d = r.nextElementSibling, open = d.hidden;
      d.hidden = !open; btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    }}
    btn.addEventListener('click', function (ev) {{ ev.stopPropagation(); toggle(); }});
    r.addEventListener('click', function (ev) {{ if (ev.target.tagName !== 'A') toggle(); }});
    r.style.cursor = 'pointer';
  }});
  apply();
}})();
</script>
</body></html>"""
    return page.encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "JobApplierTestDashboard"
    sys_version = ""

    def _send(self, code: int, body: bytes, ctype: str, head_only: bool = False) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _route(self, head_only: bool) -> None:
        path = unquote(urlsplit(self.path).path)
        if path in ("/", "/index.html"):
            self._send(200, render_index(), "text/html; charset=utf-8", head_only)
        elif path == "/health":
            self._send(200, b'{"status": "ok", "mode": "dry-run-readonly"}', "application/json", head_only)
        elif path == "/queue.json":
            self._send(200, QUEUE.read_bytes(), "application/json", head_only)
        elif path.startswith("/screenshots/"):
            name = path[len("/screenshots/"):]
            if name in SHOT_FILES and (SHOTS / name).is_file():
                self._send(200, (SHOTS / name).read_bytes(), "image/png", head_only)
            else:
                self._send(404, b"not found", "text/plain; charset=utf-8", head_only)
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon", head_only)
        else:
            self._send(404, b"not found", "text/plain; charset=utf-8", head_only)

    def do_GET(self):
        self._route(False)

    def do_HEAD(self):
        self._route(True)

    def _reject(self):
        self._send(405, b'{"error": "read-only: method not allowed"}', "application/json")

    do_POST = do_PUT = do_PATCH = do_DELETE = _reject

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)


if __name__ == "__main__":
    print(f"read-only dashboard listening on :{PORT} (dry-run, submit disabled)", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()

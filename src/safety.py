"""Network and submit safety gates.

Read-only network policy (Pass 1 and any dry run):
  * GET / HEAD are allowed.
  * POST is allowed only for Ashby's read-only GraphQL queries (operationName starts
    with "Api", e.g. ApiJobPosting), because Ashby loads postings with POST queries.
  * Every other non-GET request is aborted and recorded. That includes application
    submissions, resume-upload parsing, and telemetry.

Submit gate: clicking Submit requires ALL THREE of
  --allow-submit on the CLI, ALLOW_REAL_SUBMIT=1 in the environment, and
  "approved_for_submit": true on the role's entry in the approved queue.
"""
from __future__ import annotations

import json
import os
from urllib.parse import urlparse


class SubmitBlocked(RuntimeError):
    pass


def is_readonly_request(method: str, url: str, post_data: str | None) -> bool:
    m = method.upper()
    if m in ("GET", "HEAD"):
        return True
    if m == "POST" and "ashbyhq.com/api/non-user-graphql" in url:
        try:
            op = (json.loads(post_data or "{}") or {}).get("operationName") or ""
        except Exception:
            return False
        bad = ("submit", "create", "update", "upload", "delete", "set", "save")
        return op.startswith("Api") and not any(b in op.lower() for b in bad)
    return False


class NetworkGuard:
    """Playwright route handler. mode='readonly' blocks writes; mode='live' allows them
    but still records them."""

    def __init__(self, mode: str = "readonly"):
        self.mode = mode
        self.blocked: list[dict] = []
        self.allowed_writes: list[dict] = []

    def install(self, context) -> None:
        context.route("**/*", self._handle)
        # Block form submissions at the DOM level too (covers JS-triggered submits).
        context.add_init_script(
            """(() => {
              if (%s) {
                window.__submitAttempts = 0;
                const block = (e) => { window.__submitAttempts++; e.preventDefault(); e.stopImmediatePropagation(); };
                document.addEventListener('submit', block, true);
                HTMLFormElement.prototype.submit = function(){ window.__submitAttempts++; };
                HTMLFormElement.prototype.requestSubmit = function(){ window.__submitAttempts++; };
              }
            })();""" % ("true" if self.mode == "readonly" else "false")
        )

    def _handle(self, route, request=None):
        req = request or route.request
        if self.mode != "readonly" or is_readonly_request(req.method, req.url, req.post_data):
            if req.method.upper() not in ("GET", "HEAD"):
                self.allowed_writes.append({"method": req.method, "url": req.url[:200]})
            route.continue_()
            return
        self.blocked.append({"method": req.method, "url": req.url[:200]})
        route.abort()


def submit_gate(allow_submit_flag: bool, role: dict, env: dict | None = None) -> tuple[bool, list[str]]:
    env = os.environ if env is None else env
    missing = []
    if not allow_submit_flag:
        missing.append("--allow-submit not passed")
    if env.get("ALLOW_REAL_SUBMIT") != "1":
        missing.append("ALLOW_REAL_SUBMIT is not 1")
    if role.get("approved_for_submit") is not True:
        missing.append("role approved_for_submit is not true")
    return (not missing), missing

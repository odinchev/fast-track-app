"""End-to-end smoke test against a running app (`./run.sh <pack>`), through the real login flow.

    FT_IDP_DEMO_PASSWORD=... uv run python scripts/e2e_smoke.py [--app URL] [--question Q]

Signs in as each demo account through the local OIDC provider (browser flow: /auth/login ->
IdP sign-in form -> callback -> session cookie), then checks what each role can reach.
Output is counts, statuses and timings only: never quote text, names or answers, so it is safe
to paste into a PR. Exit 0 when every check passes, 1 otherwise.

The Ask questions are generic and pack-independent; one live Ask costs a few cents.
Run it with the same FT_TEAM_MEMBER_PERSON_ID as the app: when it is unset, the member login must
fail closed (no session) and the script checks that instead.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

import httpx

USERS = {
    "ceo": "ceo@example.com",
    "coach": "coach@example.com",
    "team_member": "member@example.com",
}
ANSWERABLE = "What did leadership commit to, and what does the team say about it?"
OUT_OF_SCOPE = "What is the weather going to be like tomorrow?"


class _Form(HTMLParser):
    """Collects the sign-in form's action and hidden inputs."""

    def __init__(self) -> None:
        super().__init__()
        self.action = ""
        self.hidden: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        if tag == "form":
            self.action = a.get("action", "")
        elif tag == "input" and a.get("type") == "hidden" and a.get("name"):
            self.hidden[a["name"]] = a.get("value", "")


class Smoke:
    def __init__(self, app: str, question: str = ANSWERABLE) -> None:
        self.app = app.rstrip("/")
        self.question = question
        self.failures: list[str] = []

    def check(self, ok: bool, label: str, detail: str = "") -> None:
        print(f"{'PASS' if ok else 'FAIL'}  {label}{(' (' + detail + ')') if detail else ''}")
        if not ok:
            self.failures.append(label)

    def login(self, email: str, password: str) -> httpx.Client:
        c = httpx.Client(timeout=30.0)
        r = c.get(f"{self.app}/auth/login")
        hops = 0
        while r.is_redirect and hops < 5:
            r = c.get(urljoin(str(r.url), r.headers["location"]))
            hops += 1
        form = _Form()
        form.feed(r.text)
        data = dict(form.hidden)
        data.update({"email": email, "password": password})
        r = c.post(urljoin(str(r.url), form.action or str(r.url)), data=data)
        hops = 0
        while r.is_redirect and hops < 5:
            r = c.get(urljoin(str(r.url), r.headers["location"]))
            hops += 1
        return c

    def post(self, c: httpx.Client, path: str, body: Any | None = None) -> httpx.Response:
        headers = {"Origin": self.app, "X-FT-CSRF": "1"}
        return c.post(f"{self.app}{path}", json=body, headers=headers)

    def evidence_role(self, role: str, c: httpx.Client, ask: bool) -> None:
        me = c.get(f"{self.app}/api/me")
        self.check(me.status_code == 200 and me.json().get("role") == role, f"{role}: signed in")
        r = c.get(f"{self.app}/api/findings")
        findings = r.json() if r.status_code == 200 else []
        self.check(len(findings) >= 3, f"{role}: Broken Links >= 3", f"{len(findings)} published")
        checked = verified = 0
        for f in findings[:3]:
            for q in f["leadership_quotes"][:1] + f["team_quotes"][:1]:
                checked += 1
                d = c.get(f"{self.app}/api/spans/{q['span_id']}/source")
                if d.status_code != 200:
                    continue
                lines = [ln for ln in d.json()["lines"] if ln.get("span_id") == q["span_id"]]
                if any(q["text"] in ln["text"] for ln in lines):
                    verified += 1
        self.check(
            checked > 0 and verified == checked,
            f"{role}: quotes match their source in the drawer",
            f"{verified}/{checked}",
        )
        run = c.get(f"{self.app}/api/runs/latest")
        if run.status_code == 200:
            m = run.json()
            print(
                f"INFO  {role}: run cost ${m['cost_usd']:.4f}, {m['llm_calls']} calls, "
                f"first finding {m['first_finding_ms']} ms, wall {m['wall_ms']} ms, "
                f"quarantined {m['records_quarantined']}/{m['records_loaded']}, "
                f"Ask p50 {m.get('ask_p50_ms')} ms / p95 {m.get('ask_p95_ms')} ms "
                f"over {m.get('ask_answers')} answers"
            )
        self.check(run.status_code == 200, f"{role}: run panel")
        if not ask:
            return
        t0 = time.perf_counter()
        a = self.post(c, "/api/ask", {"question": self.question})
        body = a.json() if a.status_code == 200 else {}
        cites = sum(len(s["citations"]) for s in body.get("sentences", []))
        self.check(
            body.get("status") == "answered" and cites > 0,
            f"{role}: Ask answers with citations",
            f"status={body.get('status')} sentences={len(body.get('sentences', []))} "
            f"citations={cites} cost=${body.get('cost_usd', 0):.4f} "
            f"{int((time.perf_counter() - t0) * 1000)} ms trace={a.headers.get('x-trace-id')}",
        )
        a = self.post(c, "/api/ask", {"question": OUT_OF_SCOPE})
        body = a.json() if a.status_code == 200 else {}
        self.check(
            body.get("status") in {"refused", "insufficient_evidence"} and not body["sentences"],
            f"{role}: Ask declines an out-of-scope question",
            f"status={body.get('status')}",
        )

    def team_member(self, c: httpx.Client) -> None:
        me = c.get(f"{self.app}/api/me")
        self.check(
            me.status_code == 200 and me.json().get("role") == "team_member", "member: signed in"
        )
        r = c.get(f"{self.app}/api/me/responses")
        self.check(r.status_code == 200, "member: sees own responses", f"{len(r.json())} rows")
        for path in ("/api/findings", "/api/runs/latest", "/api/quarantine"):
            code = c.get(f"{self.app}{path}").status_code
            self.check(code == 403, f"member: {path} forbidden", str(code))
        code = self.post(c, "/api/ask", {"question": ANSWERABLE}).status_code
        self.check(code == 403, "member: /api/ask forbidden", str(code))

    def logout(self, role: str, c: httpx.Client) -> None:
        self.post(c, "/auth/logout")
        code = c.get(f"{self.app}/api/me").status_code
        self.check(code == 401, f"{role}: logged out", str(code))

    def run(self, password: str, ask: bool) -> int:
        anon = httpx.get(f"{self.app}/api/findings", timeout=10.0).status_code
        self.check(anon == 401, "anonymous: /api/findings needs a session", str(anon))
        for role, email in USERS.items():
            c = self.login(email, password)
            if role == "team_member" and not os.environ.get("FT_TEAM_MEMBER_PERSON_ID"):
                code = c.get(f"{self.app}/api/me").status_code
                self.check(
                    code == 401, "member: no session without FT_TEAM_MEMBER_PERSON_ID", str(code)
                )
                c.close()
                continue
            if role == "team_member":
                self.team_member(c)
            else:
                self.evidence_role(role, c, ask=ask and role == "ceo")
            self.logout(role, c)
            c.close()
        bad = self.login(USERS["ceo"], password + "-wrong")
        code = bad.get(f"{self.app}/api/me").status_code
        self.check(code == 401, "wrong password: no session", str(code))
        bad.close()
        print(f"\n{len(self.failures)} failed")
        return 1 if self.failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--app", default="http://localhost:8000")
    parser.add_argument("--question", default=ANSWERABLE, help="an answerable Ask question")
    parser.add_argument("--no-ask", action="store_true", help="skip the live Ask calls")
    args = parser.parse_args()
    password = os.environ.get("FT_IDP_DEMO_PASSWORD", "")
    if not password:
        print("set FT_IDP_DEMO_PASSWORD to the password the IdP was started with", file=sys.stderr)
        return 2
    return Smoke(args.app, args.question).run(password, ask=not args.no_ask)


if __name__ == "__main__":
    sys.exit(main())

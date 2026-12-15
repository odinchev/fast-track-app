"""End-to-end smoke test against a running app (`./run.sh <pack>`), through the real login flow.

    FT_IDP_PASSWORD_CEO=... FT_IDP_PASSWORD_COACH=... FT_IDP_PASSWORD_MEMBER1=... \
    FT_IDP_PASSWORD_MEMBER2=... uv run python scripts/e2e_smoke.py [--app URL] [--question Q]

Signs in as each demo account through the local OIDC provider (browser flow: /auth/login ->
IdP sign-in form -> callback -> session cookie), then checks what each role can reach.
Output is counts, statuses and timings only: never quote text, names or answers, so it is safe
to paste into a PR. Exit 0 when every check passes, 1 otherwise.

Every demo account has its own password (D-75): pass the ones the IdP printed (or was pinned to).
Both team members must be mapped to a person of the loaded pack in the role file (D-73): the
committed config/roles.demo.yaml maps them to synthetic ids of tests/packs/messy (run.sh uses it
for that pack only); for another pack, point FT_ROLE_MAP at a role file outside the repository.

The Ask questions are generic and pack-independent; one live Ask costs a few cents.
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

# account -> (e-mail, role). Each account's password comes from FT_IDP_PASSWORD_<ACCOUNT>.
ACCOUNTS = {
    "ceo": ("ceo@example.com", "ceo"),
    "coach": ("coach@example.com", "coach"),
    "member1": ("member1@example.com", "team_member"),
    "member2": ("member2@example.com", "team_member"),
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

    def team_member(self, account: str, c: httpx.Client) -> list[Any]:
        me = c.get(f"{self.app}/api/me")
        self.check(
            me.status_code == 200 and me.json().get("role") == "team_member",
            f"{account}: signed in",
            "" if me.status_code == 200 else f"{me.status_code}: account mapped to a person?",
        )
        r = c.get(f"{self.app}/api/me/responses")
        rows: list[Any] = r.json() if r.status_code == 200 else []
        self.check(r.status_code == 200, f"{account}: sees own responses", f"{len(rows)} rows")
        for path in ("/api/findings", "/api/runs/latest", "/api/quarantine"):
            code = c.get(f"{self.app}{path}").status_code
            self.check(code == 403, f"{account}: {path} forbidden", str(code))
        code = self.post(c, "/api/ask", {"question": ANSWERABLE}).status_code
        self.check(code == 403, f"{account}: /api/ask forbidden", str(code))
        return rows

    def logout(self, role: str, c: httpx.Client) -> None:
        self.post(c, "/auth/logout")
        code = c.get(f"{self.app}/api/me").status_code
        self.check(code == 401, f"{role}: logged out", str(code))

    def run(self, passwords: dict[str, str], ask: bool) -> int:
        anon = httpx.get(f"{self.app}/api/findings", timeout=10.0).status_code
        self.check(anon == 401, "anonymous: /api/findings needs a session", str(anon))
        member_rows: dict[str, list[Any]] = {}
        for account, (email, role) in ACCOUNTS.items():
            c = self.login(email, passwords[account])
            if role == "team_member":
                member_rows[account] = self.team_member(account, c)
            else:
                self.evidence_role(role, c, ask=ask and role == "ceo")
            self.logout(account, c)
            c.close()
        a, b = member_rows.get("member1", []), member_rows.get("member2", [])
        self.check(bool(a) and bool(b) and a != b, "members see different answers (their own)")
        for label, email, password in (
            ("wrong password", ACCOUNTS["ceo"][0], passwords["ceo"] + "-wrong"),
            ("a member's password on the CEO account", ACCOUNTS["ceo"][0], passwords["member1"]),
        ):
            bad = self.login(email, password)
            code = bad.get(f"{self.app}/api/me").status_code
            self.check(code == 401, f"{label}: no session", str(code))
            bad.close()
        print(f"\n{len(self.failures)} failed")
        return 1 if self.failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--app", default="http://localhost:8000")
    parser.add_argument("--question", default=ANSWERABLE, help="an answerable Ask question")
    parser.add_argument("--no-ask", action="store_true", help="skip the live Ask calls")
    args = parser.parse_args()
    passwords = {a: os.environ.get(f"FT_IDP_PASSWORD_{a.upper()}", "") for a in ACCOUNTS}
    missing = [f"FT_IDP_PASSWORD_{a.upper()}" for a, pw in passwords.items() if not pw]
    if missing:
        print(f"set {', '.join(missing)} (each account's IdP password)", file=sys.stderr)
        return 2
    return Smoke(args.app, args.question).run(passwords, ask=not args.no_ask)


if __name__ == "__main__":
    sys.exit(main())

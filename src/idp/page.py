"""HTML for the identity provider's pages (login card styled like design/index.html).

Every dynamic value goes through `html.escape`. Styles are inline in one `<style nonce>` block so
the page can run under `default-src 'none'` (no external fonts, scripts or images).
"""

from __future__ import annotations

import html
from collections.abc import Mapping

from src.idp.users import DEMO_USERS

_CSS = """
:root{--bg:#f5f6f8;--ink:#0f172a;--ink-2:#334155;--muted:#526077;--line:#e3e7ee;--line-2:#cdd4df;
--soft:#f8fafc;--link:#1d4ed8;--red:#b42318;--red-bg:#fef3f2;
--font:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
*,*::before,*::after{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-family:var(--font);font-size:15px;
line-height:1.5}
h1{font-size:22px;margin:26px 0 6px;letter-spacing:-.02em}
p{margin:0}
.wrap{min-height:100vh;display:grid;place-items:center;padding:24px}
.card{width:400px;max-width:100%;background:#fff;border:1px solid var(--line);border-radius:14px;
padding:36px 32px 28px;box-shadow:0 8px 28px rgba(15,23,42,.08)}
.logo{display:flex;align-items:center;gap:10px;font-weight:800;font-size:18px}
.logo i{width:30px;height:30px;border-radius:7px;background:var(--ink);display:grid;
place-items:center;color:#fff;font-style:normal;font-size:14px}
.muted{color:var(--muted);font-size:14px}
fieldset{border:0;padding:0;margin:22px 0 0}
legend{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.06em;
color:var(--muted);padding:0;margin-bottom:10px}
.opt{display:flex;align-items:center;gap:10px;padding:9px 12px;border:1px solid var(--line);
border-radius:8px;margin-bottom:6px;cursor:pointer;font-size:14px}
.opt:has(input:checked){border-color:var(--ink);background:var(--soft)}
.opt input{accent-color:var(--ink);margin:0}
.opt small{margin-left:auto;color:var(--muted);font-size:12px}
label.f{display:block;font-size:13px;font-weight:600;margin-top:16px}
input[type=password]{width:100%;margin-top:6px;padding:10px 12px;border:1px solid var(--line-2);
border-radius:8px;font:inherit}
button{width:100%;margin-top:22px;padding:12px;border:0;border-radius:8px;background:var(--ink);
color:#fff;font:inherit;font-size:15px;font-weight:600;cursor:pointer}
button:hover{background:#1e293b}
:focus-visible{outline:2px solid var(--link);outline-offset:2px}
.err{margin-top:18px;padding:10px 12px;border-radius:8px;background:var(--red-bg);
color:var(--red);font-size:14px}
.fine{font-size:12px;color:var(--muted);margin-top:12px;text-align:center}
"""

# Parameters carried through the login form; re-validated server-side on POST.
CARRIED = (
    "client_id",
    "redirect_uri",
    "response_type",
    "scope",
    "state",
    "nonce",
    "code_challenge",
    "code_challenge_method",
)


def _shell(nonce: str, body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="referrer" content="no-referrer"><title>Sign in</title>'
        f'<style nonce="{html.escape(nonce, quote=True)}">{_CSS}</style></head>'
        f'<body><main class="wrap"><div class="card">'
        '<div class="logo"><i aria-hidden="true">FT</i>Fast Track</div>'
        f"{body}</div></main></body></html>"
    )


def login_page(
    nonce: str, *, params: Mapping[str, str], csrf: str, error: str | None = None
) -> str:
    esc = html.escape
    hidden = "".join(
        f'<input type="hidden" name="{name}" value="{esc(params.get(name, ""), quote=True)}">'
        for name in CARRIED
    )
    options = "".join(
        f'<label class="opt"><input type="radio" name="email" value="{esc(u.email, quote=True)}"'
        f"{' checked' if i == 0 else ''}>{esc(u.name)}"
        f"<small>{esc(u.caption)} &middot; {esc(u.email)}</small></label>"
        for i, u in enumerate(DEMO_USERS)
    )
    error_html = f'<p class="err" role="alert">{esc(error)}</p>' if error else ""
    body = (
        "<h1>Evidence workspace</h1>"
        '<p class="muted">Sign in with your company account. '
        "Your role decides what you can see.</p>"
        f'<form method="post" action="/authorize" autocomplete="off">{hidden}'
        f'<input type="hidden" name="csrf" value="{esc(csrf, quote=True)}">'
        f"<fieldset><legend>Local demo accounts</legend>{options}</fieldset>"
        '<label class="f" for="pw">Demo password</label>'
        '<input id="pw" type="password" name="password" required autocomplete="current-password">'
        f"{error_html}"
        '<button type="submit">Sign in</button></form>'
        '<p class="fine">OpenID Connect &middot; you will return to the app after signing in</p>'
    )
    return _shell(nonce, body)


def error_page(nonce: str, message: str) -> str:
    """Generic error card. `message` is always one of our own constants, never user input."""
    body = (
        "<h1>Sign-in problem</h1>"
        f'<p class="muted" role="alert">{html.escape(message)}</p>'
        '<p class="fine">Go back to the app and start again.</p>'
    )
    return _shell(nonce, body)

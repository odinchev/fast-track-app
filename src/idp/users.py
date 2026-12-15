"""The three pre-seeded demo identities of the local OpenID provider (SPEC §9).

Claims are invented ("Demo CEO" ...), never client names. Roles are NOT decided here: the app maps
the verified e-mail to a role through `config/roles.yaml` (D-31), so the IdP only proves identity.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DemoUser:
    email: str
    sub: str
    name: str
    caption: str  # shown next to the account on the login page


DEMO_USERS: tuple[DemoUser, ...] = (
    DemoUser("ceo@example.com", "demo-ceo", "Demo CEO", "CEO"),
    DemoUser("coach@example.com", "demo-coach", "Demo Coach", "Leadership coach"),
    DemoUser("member1@example.com", "demo-member-1", "Demo Member One", "Team member"),
    DemoUser("member2@example.com", "demo-member-2", "Demo Member Two", "Team member"),
)

USERS_BY_EMAIL: dict[str, DemoUser] = {u.email: u for u in DEMO_USERS}

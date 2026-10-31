import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from jeevora.domain.enums import Role
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.models import AppUser

_TOUCH_INTERVAL = timedelta(minutes=5)


@dataclass(frozen=True)
class DirectoryUser:
    username: str
    display_name: str
    roles: frozenset[Role]
    org_id: uuid.UUID = DEFAULT_ORG_ID


DEMO_USERS = (
    DirectoryUser("coordinator1", "Casey Coordinator (demo)", frozenset({Role.COORDINATOR})),
    DirectoryUser("coordinator2", "Corin Coordinator (demo)", frozenset({Role.COORDINATOR})),
    DirectoryUser("clinician1", "Dr. Alex Clinician (demo)", frozenset({Role.CLINICIAN})),
    DirectoryUser("clinician2", "Dr. Robin Clinician (demo)", frozenset({Role.CLINICIAN})),
    DirectoryUser("admin1", "Avery Admin (demo)", frozenset({Role.ADMIN})),
    DirectoryUser("auditor1", "Sam Auditor (demo)", frozenset({Role.AUDITOR})),
    DirectoryUser("integration1", "Simulated integration identity", frozenset({Role.INTEGRATION})),
)


def _to_roles(raw: list[str] | None) -> frozenset[Role]:
    return frozenset(Role(r) for r in (raw or []) if r in Role.__members__)


class UserDirectory:
    """Users known to the application, stored in app_user.

    Demo mode loads fixed fictional users at startup; OIDC mode provisions a user on first sign-in and
    refreshes their roles from the token. Owner assignment and assignability checks read from here.
    """

    def __init__(self, session: Session) -> None:
        self.session = session

    def all(self) -> list[DirectoryUser]:
        """Active users of the session's organisation (all organisations for an unscoped platform session)."""
        stmt = select(AppUser).where(AppUser.active.is_(True)).order_by(AppUser.username)
        org = self.session.info.get("org_id")
        if org is not None:
            stmt = stmt.where(AppUser.org_id == org)
        return [
            DirectoryUser(u.username, u.display_name, _to_roles(u.roles), u.org_id) for u in self.session.scalars(stmt)
        ]

    def find(self, username: str) -> DirectoryUser | None:
        u = self.session.get(AppUser, username)
        if u is None or not u.active:
            return None
        return DirectoryUser(u.username, u.display_name, _to_roles(u.roles), u.org_id)

    def with_role(self, role: Role) -> list[DirectoryUser]:
        return [u for u in self.all() if role in u.roles]

    def has_role(self, username: str, role: Role) -> bool:
        user = self.find(username)
        org = self.session.info.get("org_id")
        return user is not None and role in user.roles and (org is None or user.org_id == org)

    def upsert(
        self,
        username: str,
        display_name: str,
        roles: frozenset[Role],
        now: datetime,
        org_id: uuid.UUID = DEFAULT_ORG_ID,
    ) -> None:
        """Creates or refreshes a user; writes only when something changed or the touch interval elapsed.

        A new user joins `org_id`; an existing user keeps their organisation (a token cannot move someone). A
        deactivated user stays deactivated: signing in with a valid token does not bring a leaver back.
        """
        wanted = sorted(r.value for r in roles)
        u = self.session.get(AppUser, username)
        if u is None:
            try:
                with self.session.begin_nested():  # a savepoint: losing the race must not abort the request
                    self.session.add(
                        AppUser(
                            username=username, org_id=org_id, display_name=display_name, roles=wanted, active=True,
                            created_at=now, last_seen_at=now,
                        )
                    )  # fmt: skip
            except IntegrityError:
                pass  # a concurrent request or replica created the same user first; that row is the user
        elif sorted(u.roles or []) != wanted or now - u.last_seen_at > _TOUCH_INTERVAL:
            u.roles = wanted
            u.last_seen_at = now
            self.session.flush()

    def set_active(self, username: str, active: bool, org_id: uuid.UUID) -> bool | None:
        """Joiner/leaver switch for a user of `org_id`. Returns the previous state, or None if there is no such user."""
        u = self.session.get(AppUser, username)
        if u is None or u.org_id != org_id:
            return None
        previous = u.active
        u.active = active
        self.session.flush()
        return previous

    def ensure_demo_users(self, now: datetime) -> None:
        for d in DEMO_USERS:
            if self.session.get(AppUser, d.username) is None:
                self.upsert(d.username, d.display_name, d.roles, now, d.org_id)

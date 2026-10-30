import uuid
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from jeevora.application.access import can_read
from jeevora.application.audit import AuditService
from jeevora.application.pagination import paginate_query
from jeevora.application.views import OwnershipView, PageResponse, TeamView
from jeevora.domain.actor import Actor
from jeevora.domain.enums import CASE_OPEN, Role
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import Permission
from jeevora.infrastructure.models import CaseRecord, OwnershipHistory, Team, TeamMember
from jeevora.runtime import Runtime
from jeevora.security.users import UserDirectory
from jeevora.workflows.policy import EscalationStep

LEAD = "LEAD"
MEMBER = "MEMBER"


class OwnershipService:
    """Teams, who a case belongs to, the insert-only hand-off history and escalation destinations.

    A case is owned by a person, a team, or both. A case with neither is unassigned and is raised as an exception.
    """

    def __init__(self, session: Session, rt: Runtime, directory: UserDirectory, audit: AuditService) -> None:
        self.session = session
        self.rt = rt
        self.directory = directory
        self.audit = audit

    # ---- teams ----

    def team_for_role(self, role: Role) -> Team | None:
        return self.session.scalars(select(Team).where(Team.handles_role == role.value).order_by(Team.code)).first()

    def member_usernames(self, team_id: uuid.UUID) -> set[str]:
        return set(self.session.scalars(select(TeamMember.username).where(TeamMember.team_id == team_id)))

    def lead_of(self, team_id: uuid.UUID) -> str | None:
        return self.session.scalars(
            select(TeamMember.username)
            .where(TeamMember.team_id == team_id, TeamMember.team_role == LEAD)
            .order_by(TeamMember.username)
        ).first()

    def teams(self, page: int, size: int) -> PageResponse[TeamView]:
        stmt: Select[Any] = select(Team).order_by(Team.code)
        return paginate_query(self.session, stmt, page, size, self.team_view)

    def create_team(self, code: str, name: str, handles_role: Role | None, actor: Actor) -> Team:
        actor.authorize(Permission.MANAGE_TEAMS)
        if self.session.scalar(select(Team).where(Team.code == code)) is not None:
            raise ApiError.conflict("TEAM_EXISTS", "A team with that code already exists")
        team = Team(
            id=uuid.uuid4(), code=code, name=name, handles_role=handles_role.value if handles_role else None,
            created_at=self.rt.clock.now(),
        )  # fmt: skip
        self.session.add(team)
        self.audit.record(None, actor, "TEAM_CREATED", None, {"code": code, "handlesRole": handles_role}, None)
        return team

    def add_member(self, team_code: str, username: str, lead: bool, actor: Actor) -> Team:
        actor.authorize(Permission.MANAGE_TEAMS)
        team = self.session.scalar(select(Team).where(Team.code == team_code))
        if team is None:
            raise ApiError.not_found("Team")
        user = self.directory.find(username)
        org = self.session.info.get("org_id")
        if user is None or (org is not None and user.org_id != org):
            raise ApiError.bad_request("INVALID_OWNER", "Unknown user")
        member = self.session.get(TeamMember, (team.id, username))
        if member is None:
            self.session.add(
                TeamMember(
                    team_id=team.id, username=username, team_role=LEAD if lead else MEMBER, added_at=self.rt.clock.now()
                )
            )
        else:
            member.team_role = LEAD if lead else MEMBER
        self.audit.record(
            None, actor, "TEAM_MEMBER_SET", None, {"team": team_code, "user": username, "lead": lead}, None
        )
        return team

    def team_view(self, t: Team) -> TeamView:
        members = list(
            self.session.execute(
                select(TeamMember.username, TeamMember.team_role)
                .where(TeamMember.team_id == t.id)
                .order_by(TeamMember.username)
            )
        )
        return TeamView(
            id=t.id, code=t.code, name=t.name, handles_role=t.handles_role,
            members=[m[0] for m in members], leads=[m[0] for m in members if m[1] == LEAD],
        )  # fmt: skip

    def team_code(self, team_id: uuid.UUID | None) -> str | None:
        if team_id is None:
            return None
        return self.session.scalar(select(Team.code).where(Team.id == team_id))

    # ---- history ----

    def record(
        self,
        c: CaseRecord,
        previous_owner: str | None,
        previous_team: uuid.UUID | None,
        basis: str,
        actor: Actor,
        reason: str | None = None,
        external_party: str | None = None,
    ) -> None:
        """Writes one history row for the case's current owner and team, naming what they changed from."""
        self.session.add(
            OwnershipHistory(
                id=uuid.uuid4(), case_id=c.id, from_owner_id=previous_owner, to_owner_id=c.owner_id,
                from_team_id=previous_team, to_team_id=c.owner_team_id, basis=basis, external_party=external_party,
                reason=reason, actor_id=actor.id, occurred_at=self.rt.clock.now(),
            )
        )  # fmt: skip

    def history(self, case_id: uuid.UUID, page: int, size: int, actor: Actor) -> PageResponse[OwnershipView]:
        c = self.session.get(CaseRecord, case_id)
        if c is None or not can_read(self.session, self.rt, c, actor):
            raise ApiError.not_found("Case")
        stmt = (
            select(OwnershipHistory)
            .where(OwnershipHistory.case_id == case_id)
            .order_by(OwnershipHistory.occurred_at, OwnershipHistory.id)
        )
        return paginate_query(self.session, stmt, page, size, self._history_view)

    def _history_view(self, h: OwnershipHistory) -> OwnershipView:
        return OwnershipView(
            id=h.id, case_id=h.case_id, from_owner_id=h.from_owner_id, to_owner_id=h.to_owner_id,
            from_team=self.team_code(h.from_team_id), to_team=self.team_code(h.to_team_id), basis=h.basis,
            external_party=h.external_party, reason=h.reason, actor_id=h.actor_id, occurred_at=h.occurred_at,
        )  # fmt: skip

    # ---- load and escalation ----

    def open_load(self, username: str) -> int:
        return (
            self.session.scalar(
                select(func.count())
                .select_from(CaseRecord)
                .where(CaseRecord.owner_id == username, CaseRecord.closure_status == CASE_OPEN)
            )
            or 0
        )

    def escalation_assignee(self, c: CaseRecord, step: EscalationStep) -> tuple[str | None, str]:
        """Who an escalation step goes to, and a readable destination. Falls back to an admin if nobody fits."""
        username: str | None = None
        label = step.destination_type
        if step.destination_type == "TEAM_LEAD" and c.owner_team_id is not None:
            username = self.lead_of(c.owner_team_id)
            label = f"team lead of {self.team_code(c.owner_team_id)}"
        elif step.destination_type == "TEAM" and step.destination_ref:
            team = self.session.scalar(select(Team).where(Team.code == step.destination_ref))
            if team is not None:
                username = self.lead_of(team.id) or next(iter(sorted(self.member_usernames(team.id))), None)
                label = f"team {step.destination_ref}"
        elif step.destination_type == "ROLE" and step.destination_ref:
            role = Role(step.destination_ref)
            holders = sorted(u.username for u in self.directory.with_role(role))
            username = holders[0] if holders else None
            label = f"role {role}"
        elif step.destination_type == "OWNER":
            username = c.owner_id
            label = "owner"
        if username is None:
            admins = sorted(u.username for u in self.directory.with_role(Role.ADMIN))
            username = admins[0] if admins else None
            label = f"{label} (fallback: administrator)"
        return username, label

import uuid

from sqlalchemy import ColumnElement, and_, exists, false, or_, select
from sqlalchemy.orm import Session

from jeevora.domain.actor import SYSTEM_ID, Actor
from jeevora.domain.enums import TaskStatus
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import ORG_WIDE_ROLES
from jeevora.infrastructure.models import CaseRecord, TaskItem, TeamMember
from jeevora.runtime import Runtime


def _org_wide(actor: Actor) -> bool:
    return actor.id == SYSTEM_ID or actor.has_any(*ORG_WIDE_ROLES)


def team_ids(session: Session, username: str) -> set[uuid.UUID]:
    return set(session.scalars(select(TeamMember.team_id).where(TeamMember.username == username)))


def can_write(session: Session, rt: Runtime, c: CaseRecord, actor: Actor) -> bool:
    """Team scoping for changes. Administrators, auditors, integrations and the system act for the whole organisation.

    Staff may change a case that is theirs (owner), has no responsible team, belongs to a team they are in, or has an
    open task assigned to them (an escalation or follow-up). With scoping off this is always true.
    """
    if rt.settings.team_scoping == "off" or _org_wide(actor):
        return True
    if c.owner_id == actor.id or c.owner_team_id is None or c.owner_team_id in team_ids(session, actor.id):
        return True
    assigned = session.scalar(
        select(
            exists().where(
                TaskItem.case_id == c.id, TaskItem.assigned_owner_id == actor.id, TaskItem.status == TaskStatus.OPEN
            )
        )
    )
    return bool(assigned)


def require_write(session: Session, rt: Runtime, c: CaseRecord, actor: Actor) -> None:
    if not can_write(session, rt, c, actor):
        raise ApiError.forbidden("The case belongs to another team")


def read_condition(session: Session, rt: Runtime, actor: Actor) -> ColumnElement[bool] | None:
    """A SQL condition limiting case reads to the actor's teams, or None when reads are not team-scoped."""
    if rt.settings.team_scoping != "read_write" or _org_wide(actor):
        return None
    mine = team_ids(session, actor.id)
    conditions = [CaseRecord.owner_team_id.is_(None), CaseRecord.owner_id == actor.id]
    if mine:
        conditions.append(CaseRecord.owner_team_id.in_(mine))
    return or_(*conditions) if conditions else and_(false())


def can_read(session: Session, rt: Runtime, c: CaseRecord, actor: Actor) -> bool:
    if rt.settings.team_scoping != "read_write" or _org_wide(actor):
        return True
    return c.owner_id == actor.id or c.owner_team_id is None or c.owner_team_id in team_ids(session, actor.id)

import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from jeevora.application.audit import write_standalone
from jeevora.application.pagination import clamp
from jeevora.application.views import ShadowActionView, ShadowReport
from jeevora.domain.actor import Actor
from jeevora.domain.enums import ShadowKind
from jeevora.domain.permissions import Permission
from jeevora.infrastructure.models import ShadowAction
from jeevora.infrastructure.tenancy import scope_session
from jeevora.runtime import Runtime


def shadow_view(a: ShadowAction) -> ShadowActionView:
    return ShadowActionView(
        id=a.id,
        case_id=a.case_id,
        kind=a.kind,
        description=a.description,
        details=a.details or {},
        created_at=a.created_at,
    )


class ShadowService:
    """Records what shadow mode did not do ("would have ..."), once per case, kind and situation.

    The records are the pilot's evidence: what Jeevora would have sent, assigned or escalated, to compare with what
    people did, before anything is switched to active.
    """

    def __init__(self, session: Session, rt: Runtime) -> None:
        self.session = session
        self.rt = rt

    def record(
        self,
        case_id: uuid.UUID | None,
        kind: ShadowKind,
        description: str,
        dedupe_key: str,
        actor: Actor,
        details: Mapping[str, Any] | None = None,
    ) -> bool:
        """Adds the row to the current transaction. False means it was already recorded for this situation."""
        if self.session.scalar(select(ShadowAction.id).where(ShadowAction.dedupe_key == dedupe_key)) is not None:
            return False
        self.session.add(
            ShadowAction(
                id=uuid.uuid4(), org_id=actor.org_id, case_id=case_id, kind=kind, description=description[:500],
                details=dict(details or {}), dedupe_key=dedupe_key[:160], created_by=actor.id,
                created_at=self.rt.clock.now(),
            )
        )  # fmt: skip
        return True

    def record_standalone(
        self,
        case_id: uuid.UUID | None,
        kind: ShadowKind,
        description: str,
        dedupe_key: str,
        actor: Actor,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        """Commits on its own, for a refused request whose transaction rolls back."""
        with scope_session(self.rt.session_factory(), actor.org_id) as own:
            ShadowService(own, self.rt).record(case_id, kind, description, dedupe_key, actor, details)
            own.commit()
        write_standalone(self.rt, case_id, actor.id, "SHADOW_SUPPRESSED", description, actor.org_id)

    def report(self, page: int, size: int, actor: Actor, shadow_on: bool) -> ShadowReport:
        actor.authorize(Permission.MANAGE_FEATURES)
        page, size = clamp(page, size)
        counts = {
            str(kind): int(n)
            for kind, n in self.session.execute(select(ShadowAction.kind, func.count()).group_by(ShadowAction.kind))
        }
        rows = self.session.scalars(
            select(ShadowAction)
            .order_by(ShadowAction.created_at.desc(), ShadowAction.id)
            .limit(size)
            .offset(page * size)
        )
        return ShadowReport(
            shadow_mode=shadow_on,
            counts=counts,
            items=[shadow_view(a) for a in rows],
            page=page,
            size=size,
            total=sum(counts.values()),
        )

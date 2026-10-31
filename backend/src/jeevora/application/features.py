import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from jeevora.application.audit import AuditService
from jeevora.application.views import FeatureFlagView
from jeevora.domain.actor import Actor
from jeevora.domain.enums import FeatureFlag
from jeevora.domain.errors import ApiError
from jeevora.domain.permissions import Permission
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.models import FeatureFlagSetting
from jeevora.runtime import Runtime

_CACHE_KEY = "feature_flags"

DESCRIPTIONS: dict[FeatureFlag, str] = {
    FeatureFlag.AI_ASSISTANCE: "AI summaries and drafts. Off: the deterministic template is used.",
    FeatureFlag.OUTBOUND_SENDS: "Sending approved notifications. Off: they wait in the outbox and nothing is sent.",
    FeatureFlag.INTEGRATION_RESULT_FEED: "Case intake by the result-feed identity. Off: it is refused.",
    FeatureFlag.INTEGRATION_REFERRAL_FEED: "Referral and appointment events from integrations. Off: they are refused.",
    FeatureFlag.SHADOW_MODE: "Observe only. Detection runs; sends, assignments and escalations are recorded, not done.",
}


class FeatureFlags:
    """Per-organisation switches read on every use, so a change applies on the next request (and the next worker tick).

    The value is the organisation's override if it has one, otherwise the default. `AI_ASSISTANCE` is additionally
    gated by `JEEVORA_AI_ENABLED`: a deployment that turns AI off cannot have it turned on from the admin screen.
    The per-session cache is dropped whenever a flag is set.
    """

    def __init__(self, session: Session, rt: Runtime) -> None:
        self.session = session
        self.rt = rt

    @property
    def _org_id(self) -> uuid.UUID:
        org = self.session.info.get("org_id")
        return org if org is not None else DEFAULT_ORG_ID

    def _defaults(self) -> dict[FeatureFlag, bool]:
        return {
            FeatureFlag.AI_ASSISTANCE: True,
            FeatureFlag.OUTBOUND_SENDS: True,
            FeatureFlag.INTEGRATION_RESULT_FEED: True,
            FeatureFlag.INTEGRATION_REFERRAL_FEED: True,
            FeatureFlag.SHADOW_MODE: False,
        }

    def _overrides(self) -> dict[FeatureFlag, FeatureFlagSetting]:
        cache: dict[FeatureFlag, FeatureFlagSetting] | None = self.session.info.get(_CACHE_KEY)
        if cache is None:
            cache = {r.flag: r for r in self.session.scalars(select(FeatureFlagSetting))}
            self.session.info[_CACHE_KEY] = cache
        return cache

    def enabled(self, flag: FeatureFlag) -> bool:
        if flag == FeatureFlag.AI_ASSISTANCE and not self.rt.settings.ai_enabled:
            return False
        row = self._overrides().get(flag)
        return row.enabled if row is not None else self._defaults()[flag]

    @property
    def shadow(self) -> bool:
        return self.enabled(FeatureFlag.SHADOW_MODE)

    def require(self, flag: FeatureFlag, what: str) -> None:
        """For integration entry points: a switched-off feed answers 503 so the sender retries later."""
        if not self.enabled(flag):
            raise ApiError(503, "FEATURE_DISABLED", f"{what} is switched off for this organisation")

    def listing(self, actor: Actor) -> list[FeatureFlagView]:
        actor.authorize(Permission.MANAGE_FEATURES)
        overrides = self._overrides()
        defaults = self._defaults()
        out: list[FeatureFlagView] = []
        for flag in FeatureFlag:
            row = overrides.get(flag)
            out.append(
                FeatureFlagView(
                    flag=flag,
                    description=DESCRIPTIONS[flag],
                    enabled=self.enabled(flag),
                    default=defaults[flag],
                    overridden=row is not None,
                    locked_by_configuration=flag == FeatureFlag.AI_ASSISTANCE and not self.rt.settings.ai_enabled,
                    reason=row.reason if row else None,
                    updated_by=row.updated_by if row else None,
                    updated_at=row.updated_at if row else None,
                )
            )
        return out

    def set(self, flag: FeatureFlag, enabled: bool, reason: str, actor: Actor) -> FeatureFlagView:
        """Audited toggle. Takes effect for the next request; nothing already in flight is cancelled."""
        actor.authorize(Permission.MANAGE_FEATURES)
        now: datetime = self.rt.clock.now()
        row = self.session.scalar(select(FeatureFlagSetting).where(FeatureFlagSetting.flag == flag))
        before = {"flag": flag, "enabled": self.enabled(flag)}
        if row is None:
            row = FeatureFlagSetting(
                id=uuid.uuid4(), org_id=actor.org_id, flag=flag, enabled=enabled, reason=reason,
                updated_by=actor.id, updated_at=now,
            )  # fmt: skip
            self.session.add(row)
        else:
            row.enabled, row.reason, row.updated_by, row.updated_at = enabled, reason, actor.id, now
        self.session.flush()
        self.session.info.pop(_CACHE_KEY, None)
        AuditService(self.session, self.rt).record(
            None, actor, "FEATURE_FLAG_CHANGED", before, {"flag": flag, "enabled": self.enabled(flag)}, reason
        )
        return next(v for v in self.listing(actor) if v.flag == flag)

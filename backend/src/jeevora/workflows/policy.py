from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import timedelta

from jeevora.domain.enums import CaseStatus as S
from jeevora.domain.enums import EvidenceType, Pathway, Role

BASELINE = "ALL"  # evidence rules with this pathway apply to every pathway


@dataclass(frozen=True)
class StageRule:
    status: S
    owner_role: Role | None
    next_action_type: str | None
    sla_hours: int | None
    auto_next: S | None
    auto_reason: str | None
    terminal: bool


@dataclass(frozen=True)
class EscalationStep:
    """One rung of a stage's ladder: once the next action is `after_hours` overdue, escalate to the destination."""

    level: int
    after_hours: int
    destination_type: str  # TEAM_LEAD, TEAM, ROLE or OWNER
    destination_ref: str | None


class WorkflowPolicy:
    """Deterministic rules of one published workflow definition version.

    Allowed transitions, automatic pass-through steps, next-action types, SLAs, owning roles and required closure
    evidence all come from the stored definition rows (or an equivalent snapshot in tests); no model output is
    consulted. A case is judged by the version it started under, so a later published version never changes it.
    """

    def __init__(
        self,
        code: str,
        version: int,
        stages: Iterable[StageRule],
        transitions: Iterable[tuple[S, S]],
        evidence: Iterable[tuple[str, EvidenceType]],
        sla_overrides: Mapping[str, int] | None = None,
        definition_id: object | None = None,
        ladders: Mapping[S, list[EscalationStep]] | None = None,
    ) -> None:
        self._ladders = {k: sorted(v, key=lambda step: step.level) for k, v in (ladders or {}).items()}
        self._code = code
        self._version = version
        self._definition_id = definition_id
        self._stages: dict[S, StageRule] = {s.status: s for s in stages}
        edges: dict[S, set[S]] = {}
        for frm, to in transitions:
            edges.setdefault(frm, set()).add(to)
        self._edges = {k: frozenset(v) for k, v in edges.items()}
        grouped: dict[str, list[EvidenceType]] = {}
        for pathway, evidence_type in evidence:
            grouped.setdefault(pathway, []).append(evidence_type)
        self._evidence = {k: tuple(v) for k, v in grouped.items()}
        self._sla_overrides = {S(k.upper().replace("-", "_")): v for k, v in (sla_overrides or {}).items()}

    @classmethod
    def from_rows(
        cls,
        code: str,
        version: int,
        stages: Iterable[tuple[str, str | None, str | None, int | None, str | None, str | None, bool]],
        transitions: Iterable[tuple[str, str]],
        evidence: Iterable[tuple[str, str]],
        sla_overrides: Mapping[str, int] | None = None,
        definition_id: object | None = None,
        escalation: Iterable[tuple[str, int, int, str, str | None]] = (),
    ) -> "WorkflowPolicy":
        """Builds a policy from rows: (status, owner_role, next_action, sla_hours, auto_next, reason, terminal)."""
        ladders: dict[S, list[EscalationStep]] = {}
        for status, level, hours, dest, ref in escalation:
            ladders.setdefault(S(status), []).append(EscalationStep(level, hours, dest, ref))
        return cls(
            code,
            version,
            [
                StageRule(
                    S(status), Role(role) if role else None, action, hours, S(nxt) if nxt else None, reason, terminal
                )
                for status, role, action, hours, nxt, reason, terminal in stages
            ],
            [(S(f), S(t)) for f, t in transitions],
            [(p, EvidenceType(e)) for p, e in evidence],
            sla_overrides,
            definition_id,
            ladders,
        )

    @property
    def definition_id(self) -> object | None:
        return self._definition_id

    @property
    def definition_code(self) -> str:
        return self._code

    @property
    def definition_version(self) -> int:
        return self._version

    @property
    def version(self) -> str:
        return f"{self._code}-v{self._version}"

    def has_state(self, status: S) -> bool:
        return status in self._stages

    def allowed(self, frm: S, to: S) -> bool:
        return to in self._edges.get(frm, frozenset())

    def successors(self, frm: S) -> frozenset[S]:
        return self._edges.get(frm, frozenset())

    def auto_next(self, status: S) -> S | None:
        stage = self._stages.get(status)
        return stage.auto_next if stage else None

    def auto_reason(self, status: S) -> str:
        stage = self._stages.get(status)
        return (stage.auto_reason if stage else None) or "Automatic pass-through step"

    def next_action_type(self, status: S) -> str | None:
        stage = self._stages.get(status)
        return stage.next_action_type if stage else None

    def owner_role(self, status: S) -> Role | None:
        stage = self._stages.get(status)
        return stage.owner_role if stage else None

    def sla(self, status: S, org_override_hours: int | None = None) -> timedelta | None:
        """Service level for a stage: organisation override, then the deployment setting, then the stage default."""
        stage = self._stages.get(status)
        default = stage.sla_hours if stage else None
        hours = org_override_hours if org_override_hours is not None else self._sla_overrides.get(status, default)
        return None if hours is None else timedelta(hours=hours)

    def escalation_ladder(self, status: S) -> list[EscalationStep]:
        return list(self._ladders.get(status, ()))

    def required_evidence(self, pathway: Pathway | None) -> list[EvidenceType]:
        required = list(self._evidence.get(BASELINE, ()))
        if pathway is not None:
            required += [e for e in self._evidence.get(pathway.value, ()) if e not in required]
        return required

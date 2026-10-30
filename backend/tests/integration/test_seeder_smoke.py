import pytest
from sqlalchemy import select

from jeevora.application.services import Services
from jeevora.domain.enums import CaseStatus as S
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.migrate import upgrade_schema
from jeevora.infrastructure.models import CaseRecord
from jeevora.infrastructure.tenancy import scope_session
from jeevora.runtime import Runtime, build_runtime
from jeevora.seed import SyntheticDataSeeder
from tests.conftest import make_settings


@pytest.fixture
def seeded(tmp_path) -> Runtime:  # type: ignore[no-untyped-def]
    rt = build_runtime(make_settings(tmp_path))
    upgrade_schema(rt.engine)
    assert SyntheticDataSeeder(rt).run() == 22
    yield rt  # type: ignore[misc]
    rt.engine.dispose()


def _by_patient(rt: Runtime) -> dict[str, CaseRecord]:
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as s:
        return {c.synthetic_patient_id: c for c in s.scalars(select(CaseRecord))}


def test_seeded_scenarios_cover_every_exception_path(seeded: Runtime) -> None:
    cases = _by_patient(seeded)
    assert len(cases) == 22 and all(p.startswith("SYN-") for p in cases)
    expected = {
        "SYN-1002": S.NOTIFICATION_PENDING,
        "SYN-1003": S.NOTIFICATION_FAILED,
        "SYN-1004": S.OPEN_ACTION_REQUIRED,
        "SYN-1005": S.CLINICAL_REVIEW_PENDING,
        "SYN-1006": S.ACTION_DEFINED,
        "SYN-1007": S.REFERRAL_SENT,
        "SYN-1008": S.OPEN_ACTION_REQUIRED,
        "SYN-1009": S.ALTERNATIVE_PROVIDER_REQUIRED,
        "SYN-1010": S.APPOINTMENT_PENDING,
        "SYN-1011": S.CLOSURE_REVIEW_PENDING,
        "SYN-1012": S.CLOSURE_REVIEW_PENDING,
        "SYN-1013": S.CONFIRMATION_PENDING,
        "SYN-1014": S.CLOSED,
        "SYN-1015": S.APPOINTMENT_MISSED,
        "SYN-1016": S.CLINICAL_REVIEW_PENDING,
        "SYN-1017": S.NOTIFICATION_PENDING,
        "SYN-1018": S.OPEN_ACTION_REQUIRED,
        "SYN-1019": S.CONSULTATION_PENDING,
        "SYN-1020": S.CONFIRMATORY_TEST_PENDING,
        "SYN-1021": S.REFERRAL_INFO_REQUESTED,
        "SYN-1022": S.CLOSED,
    }
    for patient, status in expected.items():
        assert cases[patient].status == status, patient
    assert cases["SYN-1001"].owner_id is None


def test_seeding_is_idempotent(seeded: Runtime) -> None:
    assert SyntheticDataSeeder(seeded).run() == 0


def test_analytics_are_labelled_synthetic_and_consistent(seeded: Runtime) -> None:
    with scope_session(seeded.session_factory(), DEFAULT_ORG_ID) as s:
        summary = Services(s, seeded).analytics.summary()
    assert summary.synthetic is True
    assert summary.total_cases == 22 and summary.closed_cases == 2 and summary.closed_with_override == 1
    assert summary.unassigned >= 1 and summary.overdue >= 1
    assert summary.referrals.sent >= 10
    assert {"notificationSent", "acknowledged", "closed"} <= set(summary.median_hours_from_result)

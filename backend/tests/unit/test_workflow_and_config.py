import pytest

from jeevora.config import ConfigurationError, Settings
from jeevora.domain.enums import CaseStatus as S
from jeevora.domain.enums import EvidenceType, Pathway
from tests.support.policies import policy_from_seed
from tests.support.production import production_settings

VERSIONS = pytest.mark.parametrize("version", [1, 2])


@VERSIONS
def test_closed_is_terminal(version: int) -> None:
    policy = policy_from_seed(version)
    assert not any(policy.allowed(S.CLOSED, s) for s in S)


@VERSIONS
def test_closure_only_reachable_from_closure_review(version: int) -> None:
    policy = policy_from_seed(version)
    for s in S:
        assert policy.allowed(s, S.CLOSED) == (s == S.CLOSURE_REVIEW_PENDING)


@VERSIONS
def test_cannot_skip_clinical_review_or_referral(version: int) -> None:
    policy = policy_from_seed(version)
    assert not policy.allowed(S.ACKNOWLEDGED, S.ACTION_DEFINED)
    assert not policy.allowed(S.ACTION_DEFINED, S.CLOSURE_REVIEW_PENDING)
    assert not policy.allowed(S.REFERRAL_SENT, S.CLOSED)


@VERSIONS
def test_every_open_status_has_a_next_action_and_sla(version: int) -> None:
    policy = policy_from_seed(version)
    for s in S:
        if not policy.has_state(s):
            continue
        pass_through = policy.auto_next(s) is not None
        if not pass_through and s not in (S.CLOSED, S.RESULT_RECEIVED):
            assert policy.next_action_type(s) is not None, s
            assert policy.sla(s) is not None, s


@VERSIONS
def test_every_state_is_reachable_and_every_open_state_can_progress(version: int) -> None:
    policy = policy_from_seed(version)
    states = [s for s in S if policy.has_state(s)]
    reachable = {S.RESULT_RECEIVED}
    frontier = [S.RESULT_RECEIVED]
    while frontier:
        for nxt in policy.successors(frontier.pop()):
            if nxt not in reachable:
                reachable.add(nxt)
                frontier.append(nxt)
    assert reachable == set(states)
    assert all(policy.successors(s) for s in states if s != S.CLOSED)


def test_version_1_rejection_and_stall_escalate_to_an_exception() -> None:
    policy = policy_from_seed(1)
    assert policy.auto_next(S.REFERRAL_REJECTED) == S.OPEN_ACTION_REQUIRED
    assert policy.auto_next(S.REFERRAL_STALLED) == S.OPEN_ACTION_REQUIRED


def test_version_2_adds_the_missing_journey_steps() -> None:
    v1, v2 = policy_from_seed(1), policy_from_seed(2)
    new_states = {
        S.CONFIRMATORY_TEST_PENDING, S.CONSULTATION_PENDING, S.CONSULTATION_COMPLETED, S.REFERRAL_PREPARED,
        S.REFERRAL_INFO_REQUESTED, S.ALTERNATIVE_PROVIDER_REQUIRED, S.APPOINTMENT_MISSED, S.CARE_DECISION_PENDING,
    }  # fmt: skip
    assert not any(v1.has_state(s) for s in new_states)
    assert all(v2.has_state(s) for s in new_states)
    assert v2.allowed(S.CLINICAL_REVIEW_PENDING, S.CONFIRMATORY_TEST_PENDING)
    assert v2.allowed(S.CLINICAL_REVIEW_PENDING, S.CONSULTATION_PENDING)
    assert v2.auto_next(S.CONSULTATION_COMPLETED) == S.CLINICAL_REVIEW_PENDING


def test_version_2_rejected_referral_needs_an_alternative_provider_with_an_owner() -> None:
    policy = policy_from_seed(2)
    assert policy.auto_next(S.REFERRAL_REJECTED) == S.ALTERNATIVE_PROVIDER_REQUIRED
    assert policy.owner_role(S.ALTERNATIVE_PROVIDER_REQUIRED) is not None
    assert policy.auto_next(S.REFERRAL_STALLED) == S.OPEN_ACTION_REQUIRED


def test_version_2_attendance_alone_never_leads_to_closure() -> None:
    policy = policy_from_seed(2)
    assert policy.auto_next(S.APPOINTMENT_COMPLETED) == S.CARE_DECISION_PENDING
    assert not policy.allowed(S.APPOINTMENT_COMPLETED, S.CLOSURE_REVIEW_PENDING)
    assert EvidenceType.CARE_DECISION_DOCUMENTED in policy.required_evidence(Pathway.REFERRAL)
    assert EvidenceType.CARE_DECISION_DOCUMENTED not in policy_from_seed(1).required_evidence(Pathway.REFERRAL)


def test_missed_appointment_can_be_rebooked_or_escalated() -> None:
    policy = policy_from_seed(2)
    assert policy.allowed(S.APPOINTMENT_PENDING, S.APPOINTMENT_MISSED)
    assert policy.allowed(S.APPOINTMENT_MISSED, S.APPOINTMENT_PENDING)
    assert policy.allowed(S.APPOINTMENT_MISSED, S.OPEN_ACTION_REQUIRED)


def test_sla_override_is_applied() -> None:
    policy = policy_from_seed(2, {"notification_pending": 12})
    assert policy.sla(S.NOTIFICATION_PENDING).total_seconds() == 12 * 3600  # type: ignore[union-attr]
    assert policy.sla(S.NOTIFICATION_PENDING, org_override_hours=6).total_seconds() == 6 * 3600  # type: ignore[union-attr]


def test_valid_production_configuration_is_accepted() -> None:
    production_settings().validate_for_environment()


@pytest.mark.parametrize(
    "override",
    [
        {"auth_mode": "demo"},
        {"oidc_client_id": None},
        {"database_url": "sqlite:///./x.db"},
        {"seed_enabled": True},
        {"auto_migrate": True},
        {"trusted_hosts": []},
        {"cors_allowed_origins": ["*"]},
        {"cors_allowed_origins": ["http://app.example.org"]},
    ],
)
def test_unsafe_production_configuration_is_refused(override: dict[str, object]) -> None:
    with pytest.raises(ConfigurationError):
        production_settings(**override).validate_for_environment()


def test_oidc_requires_issuer_and_asymmetric_algorithms() -> None:
    with pytest.raises(ConfigurationError):
        Settings(_env_file=None, auth_mode="oidc").validate_for_environment()
    with pytest.raises(ConfigurationError):
        production_settings(oidc_algorithms=["HS256"]).validate_for_environment()


def test_docs_and_log_format_defaults_follow_the_environment() -> None:
    assert Settings(_env_file=None).docs_on
    prod = production_settings()
    assert not prod.docs_on
    assert prod.effective_log_format == "json"

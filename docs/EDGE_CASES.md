# Synthetic edge-case catalogue

The fictional cases created by `backend/src/jeevora/seed.py` (all identifiers are synthetic, `SYN-...`). The pitch's
Phase 1 test cases and the delivery document's synthetic-data list each map to a seeded case or to a named test.
`backend/tests/integration/test_edge_case_catalogue.py` fails if this table and the seeder disagree, and checks the
state each case should be in.

| Case | Situation | State after seeding | Pitch or delivery-document case |
|---|---|---|---|
| SYN-1001 | New result, nobody owns it | NOTIFICATION_PENDING, no owner or team, raised as unassigned | Unassigned ownership |
| SYN-1002 | Waiting for a notification draft | NOTIFICATION_PENDING | Happy path start |
| SYN-1003 | Approved notification failed to deliver | NOTIFICATION_FAILED | Failed communication |
| SYN-1004 | Notified, acknowledgement overdue | OPEN_ACTION_REQUIRED | Missing acknowledgement |
| SYN-1005 | Acknowledged, waiting for clinical review | CLINICAL_REVIEW_PENDING | Happy path |
| SYN-1006 | Clinician chose referral, none created | ACTION_DEFINED | Happy path |
| SYN-1007 | Referral sent, within its service level | REFERRAL_SENT | Referral sent is not care completed |
| SYN-1008 | Referral sent long ago, no response | OPEN_ACTION_REQUIRED (stalled) | Stalled referral |
| SYN-1009 | Referral rejected | ALTERNATIVE_PROVIDER_REQUIRED, named owner | Rejected referral |
| SYN-1010 | Referral accepted, appointment booked, nothing after | APPOINTMENT_PENDING | Unknown appointment outcome |
| SYN-1011 | Attended and care decision recorded, outcome missing | CLOSURE_REVIEW_PENDING, closure blocked | Missing closure evidence |
| SYN-1012 | Fully evidenced; a coordinator's close attempt was refused | CLOSURE_REVIEW_PENDING | Unauthorised closure attempt |
| SYN-1013 | Confirmation pathway, waiting for the patient | CONFIRMATION_PENDING | Happy path (second pathway) |
| SYN-1014 | Confirmation pathway, fully evidenced and closed | CLOSED | Evidence-based closure |
| SYN-1015 | Appointment missed, rebooking required | APPOINTMENT_MISSED, open follow-up task | Missed appointment |
| SYN-1016 | Started under workflow v1 while v2 is current | CLINICAL_REVIEW_PENDING, `pathway-a-v1` | Workflow rule change |
| SYN-1017 | The same source event delivered twice | One case | Duplicate result |
| SYN-1018 | Acceptance arrived after the referral had stalled | OPEN_ACTION_REQUIRED, late event recorded | Late event |
| SYN-1019 | Consultation requested | CONSULTATION_PENDING | Consultation tracking |
| SYN-1020 | Confirmatory test ordered | CONFIRMATORY_TEST_PENDING | Confirmatory testing |
| SYN-1021 | Receiving provider asked for more information | REFERRAL_INFO_REQUESTED | Additional information requested |
| SYN-1022 | Outcome never arrived; closed on an approved override | CLOSED, `CLOSED_WITH_OVERRIDE` | Authorised override closure |

Covered by tests instead of seed data: an unsupported AI statement is removed from the output
(`tests/integration/test_ai_orchestration.py`); concurrent and stale updates (`tests/end_to_end/test_lifecycle_api.py`);
alternative provider and attempt-cap escalation (`tests/end_to_end/test_journey_v2.py`).

export type CaseStatus =
  | 'RESULT_RECEIVED' | 'NOTIFICATION_PENDING' | 'NOTIFICATION_SENT' | 'NOTIFICATION_FAILED'
  | 'ACKNOWLEDGEMENT_PENDING' | 'ACKNOWLEDGED' | 'CLINICAL_REVIEW_PENDING' | 'ACTION_DEFINED'
  | 'CONFIRMATION_PENDING' | 'REFERRAL_SENT' | 'REFERRAL_ACCEPTED' | 'REFERRAL_REJECTED'
  | 'REFERRAL_STALLED' | 'APPOINTMENT_PENDING' | 'APPOINTMENT_COMPLETED' | 'FOLLOW_UP_REQUIRED'
  | 'OPEN_ACTION_REQUIRED' | 'CLOSURE_REVIEW_PENDING' | 'CLOSED'
  | 'CONFIRMATORY_TEST_PENDING' | 'CONSULTATION_PENDING' | 'CONSULTATION_COMPLETED' | 'REFERRAL_PREPARED'
  | 'REFERRAL_INFO_REQUESTED' | 'ALTERNATIVE_PROVIDER_REQUIRED' | 'APPOINTMENT_MISSED' | 'CARE_DECISION_PENDING';

export type CareDecision = 'TREATMENT_PLAN' | 'SURVEILLANCE_PLAN' | 'NO_FURTHER_ACTION';
export type ConsultationKind = 'PATIENT_TO_CLINICIAN' | 'CLINICIAN_TO_CLINICIAN';
export type AppointmentStatus = 'NONE' | 'BOOKED' | 'CONFIRMED' | 'ATTENDED' | 'MISSED' | 'CANCELLED' | 'RESCHEDULED';

export type Pathway = 'REFERRAL' | 'CONFIRMATION';
export type Role = 'COORDINATOR' | 'CLINICIAN' | 'ADMIN' | 'AUDITOR' | 'INTEGRATION';
export type Queue =
  | 'OPEN' | 'UNASSIGNED' | 'OVERDUE' | 'EXCEPTION' | 'ALL'
  | 'DUE_SOON' | 'APPOINTMENT_MISSED' | 'HUMAN_REVIEW' | 'BLOCKED_FROM_CLOSURE' | 'INTEGRATION_FAILURE'
  | 'ESCALATED' | 'OUTREACH';

export interface CaseFilters {
  team?: string;
  receivedFrom?: string;
  receivedTo?: string;
  q?: string;
  sort?: 'due' | 'priority';
}

export interface OperationsStatus {
  healthy: boolean;
  workers: { workerId: string; lastBeatAt: string; secondsSinceBeat: number; stale: boolean; loops: number }[];
  outboxCounts: Record<string, number>;
  oldestPendingAgeSeconds?: number;
  deadLetters: number;
  problems: string[];
}

export interface Team { id: string; code: string; name: string; handlesRole?: string; members: string[]; leads: string[] }

export interface Me { username: string; roles: Role[] }
export interface DemoUser { username: string; displayName: string; roles: Role[] }

export interface CaseView {
  id: string;
  syntheticPatientId: string;
  sourceSystem: string;
  resultCategory: string;
  status: CaseStatus;
  ownerId?: string;
  ownerTeam?: string;
  escalationLevel: number;
  nextActionType?: string;
  nextActionDueAt?: string;
  overdue: boolean;
  pathway?: Pathway;
  exceptionReason?: string;
  closureStatus: string;
  closureOutcome?: string;
  flagReasons: string[];
  availableActions: string[];
  version: number;
  receivedAt: string;
  updatedAt: string;
}

export interface Page<T> { items: T[]; page: number; size: number; total: number }

export interface EventView {
  id: string;
  eventType: string;
  eventTimestamp: string;
  actorId?: string;
  source?: string;
  details: Record<string, unknown>;
  correlationId?: string;
}

export interface EvidenceView { id: string; type: string; reference: string; recordedBy: string; recordedAt: string }

export interface ReferralView {
  id: string;
  sendingProviderId: string;
  receivingProviderId: string;
  sentAt: string;
  acceptanceStatus: 'PENDING' | 'ACCEPTED' | 'REJECTED';
  acceptedAt?: string;
  appointmentStatus: AppointmentStatus;
  outcomeStatus: 'PENDING' | 'RECEIVED';
  preparedAt?: string;
  receivedAt?: string;
  supersedesReferralId?: string;
}

export interface AppointmentView {
  id: string;
  caseId: string;
  referralId: string;
  attempt: number;
  scheduledAt?: string;
  status: AppointmentStatus;
}

export interface TaskView {
  id: string;
  taskType: 'FOLLOW_UP' | 'EXCEPTION';
  ruleId?: string;
  description: string;
  assignedOwnerId?: string;
  dueAt?: string;
  status: 'OPEN' | 'DONE' | 'CANCELLED';
}

export interface Fact { text: string; sourceEventId?: string }

export interface CommunicationView {
  id: string;
  caseId: string;
  channel: string;
  approvalStatus: 'DRAFT' | 'EDITED' | 'APPROVED' | 'REJECTED';
  approvedBy?: string;
  deliveryStatus: 'NOT_SENT' | 'QUEUED' | 'DELIVERED' | 'FAILED';
  draftText: string;
  aiGenerated: boolean;
  generatedBy?: string;
  supportingFacts: Fact[];
  missingInformation: string[];
  createdBy?: string;
  createdAt: string;
}

export interface ClosureCheck {
  eligible: boolean;
  requiredEvidence: string[];
  missingEvidence: string[];
  blockingReasons: string[];
  requiredApprovalRole: string;
  workflowVersion: string;
  overridePossible: boolean;
}

export interface ClosureRecord {
  id: string;
  outcome: string;
  evidencePresent: string[];
  waivedEvidence: string[];
  overrideReason?: string;
  closedBy: string;
  approvedBy?: string;
  workflowVersion?: string;
  closedAt: string;
  reopenedAt?: string;
  reopenedBy?: string;
  reopenReason?: string;
}

export interface OverrideRequest {
  id: string;
  caseId: string;
  requestedBy: string;
  reason: string;
  waivedEvidence: string[];
  status: 'PENDING' | 'APPROVED' | 'REJECTED' | 'USED';
  decidedBy?: string;
  createdAt: string;
}

export interface OwnershipEntry {
  id: string;
  fromOwnerId?: string;
  toOwnerId?: string;
  fromTeam?: string;
  toTeam?: string;
  basis: string;
  externalParty?: string;
  reason?: string;
  actorId?: string;
  occurredAt: string;
}

export interface ConsentView {
  id: string;
  syntheticPatientId: string;
  purpose: string;
  channel?: string;
  status: 'GRANTED' | 'WITHDRAWN';
  source: string;
  recordedBy: string;
  recordedAt: string;
}

export interface CaseDetail {
  caseView: CaseView;
  evidence: EvidenceView[];
  referrals: ReferralView[];
  appointments: AppointmentView[];
  tasks: TaskView[];
  communications: CommunicationView[];
  closure: ClosureCheck;
  closureHistory: ClosureRecord[];
  consents: ConsentView[];
  overrideRequests: OverrideRequest[];
}

export interface CloseResult { closed: boolean; check: ClosureCheck; caseView: CaseView }

export interface AiSummary {
  facts: Fact[];
  missingInformation: string[];
  generatedBy: string;
  fallback: boolean;
  validationWarnings: string[];
}

export interface AuditView {
  id: string;
  actorId?: string;
  action: string;
  occurredAt: string;
  reason?: string;
  correlationId?: string;
}

export interface Analytics {
  synthetic: boolean;
  note: string;
  totalCases: number;
  openCases: number;
  closedCases: number;
  closedWithOverride: number;
  overdue: number;
  unassigned: number;
  exceptions: number;
  byStatus: Record<string, number>;
  referrals: { sent: number; accepted: number; rejected: number; appointmentsAttended: number; outcomesReceived: number; acceptanceRate?: number };
  closureBlockedAttempts: number;
  medianHoursFromResult: Record<string, number>;
}

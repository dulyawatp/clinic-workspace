import type { CapabilityMap, RoleCode } from "./capability";

export const STAFF_ACTIONS = ["list", "create", "roles", "practitioner", "schedule", "activeSchedule"] as const;
export type StaffAction = (typeof STAFF_ACTIONS)[number];
export const STAFF_ROLE_MODES = ["generic", "reviewed"] as const;
export type StaffRoleMode = (typeof STAFF_ROLE_MODES)[number];

/**
 * Session shape shared with `GET /api/session`, plus explicitly negotiated
 * native bootstrap extensions.
 */
export interface SessionDTO {
  /** Missing mode is a legacy fixture session, never live. */
  mode?: "live" | "fixture";
  /** Opaque, non-secret server-session correlation; not a cookie or credential. */
  sessionEpoch: string;
  user: {
    id: string;
    displayName: string;
    roles: RoleCode[];
  };
  capabilities: CapabilityMap;
  /** Authorized ERPNext user default from selected native bootstrap only. */
  defaultCompany?: string;
  /** Native bootstrap only; assigned choices are not active roles. */
  eligibleWorkspaces?: RoleCode[];
  /** Native discovery for ordinary Reception registration and contact search. */
  patientContacts?: true;
  /** Set only by the native bootstrap mapper. */
  paymentSettlement?: "full_balance_v1";
  /** Advertised availability only. Each native endpoint rechecks authority. */
  staffActions?: readonly StaffAction[];
  staffRoleModes?: readonly StaffRoleMode[];
  /** Native discovery only; each catalogue request rechecks authority. */
  labCatalogueRead?: true;
  /** Native discovery only; each calendar request rechecks authority. */
  appointmentCalendar?: true;
}

export function isSelectedReception(session: SessionDTO | null | undefined): boolean {
  return session?.mode === "live" &&
    session.user.roles.length === 1 &&
    session.user.roles[0] === "REC" &&
    session.eligibleWorkspaces?.includes("REC") === true;
}

export function hasLabCatalogueRead(session: SessionDTO | null | undefined): boolean {
  return session?.labCatalogueRead === true &&
    session.mode === "live" &&
    session.user.roles.length === 1 &&
    session.eligibleWorkspaces?.includes(session.user.roles[0]!) === true;
}

const ROLE_CODES: ReadonlySet<string> = new Set([
  "REC",
  "DOC",
  "NUR",
  "PHA",
  "CAS",
  "MGR",
  "ADM",
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isRoleList(value: unknown): value is RoleCode[] {
  return (
    Array.isArray(value) &&
    value.every((role) => typeof role === "string" && ROLE_CODES.has(role))
  );
}

/**
 * Validate the shared session fields. Native extensions are mapped separately.
 */
export function isSessionDTO(value: unknown): value is Omit<SessionDTO, "defaultCompany" | "patientContacts" | "paymentSettlement" | "staffActions" | "staffRoleModes" | "labCatalogueRead" | "appointmentCalendar"> {
  if (!isRecord(value) || !isRecord(value.user)) {
    return false;
  }

  const user = value.user;
  return (
    (value.mode === undefined ||
      value.mode === "live" ||
      value.mode === "fixture") &&
    typeof value.sessionEpoch === "string" &&
    value.sessionEpoch.trim().length > 0 &&
    value.sessionEpoch.length <= 128 &&
    typeof user.id === "string" &&
    typeof user.displayName === "string" &&
    isRoleList(user.roles) &&
    isRecord(value.capabilities)
  );
}

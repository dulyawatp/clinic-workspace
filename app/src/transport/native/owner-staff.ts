import { z } from "zod";
import { isRoleCode, type RoleCode } from "../../domain/capability";
import type { AppError } from "../../domain/errors";
import { mapHttpError } from "../error-map";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { classifyNativeForbidden, nativeCsrfToken } from "./session";

export const OWNER_STAFF_PAGE_SIZE = 25;
export const OWNER_ROLE_ASSIGNMENT_CAPABILITY = "write.owner.staff.role_assignment";
export const SYSTEM_MANAGER_ROLE = "System Manager";
export const systemManagerMembership = z.object({ assigned: z.boolean() });
export type SystemManagerChange = { expected: boolean; desired: boolean };
export const CLINICAL_MASTER_MAINTAINER_ROLE = "Clinic Clinical Master Maintainer";
const clinicalMasterMaintainerMembership = z.object({ assigned: z.boolean() });
export const ACCOUNTING_SETUP_ROLE = "Clinic Accounting Setup";
const accountingSetupMembership = z.object({ assigned: z.boolean() });

export function isSystemManagerRole(name: string) {
  return name.trim().toLowerCase() === SYSTEM_MANAGER_ROLE.toLowerCase();
}

function isClinicalMasterMaintainerRole(name: string) {
  return name.trim().toLowerCase() === CLINICAL_MASTER_MAINTAINER_ROLE.toLowerCase();
}

function isAccountingSetupRole(name: string) {
  return name.trim().toLowerCase() === ACCOUNTING_SETUP_ROLE.toLowerCase();
}

const protectedRoleNames = new Set([
  "owner", "system manager", "administrator", "healthcare administrator",
  "clinic owner practitioner editor", "clinic owner practitioner creator",
]);

// Defense in depth for malformed payloads, never an allowlist or an authority check.
export function isProtectedStaffRoleName(name: string) {
  return protectedRoleNames.has(name.trim().toLowerCase());
}

const staffRow = z.object({
  userId: z.string().min(1),
  displayName: z.string().min(1),
  enabled: z.boolean(),
  roles: z.array(z.custom<RoleCode>(isRoleCode)),
  editable: z.boolean(),
  protectedReason: z.string().nullable(),
  onboardingStatus: z.string().nullable(),
  version: z.string().min(1),
});

const envelope = z.object({
  message: z.object({
    staff: z.array(staffRow).max(OWNER_STAFF_PAGE_SIZE),
    start: z.number().int().nonnegative(),
    pageSize: z.literal(OWNER_STAFF_PAGE_SIZE),
    hasMore: z.boolean(),
    capabilities: z.object({
      [OWNER_ROLE_ASSIGNMENT_CAPABILITY]: z.unknown().optional(),
    }).optional(),
  }),
});

export type OwnerStaffPageData = z.infer<typeof envelope>["message"];

const activationText = (max: number) => z.string().min(1).refine((value) =>
  Array.from(value).length <= max && value === value.trim() && !/\p{C}/u.test(value));
const activationProjection = z.strictObject({
  userId: activationText(140),
  version: activationText(64),
  enabled: z.boolean(),
});
const activationEnvelope = z.object({ message: activationProjection });
export type StaffActivationSnapshot = z.infer<typeof activationProjection>;
export type StaffActivationResult = "saved" | "denied" | "expired" | "validation" | "stale" | "uncertain";

async function readActivation(
  method: "activation_options" | "activation_status",
  userId: string,
  signal: AbortSignal,
  desired?: boolean,
): Promise<StaffActivationSnapshot> {
  const query = new URLSearchParams({ user_id: userId });
  if (desired !== undefined) query.set("enabled", String(desired));
  const response = await frappeRequest(`clinic_ui.api.owner_staff.${method}?${query}`, { method: "GET", signal });
  if (!response.ok) throw mapHttpError(response.status, null);
  const { data } = activationEnvelope.safeParse(await response.json().catch(() => null));
  if (!data || data.message.userId !== userId || data.message.enabled === desired) {
    throw { code: "UPSTREAM_UNAVAILABLE", retryable: true } satisfies AppError;
  }
  return data.message;
}

export function activationOptions(userId: string, desired: boolean, signal: AbortSignal) {
  return readActivation("activation_options", userId, signal, desired);
}

export function activationStatus(userId: string, signal: AbortSignal) {
  return readActivation("activation_status", userId, signal);
}

export async function updateActivation(input: StaffActivationSnapshot): Promise<StaffActivationResult> {
  const proposal = activationProjection.safeParse(input);
  if (!proposal.success) return "validation";
  const { userId, version, enabled } = proposal.data;
  const token = nativeCsrfToken();
  if (!token) return "expired";
  try {
    const response = await frappeRequest("clinic_ui.api.owner_staff.update_activation", {
      method: "POST",
      headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify({ userId, version, enabled }),
    });
    if (response.status === 401) return "expired";
    if (response.status === 403) return "denied";
    if (response.status === 422) return "validation";
    const body: unknown = await response.json().catch(() => null);
    if (response.status === 409) {
      const { data } = errorEnvelope.safeParse(body);
      if ((data?.message?.code ?? data?.code) === "STALE_VERSION") return "stale";
    }
    if (response.ok) {
      const { data } = activationEnvelope.safeParse(body);
      if (data?.message.userId === userId && data.message.enabled === enabled && data.message.version !== version) {
        return "saved";
      }
    }
  } catch {
    // A dispatched request may have logged the target out or changed status.
  }
  return "uncertain";
}

const text = z.string().min(1);
const roles = z.array(text);
const reviewId = z.string().min(1).max(256);
const roleOptionsEnvelope = z.object({
  message: z.object({
    userId: text.max(140),
    version: text.max(64),
    reviewId: reviewId.nullable(),
    currentRoles: roles,
    allowedAdditions: z.array(z.object({ key: text, role: text, label: text })),
  }),
});
const roleUpdateEnvelope = z.object({
  message: z.object({
    userId: text,
    afterRoles: roles,
    added: roles,
    removed: roles.max(0),
    profilePreserved: z.literal(true),
  }),
});
const reconciliationEnvelope = z.object({
  message: z.object({ status: z.enum(["applied", "not_applied"]), reviewId }),
});
const closeUnusedEnvelope = z.object({
  message: z.object({ status: z.literal("not_applied"), reviewId }).strict(),
});
const errorEnvelope = z.object({
  code: z.string().optional(),
  message: z.object({ code: z.string() }).optional(),
});
const genericText = z.string().min(1).max(140);
const genericVersion = z.string().min(1).max(64);
const permissionSummary = z.array(z.object({
  doctype: text,
  level: z.number().int().nonnegative(),
  ifOwner: z.boolean(),
  actions: z.array(z.enum(["read", "create", "write", "submit"])),
})).nullish().catch(null);
// Annotations describe an authorized native choice; they never authorize one.
export const staffRoleAnnotations = {
  clinicRole: z.custom<RoleCode>(isRoleCode).nullish().catch(null),
  permissionSummary,
};
export type StaffRoleAnnotations = {
  clinicRole?: RoleCode | null;
  permissionSummary?: z.infer<typeof permissionSummary>;
};
const genericOptionsEnvelope = z.object({
  message: z.object({
    userId: genericText,
    version: genericVersion,
    roles: z.array(genericText),
    choices: z.array(z.object({ role: genericText, label: genericText, ...staffRoleAnnotations })),
    editContract: text.optional(),
    systemManager: systemManagerMembership.optional(),
    clinicalMasterMaintainer: clinicalMasterMaintainerMembership.optional(),
    accountingSetup: accountingSetupMembership.optional(),
  }),
});
const genericUpdateEnvelope = z.object({
  message: z.object({
    userId: genericText,
    version: genericVersion,
    beforeRoles: z.array(genericText),
    afterRoles: z.array(genericText),
    automaticAdded: roles.max(0),
    automaticRemoved: roles.max(0),
    beforeUserType: z.literal("System User"),
    afterUserType: z.literal("System User"),
    systemManager: systemManagerMembership.optional(),
    clinicalMasterMaintainer: clinicalMasterMaintainerMembership.optional(),
    accountingSetup: accountingSetupMembership.optional(),
  }),
});

type GenericRoleOptions = z.infer<typeof genericOptionsEnvelope>["message"];
export type GenericRoleResult = "saved" | "denied" | "expired" | "validation" | "stale" | "uncertain";
export type OwnerStaffRoleOptions = z.infer<typeof roleOptionsEnvelope>["message"];
export type OwnerStaffRoleUpdate = z.infer<typeof roleUpdateEnvelope>["message"];
export type RoleAssignmentResult =
  | { kind: "saved"; update: OwnerStaffRoleUpdate }
  | { kind: "denied" | "expired" | "validation" | "stale" | "uncertain" };

export async function listNativeOwnerStaff(
  start: number,
  signal: AbortSignal,
  query?: string,
): Promise<OwnerStaffPageData> {
  const params = new URLSearchParams({
    start: String(start),
    page_size: String(OWNER_STAFF_PAGE_SIZE),
  });
  const term = query?.trim();
  if (term) params.set("query", Array.from(term).slice(0, 140).join(""));
  const response = await frappeRequest(
    `clinic_ui.api.owner_staff.list_staff?${params}`,
    {
      method: "GET",
      signal,
    },
  );
  if (response.status === 403) throw await classifyNativeForbidden(signal);
  if (!response.ok) throw mapHttpError(response.status, null);
  const parsed = envelope.safeParse(await response.json().catch(() => null));
  if (
    !parsed.success ||
    parsed.data.message.start !== start ||
    (parsed.data.message.hasMore &&
      parsed.data.message.staff.length !== OWNER_STAFF_PAGE_SIZE)
  ) {
    throw { code: "UPSTREAM_UNAVAILABLE", retryable: true } satisfies AppError;
  }
  return parsed.data.message;
}

export async function loadNativeOwnerRoleAssignment(
  userId: string,
  signal: AbortSignal,
): Promise<OwnerStaffRoleOptions> {
  const token = nativeCsrfToken();
  if (!token) throw { code: "AUTH_EXPIRED", retryable: false } satisfies AppError;

  // Preview issues a persisted review receipt, so it needs a CSRF-protected POST.
  const response = await frappeRequest(
    "clinic_ui.api.owner_staff.role_assignment_options",
    {
      method: "POST",
      headers: {
        "content-type": "application/json",
        [FRAPPE_CSRF_HEADER]: token,
      },
      body: JSON.stringify({ user_id: userId }),
      signal,
    },
  );
  if (response.status === 403) throw await classifyNativeForbidden(signal);
  if (response.status === 404) throw { code: "FORBIDDEN", retryable: false } satisfies AppError;
  if (!response.ok) throw mapHttpError(response.status, null);
  const parsed = roleOptionsEnvelope.safeParse(await response.json().catch(() => null));
  if (
    !parsed.success ||
    parsed.data.message.userId !== userId ||
    (parsed.data.message.reviewId === null && parsed.data.message.allowedAdditions.length > 0)
  ) {
    throw { code: "UPSTREAM_UNAVAILABLE", retryable: true } satisfies AppError;
  }
  return parsed.data.message;
}

export function sameMembership(actual: string[], expected: string[]) {
  return actual.length === expected.length &&
    new Set(actual).size === expected.length &&
    actual.every((role) => expected.includes(role));
}

function cleanWireText(value: string) {
  return value === value.trim() && !/[\x00-\x1f\x7f]/.test(value);
}

function validMembership(items: string[]) {
  return new Set(items).size === items.length && items.every(cleanWireText);
}

export async function loadNativeGenericRoleOptions(userId: string, signal: AbortSignal): Promise<GenericRoleOptions> {
  const query = new URLSearchParams({ user_id: userId });
  const response = await frappeRequest(`clinic_ui.api.owner_staff.role_options?${query}`, { method: "GET", signal });
  if (response.status === 403) throw await classifyNativeForbidden(signal);
  if (response.status === 404) throw { code: "FORBIDDEN", retryable: false } satisfies AppError;
  if (!response.ok) throw mapHttpError(response.status, null);
  const parsed = genericOptionsEnvelope.safeParse(await response.json().catch(() => null));
  if (parsed.success) {
    const options = parsed.data.message;
    const choices = options.choices.map(({ role }) => role);
    if (options.userId === userId && cleanWireText(userId) && cleanWireText(options.version) &&
      validMembership(options.roles) && validMembership(choices) &&
      !choices.some((role) => isClinicalMasterMaintainerRole(role) || isAccountingSetupRole(role)) &&
      options.choices.every(({ role, label, clinicRole }) => role === label && (
        !isProtectedStaffRoleName(role) ||
        (options.editContract === "checked-membership-v1" &&
          role === "Healthcare Administrator" && clinicRole === "REC")
      )) &&
      options.roles.every((role) => choices.includes(role))) return options;
  }
  throw { code: "UPSTREAM_UNAVAILABLE", retryable: true } satisfies AppError;
}

export async function updateNativeGenericRoles(
  options: GenericRoleOptions, desired: string[], desiredSystemManager?: boolean,
  desiredClinicalMasterMaintainer?: boolean, desiredAccountingSetup?: boolean,
): Promise<GenericRoleResult> {
  const {
    userId, version, roles: expectedRoles, choices, systemManager, clinicalMasterMaintainer, accountingSetup,
  } = options;
  if (desiredSystemManager !== undefined && !systemManager) return "validation";
  if (desiredClinicalMasterMaintainer !== undefined && !clinicalMasterMaintainer) return "validation";
  if (desiredAccountingSetup !== undefined && !accountingSetup) return "validation";
  const change = systemManager && desiredSystemManager !== undefined && desiredSystemManager !== systemManager.assigned
    ? { expected: systemManager.assigned, desired: desiredSystemManager } : undefined;
  const maintainerChange = clinicalMasterMaintainer && desiredClinicalMasterMaintainer !== undefined &&
    desiredClinicalMasterMaintainer !== clinicalMasterMaintainer.assigned
    ? { expected: clinicalMasterMaintainer.assigned, desired: desiredClinicalMasterMaintainer } : undefined;
  const accountingChange = accountingSetup && desiredAccountingSetup !== undefined &&
    desiredAccountingSetup !== accountingSetup.assigned
    ? { expected: accountingSetup.assigned, desired: desiredAccountingSetup } : undefined;
  const ordinaryChanged = !sameMembership(desired, expectedRoles);
  const editable = new Set(choices.map(({ role }) => role));
  if (options.editContract !== "checked-membership-v1" || !validMembership(desired) ||
    (!change && !maintainerChange && !accountingChange && !ordinaryChanged) ||
    (accountingChange && (ordinaryChanged || change || maintainerChange)) ||
    desired.some((role) => isSystemManagerRole(role) || isClinicalMasterMaintainerRole(role) ||
      isAccountingSetupRole(role) || !editable.has(role))) return "validation";
  const token = nativeCsrfToken();
  if (!token) return "expired";

  try {
    const response = await frappeRequest("clinic_ui.api.owner_staff.update_roles", {
      method: "POST",
      headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify({
        userId, version, expectedRoles, roles: accountingChange ? expectedRoles : desired, systemManager: change,
        clinicalMasterMaintainer: maintainerChange, accountingSetup: accountingChange,
      }),
    });
    if (response.status === 401) return "expired";
    if (response.status === 403) return "denied";
    if (response.status === 422) return "validation";
    const body: unknown = await response.json().catch(() => null);
    if (response.status === 409) {
      const parsed = errorEnvelope.safeParse(body);
      if (parsed.success && (parsed.data.message?.code ?? parsed.data.code) === "STALE_VERSION") return "stale";
    }
    if (response.ok) {
      const parsed = genericUpdateEnvelope.safeParse(body);
      if (parsed.success) {
        const {
          beforeRoles, afterRoles, systemManager: membership,
          clinicalMasterMaintainer: maintainerMembership, accountingSetup: accountingMembership,
        } = parsed.data.message;
        const assignedBefore = beforeRoles.includes(SYSTEM_MANAGER_ROLE);
        const assignedAfter = afterRoles.includes(SYSTEM_MANAGER_ROLE);
        const maintainerBefore = beforeRoles.includes(CLINICAL_MASTER_MAINTAINER_ROLE);
        const maintainerAfter = afterRoles.includes(CLINICAL_MASTER_MAINTAINER_ROLE);
        const accountingBefore = beforeRoles.includes(ACCOUNTING_SETUP_ROLE);
        const accountingAfter = afterRoles.includes(ACCOUNTING_SETUP_ROLE);
        const unrelated = (role: string) => !editable.has(role) &&
          (!change || role !== SYSTEM_MANAGER_ROLE) &&
          (!maintainerChange || role !== CLINICAL_MASTER_MAINTAINER_ROLE) &&
          (!accountingChange || role !== ACCOUNTING_SETUP_ROLE);
        if (parsed.data.message.userId === userId && parsed.data.message.version !== version &&
          cleanWireText(parsed.data.message.version) &&
          validMembership(beforeRoles) && validMembership(afterRoles) &&
          sameMembership(beforeRoles.filter((role) => editable.has(role)), expectedRoles) &&
          sameMembership(afterRoles.filter((role) => editable.has(role)), desired) &&
          sameMembership(afterRoles.filter(unrelated), beforeRoles.filter(unrelated)) &&
          (!systemManager || assignedBefore === systemManager.assigned) &&
          (!membership || membership.assigned === assignedAfter) &&
          (!change || (membership?.assigned === change.desired && assignedAfter === change.desired)) &&
           (!clinicalMasterMaintainer || maintainerBefore === clinicalMasterMaintainer.assigned) &&
           (!maintainerMembership || maintainerMembership.assigned === maintainerAfter) &&
           (!maintainerChange || (maintainerMembership?.assigned === maintainerChange.desired &&
             maintainerAfter === maintainerChange.desired)) &&
           (!accountingSetup || accountingBefore === accountingSetup.assigned) &&
           (accountingChange
             ? accountingMembership?.assigned === accountingChange.desired && accountingAfter === accountingChange.desired
             : accountingMembership === undefined)) return "saved";
      }
    }
  } catch {
    // The request may have reached Frappe. Never resend it.
  }
  return "uncertain";
}

export async function confirmNativeOwnerRoleAssignment(
  input: Pick<OwnerStaffRoleOptions, "userId" | "version"> & { reviewId: string; additions: string[] },
  expected: { added: string[]; afterRoles: string[] },
): Promise<RoleAssignmentResult> {
  if (!reviewId.safeParse(input.reviewId).success || input.additions.length === 0) {
    return { kind: "validation" };
  }
  const token = nativeCsrfToken();
  if (!token) return { kind: "expired" };

  try {
    const response = await frappeRequest("clinic_ui.api.owner_staff.confirm_role_assignment", {
      method: "POST",
      headers: {
        "content-type": "application/json",
        [FRAPPE_CSRF_HEADER]: token,
      },
      body: JSON.stringify(input),
    });
    if (response.status === 401) return { kind: "expired" };
    if (response.status === 403) return { kind: "denied" };
    if (response.status === 422) return { kind: "validation" };

    const body: unknown = await response.json().catch(() => null);
    if (response.status === 409) {
      const parsed = errorEnvelope.safeParse(body);
      const code = parsed.success && (parsed.data.message?.code ?? parsed.data.code);
      return { kind: code === "STALE_REVIEW" ? "stale" : "uncertain" };
    }
    if (response.ok) {
      const parsed = roleUpdateEnvelope.safeParse(body);
      if (parsed.success && parsed.data.message.userId === input.userId &&
        sameMembership(parsed.data.message.added, expected.added) &&
        sameMembership(parsed.data.message.afterRoles, expected.afterRoles)) {
        return { kind: "saved", update: parsed.data.message };
      }
    }
  } catch {
    // The request may have reached Frappe. Never resend a write here.
  }
  return { kind: "uncertain" };
}

export async function reconcileNativeOwnerRoleAssignment(
  id: string,
): Promise<"applied" | "not_applied" | "unknown"> {
  if (!reviewId.safeParse(id).success) return "unknown";
  try {
    const query = new URLSearchParams({ review_id: id });
    const response = await frappeRequest(
      `clinic_ui.api.owner_staff.reconcile_role_assignment?${query}`,
      { method: "GET" },
    );
    if (response.ok) {
      const parsed = reconciliationEnvelope.safeParse(await response.json().catch(() => null));
      if (parsed.success && parsed.data.message.reviewId === id) return parsed.data.message.status;
    }
  } catch {
    // Preserve the marker if we cannot verify this exact review.
  }
  return "unknown";
}

export function canCloseUnusedOwnerReview(id: string): boolean {
  return id.length === 64 && /^[a-f0-9]{64}$/.test(id);
}

export async function closeUnusedNativeOwnerRoleAssignment(
  id: string,
): Promise<"not_applied" | "unknown"> {
  const token = nativeCsrfToken();
  if (!token || !canCloseUnusedOwnerReview(id)) return "unknown";
  try {
    const response = await frappeRequest(
      "clinic_ui.api.owner_staff.close_unused_role_assignment",
      {
        method: "POST",
        headers: {
          "content-type": "application/json",
          [FRAPPE_CSRF_HEADER]: token,
        },
        body: JSON.stringify({ reviewId: id }),
      },
    );
    if (response.ok) {
      const parsed = closeUnusedEnvelope.safeParse(await response.json().catch(() => null));
      if (parsed.success && parsed.data.message.reviewId === id) return "not_applied";
    }
  } catch {
    // Keep the marker. The read-only check can resolve a lost close response.
  }
  return "unknown";
}

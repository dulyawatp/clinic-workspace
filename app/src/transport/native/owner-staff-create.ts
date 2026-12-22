import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import {
  isSystemManagerRole, sameMembership, staffRoleAnnotations, systemManagerMembership,
  type SystemManagerChange,
} from "./owner-staff";
import { nativeCsrfToken } from "./session";

const text = z.string().min(1);
const choicesEnvelope = z.object({
  message: z.object({
    choices: z.array(z.object({ role: text, label: text, exclusive: z.boolean().optional(), ...staffRoleAnnotations })),
    systemManager: systemManagerMembership.optional(),
  }),
});
const createdEnvelope = z.object({
  message: z.object({
    userId: text,
    email: text,
    enabled: z.literal(true),
    roles: z.array(text),
    systemManager: systemManagerMembership.optional(),
  }),
});
const errorEnvelope = z.object({
  code: z.string().optional(),
  message: z.object({ code: z.string() }).optional(),
});

export type OwnerStaffCreateOptions = z.infer<typeof choicesEnvelope>["message"];
export type OwnerStaffCreateInput = {
  email: string;
  firstName: string;
  lastName: string;
  roles: string[];
  systemManager?: SystemManagerChange;
};
export type OwnerStaffCreateResult =
  | { kind: "created"; account: z.infer<typeof createdEnvelope>["message"] }
  | { kind: "duplicate" | "denied" | "expired" | "validation" | "uncertain" };

export async function loadNativeOwnerStaffCreateOptions(
  signal: AbortSignal,
): Promise<OwnerStaffCreateOptions | null> {
  const response = await frappeRequest("clinic_ui.api.owner_staff.create_options", {
    method: "GET",
    signal,
  });
  if (!response.ok) return null;
  const parsed = choicesEnvelope.safeParse(await response.json());
  if (!parsed.success) return null;
  const { choices, systemManager } = parsed.data.message;
  return {
    choices: choices.filter(({ role, label }) => !isSystemManagerRole(role) && !isSystemManagerRole(label)),
    systemManager,
  };
}

export async function createNativeOwnerStaff(
  input: OwnerStaffCreateInput,
): Promise<OwnerStaffCreateResult> {
  if (!input.roles.length || input.roles.some(isSystemManagerRole) ||
    (input.systemManager && (input.systemManager.expected || !input.systemManager.desired))) {
    return { kind: "validation" };
  }
  const token = nativeCsrfToken();
  if (!token) return { kind: "expired" };

  try {
    const response = await frappeRequest("clinic_ui.api.owner_staff.create_staff", {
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

    const body: unknown = await response.json();
    if (response.status === 409) {
      const parsed = errorEnvelope.safeParse(body);
      const code = parsed.success && (parsed.data.message?.code ?? parsed.data.code);
      return { kind: code === "EMAIL_IN_USE" ? "duplicate" : "uncertain" };
    }
    if (response.ok) {
      const parsed = createdEnvelope.safeParse(body);
      if (parsed.success) {
        const account = parsed.data.message;
        const email = input.email.toLowerCase();
        if (account.userId === email && account.email === email &&
          sameMembership(account.roles, input.roles) &&
          (input.systemManager ? account.systemManager?.assigned === input.systemManager.desired
            : account.systemManager?.assigned !== true)) {
          return { kind: "created", account };
        }
      }
    }
  } catch {
    // A failed or stale response cannot establish whether Frappe created the user.
  }
  return { kind: "uncertain" };
}

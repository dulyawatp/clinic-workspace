import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const api = "clinic_ui.api.owner_staff";
const cashier = z.literal("Clinic Cashier");
const optionsEnvelope = z.object({
  message: z.object({
    choices: z.tuple([z.object({ role: cashier, label: cashier })]),
  }),
});
const createdEnvelope = z.object({
  message: z.object({
    userId: z.string(),
    email: z.string(),
    enabled: z.literal(true),
    roles: z.tuple([cashier]),
  }),
});
const errorEnvelope = z.object({
  code: z.string().optional(),
  message: z.object({ code: z.string() }).optional(),
});

export type OwnerCashierIdentity = { email: string; firstName: string; lastName: string };
export type OwnerCashierOutcome =
  | "created" | "duplicate" | "validation" | "expired" | "denied" | "uncertain";

export async function canCreateNativeOwnerCashier(signal: AbortSignal): Promise<boolean> {
  try {
    const response = await frappeRequest(`${api}.cashier_create_options`, { method: "GET", signal });
    return response.ok && optionsEnvelope.safeParse(await response.json()).success;
  } catch {
    return false;
  }
}

export async function createNativeOwnerCashier({
  email, firstName, lastName,
}: OwnerCashierIdentity): Promise<OwnerCashierOutcome> {
  const token = nativeCsrfToken();
  if (!token) return "expired";
  try {
    const response = await frappeRequest(`${api}.create_cashier`, {
      method: "POST",
      headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify({ email, firstName, lastName }),
    });
    if (response.status === 401) return "expired";
    if (response.status === 403) return "denied";
    if (response.status === 422) return "validation";
    const body: unknown = await response.json();
    if (response.status === 409) {
      const parsed = errorEnvelope.safeParse(body);
      if (parsed.success && (parsed.data.message?.code ?? parsed.data.code) === "EMAIL_IN_USE") {
        return "duplicate";
      }
    }
    if (response.ok) {
      const parsed = createdEnvelope.safeParse(body);
      if (parsed.success && parsed.data.message.email === email && parsed.data.message.userId === email) {
        return "created";
      }
    }
  } catch {
    // A missing response cannot establish whether Frappe created the account.
  }
  return "uncertain";
}

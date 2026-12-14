import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const text = (max: number) => z.string().min(1).max(max).refine((value) =>
  value === value.trim() && !/[<>\u0000-\u001f\u007f]/u.test(value));
const label = text(140);
const positiveRate = z.number().positive().refine((value) => value < 1e12);
const identity = z.strictObject({ name: label });
const currentCharge = identity.extend({
  modified: text(64),
  item: z.union([label, z.literal(""), z.null()]),
  rate: z.number().nullable(),
});
const chargeInput = identity.extend({
  modified: currentCharge.shape.modified,
  item: label,
  rate: positiveRate,
});
const labInput = identity.extend({
  department: label,
  item_code: label,
  item_group: label,
  rate: positiveRate,
});
const error = z.object({ code: z.string() });

export type PractitionerCharge = z.infer<typeof currentCharge>;
type Failure = "denied" | "unavailable" | "invalid" | "stale" | "conflict" | "uncertain";
type Outcome<T> = { state: "confirmed"; value: T } | { state: Failure };

async function request<T extends { name: string }>(
  method: "practitioner" | "save_practitioner" | "create_lab",
  body: { name: string },
  schema: z.ZodType<T>,
): Promise<Outcome<T>> {
  const token = nativeCsrfToken();
  if (!token) return { state: "denied" };
  const onUnknown = method === "practitioner" ? "unavailable" : "uncertain";
  try {
    const response = await frappeRequest(`clinic_ui.api.clinical_master_forms.${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify(body),
    });
    if (response.status === 401 || response.status === 403) return { state: "denied" };
    const data: unknown = await response.json();
    if (!response.ok) {
      const parsed = error.safeParse(data);
      const code = parsed.data?.code;
      if (response.status === 409 && code === "STALE_VERSION") return { state: "stale" };
      if (response.status === 409 && code === "OPERATION_CONFLICT") return { state: "conflict" };
      if ([400, 417, 422].includes(response.status) && code === "VALIDATION")
        return { state: "invalid" };
      return { state: onUnknown };
    }
    const result = z.object({ message: schema }).safeParse(data);
    if (result.success && result.data.message.name === body.name)
      return { state: "confirmed", value: result.data.message };
  } catch {
    // A failed transport or malformed response cannot prove a write rolled back.
  }
  return { state: onUnknown };
}

export function loadPractitionerCharge(name: string): Promise<Outcome<PractitionerCharge>> {
  const parsed = identity.safeParse({ name });
  return parsed.success
    ? request("practitioner", parsed.data, currentCharge)
    : Promise.resolve({ state: "invalid" });
}

export function savePractitionerCharge(input: z.infer<typeof chargeInput>): Promise<Outcome<{ name: string }>> {
  const parsed = chargeInput.safeParse(input);
  return parsed.success
    ? request("save_practitioner", parsed.data, identity)
    : Promise.resolve({ state: "invalid" });
}

export function createExternalLabTemplate(input: z.infer<typeof labInput>): Promise<Outcome<{ name: string }>> {
  const parsed = labInput.safeParse(input);
  return parsed.success
    ? request("create_lab", parsed.data, identity)
    : Promise.resolve({ state: "invalid" });
}

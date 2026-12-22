import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const noteTypePage = z.strictObject({
  items: z.array(z.string()).max(20),
  hasNext: z.boolean(),
  canCreate: z.boolean(),
});
const noteTypeReceipt = z.strictObject({ name: z.string() });
const errorEnvelope = z.object({
  code: z.string().optional(),
  message: z.object({ code: z.string() }).optional(),
});

export type ClinicalNoteTypePage = z.infer<typeof noteTypePage>;
export type ClinicalNoteTypeFailure =
  | "denied" | "expired" | "forbidden" | "invalid" | "conflict" | "unavailable" | "uncertain";
type Outcome<T> = { kind: "ready"; value: T } | { kind: ClinicalNoteTypeFailure };

async function request<T>(
  method: "list_note_types" | "create_note_type",
  body: { page: number; query?: string } | { name: string },
  schema: z.ZodType<T>,
  signal: AbortSignal,
): Promise<Outcome<T>> {
  const token = nativeCsrfToken();
  if (!token) return { kind: "denied" };
  const write = method === "create_note_type";
  try {
    const response = await frappeRequest(`clinic_ui.api.clinical_master_forms.${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify(body),
      signal,
    });
    if (response.status === 401) return { kind: "expired" };
    if (response.status === 403) return { kind: "forbidden" };
    if (response.status === 422) return { kind: "invalid" };
    if (write && response.status === 409) {
      const parsed = errorEnvelope.safeParse(await response.json());
      const code = parsed.data?.message?.code ?? parsed.data?.code;
      if (code === "OPERATION_CONFLICT") return { kind: "conflict" };
    }
    if (response.ok) {
      const parsed = z.strictObject({ message: schema }).safeParse(await response.json());
      if (parsed.success) return { kind: "ready", value: parsed.data.message };
    }
  } catch {
    // A failed or unreadable reply cannot establish whether create committed.
  }
  return { kind: write ? "uncertain" : "unavailable" };
}

export function listNoteTypes(page: number, signal: AbortSignal, query?: string): Promise<Outcome<ClinicalNoteTypePage>> {
  return request("list_note_types", query?.trim() ? { page, query } : { page }, noteTypePage, signal);
}

export function createNoteType(name: string, signal: AbortSignal): Promise<Outcome<{ name: string }>> {
  return request("create_note_type", { name }, noteTypeReceipt.refine((receipt) => receipt.name === name), signal);
}

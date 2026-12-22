import { z } from "zod";
import { frappeRequest } from "./frappe";

export const managerPayablesPageSize = 25;

const label = z.string().refine((value) => value.trim().length > 0);
const date = z.iso.date();
const report = z.object({
  company: label,
  offset: z.number().refine((value) => Number.isSafeInteger(value) && value >= 0),
  has_more: z.boolean(),
  rows: z.array(z.object({
    invoice: label,
    supplier: label,
    posting_date: date,
    due_date: date.nullable(),
    currency: label,
    grand_total: z.number(),
    outstanding_amount: z.number(),
  }).strict()).max(managerPayablesPageSize),
}).strict();
const envelope = z.object({ message: report });

export type ManagerPayablesReport =
  | { state: "ready"; report: z.infer<typeof report> }
  | { state: "denied" }
  | { state: "failed" };

export async function readNativeManagerPayables(offset: number, signal: AbortSignal): Promise<ManagerPayablesReport> {
  const query = offset === 0 ? "" : `?offset=${offset}`;
  try {
    const response = await frappeRequest(`clinic_ui.api.manager_payables.report${query}`, { method: "GET", signal });
    if (response.status === 401 || response.status === 403) return { state: "denied" };
    if (response.ok) {
      const parsed = envelope.safeParse(await response.json());
      if (parsed.success && parsed.data.message.offset === offset)
        return { state: "ready", report: parsed.data.message };
    }
  } catch {
    // Never display upstream diagnostics. Caller ignores cancelled results.
  }
  return { state: "failed" };
}

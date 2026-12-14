import { z } from "zod";
import { frappeRequest } from "./frappe";

const number = z.number().finite();
const lineAmount = number.nonnegative();
const itemCode = z.string().refine((value) =>
  value.length > 0 && Array.from(value).length <= 256 &&
  value === value.trim() && !/[\u0000-\u001f\u007f]/.test(value));
const storedCharges = z.discriminatedUnion("state", [
  z.object({ state: z.literal("unavailable") }),
  z.object({
    state: z.literal("ready"),
    scope: z.literal("single_invoice"),
    currency: z.string().regex(/^[A-Z]{3}$/),
    lines: z.array(z.object({
      kind: z.enum(["consultation", "lab", "procedure", "medication"]),
      item_code: itemCode,
      qty: number.positive(),
      rate: lineAmount,
      amount: lineAmount,
      discount_percentage: lineAmount,
      discount_amount: lineAmount,
    })).min(1),
    net_total: number,
    taxes_and_charges: number,
    grand_total: number,
    outstanding_amount: number,
  }),
]);

export type CashierPostedCharges = z.infer<typeof storedCharges>;

/** The caller supplies the ID from the selected, verified posted invoice detail. */
export async function readCashierPostedCharges(invoiceId: string, signal: AbortSignal) {
  const query = new URLSearchParams({ invoice_id: invoiceId });
  const response = await frappeRequest(`clinic_ui.api.cashier_appointment_billing.posted?${query}`, { signal });
  if (!response.ok) throw new Error("Stored appointment charges unavailable");
  return z.object({ message: storedCharges }).parse(await response.json()).message;
}

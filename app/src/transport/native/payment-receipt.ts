import { z } from "zod";
import { captureClinicRequestContext, FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

export const RECEIPT_HISTORY_PAGE_SIZE = 20;
export type ReceiptHistoryRequest = { query: string; date: string; offset: number };

const historyItem = z.strictObject({
  payment: z.string().min(1),
  invoice: z.string().min(1),
  posting_date: z.iso.date(),
  customer: z.string(),
  mode: z.enum(["Cash", "Credit Card", "Wire Transfer"]),
  amount: z.number().positive(),
  currency: z.string().length(3).regex(/^[A-Z]{3}$/),
  can_attach: z.boolean(),
});
const historyResponse = z.object({
  message: z.strictObject({
    items: z.array(historyItem).max(RECEIPT_HISTORY_PAGE_SIZE),
    has_more: z.boolean(),
  }),
});

export type ReceiptHistoryItem = z.infer<typeof historyItem>;

export async function searchNativePaymentHistory(
  { query, date, offset }: ReceiptHistoryRequest,
  signal: AbortSignal,
) {
  const token = nativeCsrfToken();
  const isCurrent = captureClinicRequestContext();
  if (!token || signal.aborted) throw new Error("Receipt history unavailable");
  const response = await frappeRequest("clinic_ui.api.payment_receipt.history", {
    method: "POST",
    body: JSON.stringify({ query, date, offset }),
    signal,
    headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
  });
  if (!response.ok || signal.aborted || !isCurrent()) throw new Error("Receipt history unavailable");
  const body = historyResponse.safeParse(await response.json());
  if (!body.success || signal.aborted || !isCurrent()) throw new Error("Receipt history unavailable");
  return body.data.message;
}

export type ReceiptSettlement = {
  invoice: string;
  amount: number;
  currency: string;
} & (
  { mode: "Cash" | "Credit Card" } |
  { mode: "Wire Transfer"; destination: string; reference_no: string; reference_date: string }
);

type Settlement = ReceiptSettlement & {
  payment: string;
  customer: string;
  company: string;
};

/** Return a native print link only for the submitted entry that matches the settlement. */
export async function getNativePaymentReceipt(
  settlement: Settlement,
  signal: AbortSignal,
): Promise<string | null> {
  const { payment, invoice, customer, company, amount, currency, mode } = settlement;
  if (!payment || payment.length > 256 || payment !== payment.trim() ||
    payment === "." || payment === ".." || /[/\\%\u0000-\u001f\u007f]/.test(payment)) return null;

  const response = await fetch(`/api/resource/Payment%20Entry/${encodeURIComponent(payment)}`, {
    credentials: "same-origin", cache: "no-store", redirect: "error", signal,
  });
  if (response.status !== 200) return null;
  const receipt = z.object({
    data: z.object({
      name: z.literal(payment),
      docstatus: z.literal(1),
      payment_type: z.literal("Receive"),
      party_type: z.literal("Customer"),
      party: z.literal(customer),
      company: z.literal(company),
      mode_of_payment: z.literal(mode),
      ...(settlement.mode === "Wire Transfer" ? {
        bank_account: z.literal(settlement.destination),
        reference_no: z.literal(settlement.reference_no),
        reference_date: z.literal(settlement.reference_date),
      } : {}),
      paid_from_account_currency: z.literal(currency),
      paid_to_account_currency: z.literal(currency),
      paid_amount: z.literal(amount),
      received_amount: z.literal(amount),
      references: z.tuple([z.object({
        reference_doctype: z.literal("Sales Invoice"),
        reference_name: z.literal(invoice),
        allocated_amount: z.literal(amount),
      })]),
    }),
  });
  const body: unknown = await response.json().catch(() => null);
  if (!receipt.safeParse(body).success) return null;

  return `/api/method/clinic_ui.api.payment_receipt.print_receipt?payment=${encodeURIComponent(payment)}`;
}

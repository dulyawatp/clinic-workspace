import { z } from "zod";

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

import { expect, it, vi } from "vitest";
import { getNativePaymentReceipt } from "./payment-receipt";

it("links the validated exact payment ID using URL encoding", async () => {
  const payment = "PE 1&2+3";
  const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(Response.json({
    data: {
      name: payment, docstatus: 1, payment_type: "Receive", mode_of_payment: "Cash",
      party_type: "Customer", party: "C1", company: "Clinic",
      paid_from_account_currency: "THB", paid_to_account_currency: "THB",
      paid_amount: 10, received_amount: 10,
      references: [{ reference_doctype: "Sales Invoice", reference_name: "INV-1", allocated_amount: 10 }],
    },
  }));
  try {
    await expect(getNativePaymentReceipt(
      { payment, invoice: "INV-1", customer: "C1", company: "Clinic", amount: 10, currency: "THB", mode: "Cash" },
      new AbortController().signal,
    )).resolves.toBe("/api/method/clinic_ui.api.payment_receipt.print_receipt?payment=PE%201%262%2B3");
  } finally {
    fetchSpy.mockRestore();
  }
});

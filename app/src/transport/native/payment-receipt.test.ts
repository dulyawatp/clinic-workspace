import { expect, it, vi } from "vitest";
import { getNativePaymentReceipt } from "./payment-receipt";

it.each([
  ["matches", {}, true],
  ["wrong bank", { bank_account: "BANK-1" }, false],
  ["wrong reference", { reference_no: "OTHER" }, false],
  ["wrong date", { reference_date: "2026-12-23" }, false],
  ["wrong mode", { mode_of_payment: "Cash" }, false],
])("verifies the posted transfer receipt: %s", async (_case, overrides, allowed) => {
  const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(Response.json({
    data: {
      name: "PE-1", docstatus: 1, payment_type: "Receive", mode_of_payment: "Wire Transfer",
      party_type: "Customer", party: "C1", company: "Clinic",
      paid_from_account_currency: "THB", paid_to_account_currency: "THB",
      paid_amount: 10, received_amount: 10,
      references: [{ reference_doctype: "Sales Invoice", reference_name: "INV-1", allocated_amount: 10 }],
      bank_account: "BANK-2", reference_no: "TX-123", reference_date: "2026-12-22",
      ...overrides,
    },
  }));
  try {
    await expect(getNativePaymentReceipt(
      {
        payment: "PE-1", invoice: "INV-1", customer: "C1", company: "Clinic", amount: 10, currency: "THB",
        mode: "Wire Transfer", destination: "BANK-2", reference_no: "TX-123", reference_date: "2026-12-22",
      },
      new AbortController().signal,
    )).resolves.toBe(allowed ? "/api/method/clinic_ui.api.payment_receipt.print_receipt?payment=PE-1" : null);
  } finally {
    fetchSpy.mockRestore();
  }
});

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

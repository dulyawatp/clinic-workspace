import { afterEach, describe, expect, it, vi } from "vitest";
import { setClinicRequestContext } from "./frappe";
import { getNativePaymentReceipt, searchNativePaymentHistory } from "./payment-receipt";
import * as session from "./session";

describe("receipt history", () => {
  const request = { query: "PE & INV", date: "2026-12-26", offset: 20 };
  const item = {
    payment: "PE-1", invoice: "INV-1", posting_date: "2026-12-26", customer: "Authorized customer",
    mode: "Cash", amount: 500, currency: "USD", can_attach: false,
  };
  const message = { items: [item], has_more: true };

  function mockFetch() {
    setClinicRequestContext({ workspace: "CAS", sessionEpoch: "cashier-epoch" });
    vi.spyOn(session, "nativeCsrfToken").mockReturnValue("cashier-csrf");
    return vi.spyOn(globalThis, "fetch");
  }

  afterEach(() => {
    setClinicRequestContext(undefined);
    vi.restoreAllMocks();
  });

  it("sends an exact scoped JSON POST and parses the approved receipt shape", async () => {
    const fetch = mockFetch().mockResolvedValueOnce(Response.json({ message }));
    const signal = new AbortController().signal;
    await expect(searchNativePaymentHistory(request, signal)).resolves.toEqual(message);
    expect(fetch).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.payment_receipt.history", expect.objectContaining({
      method: "POST", body: JSON.stringify(request), signal, cache: "no-store", redirect: "error",
      headers: expect.objectContaining({
        "Content-Type": "application/json",
        "X-Frappe-CSRF-Token": "cashier-csrf",
        "X-Clinic-Workspace": "CAS",
        "X-Clinic-Session-Epoch": "cashier-epoch",
      }),
    }));
  });

  it("discards a body decoded after the request context changes without replaying", async () => {
    const response = Response.json({ message });
    const json = vi.spyOn(response, "json").mockImplementation(async () => {
      setClinicRequestContext({ workspace: "PHA", sessionEpoch: "pharmacy-epoch" });
      return { message };
    });
    const fetch = mockFetch().mockResolvedValueOnce(response);
    await expect(searchNativePaymentHistory(request, new AbortController().signal)).rejects.toBeDefined();
    expect(json).toHaveBeenCalledTimes(1);
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it.each([
    { ...item, bank_account: "not part of the receipt" },
    { ...item, currency: "usd" },
    { ...item, currency: "USDX" },
    { ...item, currency: "USD\n" },
    { ...item, can_attach: "true" },
  ])("rejects a history row outside the approved shape (%j)", async (row) => {
    mockFetch().mockResolvedValueOnce(Response.json({ message: { items: [row], has_more: false } }));
    await expect(searchNativePaymentHistory(request, new AbortController().signal)).rejects.toBeDefined();
  });
});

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

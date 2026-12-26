import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  request: vi.fn(),
  current: vi.fn(() => true),
  token: vi.fn((): string | null => "csrf"),
}));

vi.mock("./frappe", () => ({
  frappeRequest: mocks.request,
  FRAPPE_CSRF_HEADER: "X-Frappe-CSRF-Token",
  captureClinicRequestContext: () => () => mocks.current(),
}));
vi.mock("./session", () => ({ nativeCsrfToken: mocks.token }));

import {
  paySupplier,
  readSupplierInvoiceDetail,
  readSupplierMethods,
  readSupplierPayment,
  submitSupplierInvoice,
  SupplierSettlementError,
  type SupplierBill,
  type SupplierPayment,
  type SupplierPaymentInput,
} from "./supplier-settlement";

const invoice = { invoice: "PINV-1" };
const draft: SupplierBill = {
  ...invoice,
  modified: "2026-12-07 10:00:00",
  docstatus: 0,
  company: "Clinic",
  supplier: "Supplier",
  bill_no: "INV-1",
  bill_date: "2026-12-07",
  receipt: "PR-1",
  receipt_item: "ROW-1",
  item_code: "ITEM-1",
  uom: "Nos",
  qty: 4,
  rate: 25,
  grand_total: 100,
  currency: "THB",
  outstanding: null,
  can_submit: true,
  can_pay: false,
};
const submitInput = { ...invoice, modified: draft.modified };
const submitted: SupplierBill = {
  ...draft,
  modified: "2026-12-07 11:00:00",
  docstatus: 1,
  outstanding: 100,
  can_submit: false,
  can_pay: true,
};
const { receipt_item, item_code, uom, qty, rate, ...draftHeader } = draft;
const lines = [
  { receipt_item, item_code, uom, qty, rate },
  { receipt_item: "ROW-2", item_code, uom: "Box", qty: 2, rate: 12 },
];
const multiDraft = { ...draftHeader, items: lines };
const multiSubmitted = {
  ...multiDraft, docstatus: 1, modified: submitted.modified, outstanding: 100, can_submit: false, can_pay: true,
};
const method = { method: "Cash", account: "Cash - C" };
const input: SupplierPaymentInput = {
  ...invoice,
  ...method,
  modified: submitted.modified,
  outstanding: 100,
  amount: 100,
  date: "2026-12-07",
  reference: "",
};
const payment: SupplierPayment = {
  ...input,
  modified: "2026-12-07 12:00:00",
  outstanding: 0,
  payment: "ACC-PAY-1",
};

function raw(status: number, body: unknown) {
  return { status, ok: status >= 200 && status < 300, json: vi.fn().mockResolvedValue(body) };
}

function reply(message: unknown) {
  mocks.request.mockResolvedValue(raw(200, { message }));
}

beforeEach(() => {
  mocks.request.mockReset();
  mocks.current.mockReturnValue(true);
  mocks.token.mockReturnValue("csrf");
});

describe("native supplier settlement", () => {
  const signal = new AbortController().signal;
  it("reads and submits a multiline bill without changing settlement requests", async () => {
    reply(multiDraft);
    await expect(readSupplierInvoiceDetail(invoice, signal)).resolves.toEqual(multiDraft);
    reply(multiSubmitted);
    await expect(submitSupplierInvoice(submitInput)).resolves.toEqual(multiSubmitted);
    expect(mocks.request.mock.calls.map(([method, init]) => [method, JSON.parse(init.body)])).toEqual([
      ["clinic_ui.api.supplier_settlement.detail", invoice],
      ["clinic_ui.api.supplier_settlement.submit_invoice", submitInput],
    ]);
  });

  it.each([
    ["mixed lines", { ...multiDraft, qty: 2 }],
    ["invalid second UOM", { ...multiDraft, items: [lines[0], { ...lines[1], uom: " " }] }],
    ["invalid second rate", { ...multiDraft, items: [lines[0], { ...lines[1], rate: -1 }] }],
    ["duplicate receipt line", { ...multiDraft, items: [lines[0], { ...lines[1], receipt_item }] }],
  ])("rejects malformed multiline detail with %s", async (_, malformed) => {
    reply(malformed);
    await expect(readSupplierInvoiceDetail(invoice, signal)).rejects.toMatchObject({ kind: "unavailable" });
  });

  it.each([
    { suffix: "detail", body: invoice, result: draft, run: () => readSupplierInvoiceDetail(invoice, signal), signal },
    { suffix: "submit_invoice", body: submitInput, result: submitted, run: () => submitSupplierInvoice(submitInput) },
    { suffix: "methods", body: invoice, result: [method], run: () => readSupplierMethods(invoice, signal), signal },
    { suffix: "pay", body: input, result: payment, run: () => paySupplier(input) },
    { suffix: "payment_status", body: input, result: payment, run: () => readSupplierPayment(input, signal), signal },
  ])("uses one flat POST for $suffix", async ({ suffix, body, result, run, signal }) => {
    reply(result);
    await expect(run()).resolves.toEqual(result);
    expect(mocks.request).toHaveBeenCalledExactlyOnceWith(`clinic_ui.api.supplier_settlement.${suffix}`, {
      method: "POST",
      mode: "same-origin",
      redirect: "error",
      headers: { "content-type": "application/json", "X-Frappe-CSRF-Token": "csrf" },
      signal,
      body: expect.any(String),
    });
    expect(JSON.parse(mocks.request.mock.calls[0]![1].body)).toEqual(body);
  });

  it("preserves native outstanding without calculating it", async () => {
    reply({ ...payment, outstanding: 12.34 });
    await expect(paySupplier(input)).resolves.toMatchObject({ outstanding: 12.34 });
    reply({ ...submitted, outstanding: 0, can_pay: false });
    await expect(readSupplierInvoiceDetail(invoice)).resolves.toMatchObject({ outstanding: 0 });
  });

  it("allows an absent payment and empty methods", async () => {
    reply(null);
    await expect(readSupplierPayment(input)).resolves.toBeNull();
    reply([]);
    await expect(readSupplierMethods(invoice)).resolves.toEqual([]);
  });

  it.each([
    { ...draft, invoice: "PINV-2" },
    { ...draft, docstatus: 2 },
    { ...draft, outstanding: 0 },
    { ...submitted, outstanding: null },
    { ...draft, qty: "4" },
    { ...draft, can_submit: 1 },
    { ...draft, extra: true },
  ])("rejects mismatched or malformed detail: %j", async (result) => {
    reply(result);
    await expect(readSupplierInvoiceDetail(invoice)).rejects.toMatchObject({ kind: "unavailable" });
  });

  it.each([draft, { ...submitted, modified: draft.modified }, { ...submitted, invoice: "PINV-2" }])(
    "treats unconfirmed submit as uncertain",
    async (result) => {
      reply(result);
      await expect(submitSupplierInvoice(submitInput)).rejects.toMatchObject({ kind: "uncertain" });
      expect(mocks.request).toHaveBeenCalledTimes(1);
    },
  );

  it.each([{ ...method }, [{ method: "Cash" }], [{ ...method, extra: true }]])(
    "rejects a malformed methods result",
    async (result) => {
      reply(result);
      await expect(readSupplierMethods(invoice)).rejects.toMatchObject({ kind: "unavailable" });
    },
  );

  it.each([
    { ...payment, invoice: "PINV-2" },
    { ...payment, modified: input.modified },
    { ...payment, account: "Other" },
    { ...payment, method: "Bank" },
    { ...payment, amount: 99 },
    { ...payment, date: "2026-12-08" },
    { ...payment, reference: "Other" },
    { ...payment, payment: null },
    { ...payment, outstanding: "0" },
    { ...payment, extra: true },
  ])("rejects unconfirmed payment: %j", async (result) => {
    reply(result);
    await expect(paySupplier(input)).rejects.toMatchObject({ kind: "uncertain" });
    await expect(readSupplierPayment(input)).rejects.toMatchObject({ kind: "unavailable" });
    expect(mocks.request).toHaveBeenCalledTimes(2);
  });

  it("rejects malformed input before dispatch", async () => {
    await expect(paySupplier({ ...input, date: "2026-02-30" })).rejects.toMatchObject({ kind: "rejected" });
    await expect(readSupplierPayment({ ...input, amount: Infinity })).rejects.toMatchObject({ kind: "rejected" });
    expect(mocks.request).not.toHaveBeenCalled();
  });

  it.each(["STALE_VERSION", "OPERATION_CONFLICT"])("rejects exact conflict %s", async (code) => {
    mocks.request.mockResolvedValue(raw(409, { code }));
    await expect(paySupplier(input)).rejects.toMatchObject({ kind: "rejected" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it("keeps ambiguous conflicts and lost writes uncertain without replay", async () => {
    mocks.request.mockResolvedValueOnce(raw(409, { message: { code: "STALE_VERSION" } }));
    await expect(submitSupplierInvoice(submitInput)).rejects.toMatchObject({ kind: "uncertain" });
    mocks.request.mockRejectedValueOnce(new Error("lost"));
    await expect(paySupplier(input)).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(2);
  });

  it("denies a missing CSRF token or stale context before dispatch", async () => {
    mocks.token.mockReturnValue(null);
    const error = await paySupplier(input).catch((cause) => cause);
    expect(error).toBeInstanceOf(SupplierSettlementError);
    expect(error).toMatchObject({ kind: "denied" });
    mocks.token.mockReturnValue("csrf");
    mocks.current.mockReturnValue(false);
    await expect(readSupplierMethods(invoice)).rejects.toMatchObject({ kind: "denied" });
    expect(mocks.request).not.toHaveBeenCalled();
  });

  it("discards late results when CSRF or session changes while reading response", async () => {
    mocks.request.mockResolvedValueOnce({
      status: 200,
      ok: true,
      json: async () => {
        mocks.token.mockReturnValue("rotated");
        return { message: payment };
      },
    });
    await expect(paySupplier(input)).rejects.toMatchObject({ kind: "uncertain" });
    mocks.request.mockResolvedValueOnce({
      status: 200,
      ok: true,
      json: async () => {
        mocks.current.mockReturnValue(false);
        return { message: submitted };
      },
    });
    await expect(readSupplierInvoiceDetail(invoice)).rejects.toMatchObject({ kind: "unavailable" });
    expect(mocks.request).toHaveBeenCalledTimes(2);
  });
});

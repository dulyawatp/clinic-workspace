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
  PoReceiptError,
  previewPoReceipt,
  readPoReceipt,
  savePoReceipt,
  submitPoReceipt,
  type PoReceiptBase,
  type PoReceiptInput,
} from "./po-receipts";

const response = (status: number, message: unknown) => ({
  status,
  ok: status >= 200 && status < 300,
  json: vi.fn().mockResolvedValue({ message }),
});

const raw = (status: number, body: unknown) => ({
  status,
  ok: status >= 200 && status < 300,
  json: vi.fn().mockResolvedValue(body),
});

const base: PoReceiptBase = {
  purchase_order: "PO-1",
  purchase_order_item: "PO-ROW-1",
  po_modified: "2026-12-07 10:00:00",
  company: "CLINIC-A",
  supplier: "SUP-1",
  item_code: "MED-1",
};

const input: PoReceiptInput = {
  ...base,
  supplier_delivery_note: "DN-1",
  qty: 2,
  warehouse: "MAIN",
};

const previewed = {
  ...base,
  supplier_delivery_note: null,
  name: null,
  modified: null,
  docstatus: 0 as const,
  qty: 5,
  warehouse: "MAIN",
  uom: "Nos",
  can_submit: false,
};
const manual = { ...previewed, batch_mode: "manual", rate: 10, currency: "THB" };

const saved = {
  ...input,
  name: "PR-1",
  modified: "2026-12-07 11:00:00",
  docstatus: 0 as const,
  uom: "Nos",
  can_submit: true,
};

const submitted = {
  ...saved,
  modified: "2026-12-07 12:00:00",
  docstatus: 1 as const,
  can_submit: false,
};

beforeEach(() => {
  vi.clearAllMocks();
  mocks.current.mockReturnValue(true);
  mocks.token.mockReturnValue("csrf");
});

describe("native purchase-order receipt transport", () => {
  it("previews a receipt from the flat base fields with three nulls and the mapped remaining quantity", async () => {
    mocks.request.mockResolvedValue(response(200, previewed));
    const signal = new AbortController().signal;

    await expect(previewPoReceipt(base, signal)).resolves.toEqual(previewed);
    expect(mocks.request).toHaveBeenCalledTimes(1);
    const [method, init] = mocks.request.mock.calls[0]!;
    expect(method).toBe("clinic_ui.api.po_receipts.preview");
    expect(init).toMatchObject({
      method: "POST",
      mode: "same-origin",
      redirect: "error",
      signal,
      headers: { "content-type": "application/json", "X-Frappe-CSRF-Token": "csrf" },
    });
    expect(JSON.parse(init.body)).toEqual(base);
  });

  it("previews a manual lot receipt for the exact selected child with mapped price and currency", async () => {
    const selected = { ...base, purchase_order_item: "PO-ROW-2" };
    const mapped = { ...manual, ...selected, warehouse: "MAPPED" };
    mocks.request.mockResolvedValue(response(200, mapped));

    await expect(previewPoReceipt(selected)).resolves.toEqual(mapped);
    expect(mocks.request).toHaveBeenCalledTimes(1);
    expect(JSON.parse(mocks.request.mock.calls[0]?.[1].body ?? "null")).toEqual(selected);
  });

  it.each([
    { batch_mode: "automatic" },
    { rate: undefined },
    { rate: "10" },
    { rate: 0 },
    { rate: Infinity },
    { currency: undefined },
    { currency: " THB" },
    { purchase_order_item: "PO-ROW-2" },
    { surprise: true },
  ])("refuses malformed or mismatched manual previews (%j)", async (overrides) => {
    mocks.request.mockResolvedValue(response(200, { ...manual, ...overrides }));
    await expect(previewPoReceipt(base)).rejects.toMatchObject({ kind: "unavailable" });
  });

  it("does not accept manual fields in an automatic save response", async () => {
    mocks.request.mockResolvedValue(response(200, { ...saved, batch_mode: "manual", rate: 10, currency: "THB" }));
    await expect(savePoReceipt(input)).rejects.toMatchObject({ kind: "uncertain" });
  });

  it.each([
    ["a non-null delivery note", { ...previewed, supplier_delivery_note: "DN-1" }],
    ["a named draft", { ...previewed, name: "PR-1" }],
    ["a modified timestamp", { ...previewed, modified: "2026-12-07 11:00:00" }],
    ["a submitted status", { ...previewed, docstatus: 1 }],
    ["an actionable flag", { ...previewed, can_submit: true }],
    ["a zero quantity", { ...previewed, qty: 0 }],
    ["a non-finite quantity", { ...previewed, qty: Infinity }],
    ["another purchase order", { ...previewed, purchase_order: "PO-2" }],
    ["another company", { ...previewed, company: "CLINIC-B" }],
    ["another supplier", { ...previewed, supplier: "SUP-2" }],
    ["another item", { ...previewed, item_code: "MED-2" }],
    ["another po version", { ...previewed, po_modified: "2026-12-07 10:30:00" }],
    ["another line", { ...previewed, purchase_order_item: "PO-ROW-2" }],
    ["a stray field", { ...previewed, rate: 10 }],
    ["a missing field", (() => { const { uom: _uom, ...rest } = previewed; return rest; })()],
  ])("refuses a preview containing %s", async (_label, message) => {
    mocks.request.mockResolvedValue(response(200, message));
    await expect(previewPoReceipt(base)).rejects.toMatchObject({ kind: "unavailable" });
  });

  it("saves one receipt with the flat input and returns the exact named draft", async () => {
    mocks.request.mockResolvedValue(response(200, saved));

    await expect(savePoReceipt(input)).resolves.toEqual(saved);
    expect(mocks.request).toHaveBeenCalledTimes(1);
    const [method, init] = mocks.request.mock.calls[0]!;
    expect(method).toBe("clinic_ui.api.po_receipts.save");
    expect(init).toMatchObject({
      method: "POST",
      mode: "same-origin",
      redirect: "error",
      headers: { "content-type": "application/json", "X-Frappe-CSRF-Token": "csrf" },
    });
    expect(JSON.parse(init.body)).toEqual(input);
  });
  it("keeps the mapped 5 separate from the entered 6 and propagates native submit rejection", async () => {
    const entered = { ...input, qty: 6 };
    const reviewed = { ...saved, qty: entered.qty };
    const request = { ...entered, name: reviewed.name, modified: reviewed.modified };
    mocks.request.mockResolvedValueOnce(response(200, previewed))
      .mockResolvedValueOnce(response(200, reviewed))
      .mockResolvedValueOnce(response(422, { exception: "private traceback" }));
    await expect(previewPoReceipt(base)).resolves.toMatchObject({ qty: 5 });
    await expect(savePoReceipt(entered)).resolves.toEqual(reviewed);
    await expect(submitPoReceipt(request)).rejects.toMatchObject({ kind: "rejected" });
    expect(mocks.request.mock.calls.map(([method, init]) => [method, JSON.parse(init.body)])).toEqual([
      ["clinic_ui.api.po_receipts.preview", base],
      ["clinic_ui.api.po_receipts.save", entered],
      ["clinic_ui.api.po_receipts.submit", request],
    ]);
  });
  it("classifies the exact native 417 submit response without exposing raw text", async () => {
    mocks.request.mockResolvedValueOnce(new Response(' { "code": "OVER_RECEIPT_ALLOWANCE" }\n', { status: 417 }));
    await expect(submitPoReceipt({ ...input, name: saved.name, modified: saved.modified }))
      .rejects.toMatchObject({ kind: "rejected", reason: "OVER_RECEIPT_ALLOWANCE", message: "rejected" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });
  it.each([
    [417, '{"code":"OVER_RECEIPT_ALLOWANCE","message":"private traceback"}', "rejected"],
    [417, '{"code":"OTHER","code":"OVER_RECEIPT_ALLOWANCE"}', "rejected"],
    [417, '{"message":{"code":"OVER_RECEIPT_ALLOWANCE"}}', "rejected"],
    [417, '{"code":"OVER_RECEIPT_ALLOWANCE"', "rejected"],
    [417, "", "rejected"],
    [422, '{"code":"OVER_RECEIPT_ALLOWANCE"}', "rejected"],
    [403, '{"code":"OVER_RECEIPT_ALLOWANCE"}', "denied"],
    [500, '{"code":"OVER_RECEIPT_ALLOWANCE"}', "uncertain"],
  ])("keeps %s with body %j on the existing submit fallback", async (status, body, kind) => {
    mocks.request.mockResolvedValueOnce(new Response(body, { status }));
    const pending = submitPoReceipt({ ...input, name: saved.name, modified: saved.modified });
    await expect(pending).rejects.toMatchObject({ kind });
    await expect(pending).rejects.not.toHaveProperty("reason", "OVER_RECEIPT_ALLOWANCE");
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });
  it.each([
    () => savePoReceipt(input),
    () => previewPoReceipt(base),
    () => readPoReceipt(input),
  ])("does not expose the specific 417 reason from a non-submit endpoint", async (request) => {
    mocks.request.mockResolvedValueOnce(new Response('{"code":"OVER_RECEIPT_ALLOWANCE"}', { status: 417 }));
    const pending = request();
    await expect(pending).rejects.toMatchObject({ kind: "rejected" });
    await expect(pending).rejects.not.toHaveProperty("reason", "OVER_RECEIPT_ALLOWANCE");
  });
  it("keeps a submit uncertain if context changes during the 417 body read", async () => {
    const text = vi.fn(async () => {
      mocks.current.mockReturnValue(false);
      return '{"code":"OVER_RECEIPT_ALLOWANCE"}';
    });
    mocks.request.mockResolvedValueOnce({ status: 417, ok: false, text });
    await expect(submitPoReceipt({ ...input, name: saved.name, modified: saved.modified }))
      .rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["a null name", { ...saved, name: null }],
    ["a temporary name", { ...saved, name: "new-1" }],
    ["a null modified", { ...saved, modified: null }],
    ["a submitted status", { ...saved, docstatus: 1 }],
    ["a changed quantity", { ...saved, qty: 3 }],
    ["a changed warehouse", { ...saved, warehouse: "OTHER" }],
    ["a changed delivery note", { ...saved, supplier_delivery_note: "DN-2" }],
    ["a changed line", { ...saved, purchase_order_item: "PO-ROW-2" }],
    ["a non-boolean action flag", { ...saved, can_submit: "yes" }],
    ["an extra field", { ...saved, version: "abc" }],
  ])("treats a save response containing %s as uncertain", async (_label, message) => {
    mocks.request.mockResolvedValue(response(200, message));
    await expect(savePoReceipt(input)).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it("treats a lost or unreadable save response as uncertain and never retries", async () => {
    mocks.request.mockRejectedValueOnce(new Error("socket closed"));
    await expect(savePoReceipt(input)).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(1);

    mocks.request.mockResolvedValueOnce({
      status: 200,
      ok: true,
      json: vi.fn().mockRejectedValue(new Error("bad json")),
    });
    await expect(savePoReceipt(input)).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(2);
  });

  it("submits the exact saved name and version and returns the posted receipt with a newer modified", async () => {
    mocks.request.mockResolvedValue(response(200, submitted));
    const request = { ...input, name: saved.name, modified: saved.modified };

    await expect(submitPoReceipt(request)).resolves.toEqual(submitted);
    expect(mocks.request).toHaveBeenCalledTimes(1);
    const [method, init] = mocks.request.mock.calls[0]!;
    expect(method).toBe("clinic_ui.api.po_receipts.submit");
    expect(init).toMatchObject({ method: "POST", mode: "same-origin", redirect: "error" });
    expect(JSON.parse(init.body)).toEqual(request);
  });

  it.each([
    ["an unchanged modified", { ...submitted, modified: saved.modified }],
    ["a changed po version", { ...submitted, po_modified: "2026-12-07 11:30:00" }],
    ["a draft status", { ...submitted, docstatus: 0 }],
    ["another name", { ...submitted, name: "PR-2" }],
    ["a still-actionable flag", { ...submitted, can_submit: true }],
    ["a changed delivery note", { ...submitted, supplier_delivery_note: "DN-2" }],
    ["a null modified", { ...submitted, modified: null }],
  ])("treats a submit response with %s as uncertain", async (_label, message) => {
    mocks.request.mockResolvedValue(response(200, message));
    await expect(submitPoReceipt({ ...input, name: saved.name, modified: saved.modified }))
      .rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it("reads an absent receipt as null and a present receipt with exact identity and delivery", async () => {
    const delivery = { ...base, supplier_delivery_note: "DN-1" };
    mocks.request.mockResolvedValue(response(200, null));
    await expect(readPoReceipt(delivery)).resolves.toBeNull();

    mocks.request.mockResolvedValue(response(200, saved));
    await expect(readPoReceipt(delivery)).resolves.toEqual(saved);
    const [method, init] = mocks.request.mock.calls[1]!;
    expect(method).toBe("clinic_ui.api.po_receipts.status");
    expect(init).toMatchObject({ method: "POST", mode: "same-origin", redirect: "error" });
    expect(JSON.parse(init.body)).toEqual(delivery);
  });

  it("allows the status po version to change after submit while requiring exact identity and delivery", async () => {
    mocks.request.mockResolvedValue(response(200, {
      ...submitted,
      po_modified: "2026-12-08 09:00:00",
    }));
    await expect(readPoReceipt(input)).resolves.toMatchObject({
      po_modified: "2026-12-08 09:00:00",
      docstatus: 1,
    });
  });

  it.each([
    ["another purchase order", { ...submitted, purchase_order: "PO-2" }],
    ["another line", { ...submitted, purchase_order_item: "PO-ROW-2" }],
    ["another company", { ...submitted, company: "CLINIC-B" }],
    ["another supplier", { ...submitted, supplier: "SUP-2" }],
    ["another item", { ...submitted, item_code: "MED-2" }],
    ["another delivery note", { ...submitted, supplier_delivery_note: "DN-2" }],
    ["a null name", { ...submitted, name: null }],
    ["a null modified", { ...submitted, modified: null }],
    ["a non-boolean action flag", { ...submitted, can_submit: 1 }],
    ["an extra field", { ...submitted, rate: 1 }],
  ])("refuses a status response with %s", async (_label, message) => {
    mocks.request.mockResolvedValue(response(200, message));
    await expect(readPoReceipt(input)).rejects.toMatchObject({ kind: "unavailable" });
  });

  it("classifies denied, rejected and unavailable responses without leaking server text", async () => {
    mocks.request.mockResolvedValue(response(403, { exception: "private traceback" }));
    const denied = await previewPoReceipt(base).catch((error) => error);
    expect(denied).toBeInstanceOf(PoReceiptError);
    expect(denied.kind).toBe("denied");
    expect(String(denied)).not.toContain("private traceback");

    mocks.request.mockResolvedValue(response(422, { exception: "private traceback" }));
    await expect(savePoReceipt(input)).rejects.toMatchObject({ kind: "rejected" });

    mocks.request.mockResolvedValue(response(500, { exception: "private traceback" }));
    await expect(readPoReceipt(input)).rejects.toMatchObject({ kind: "unavailable" });

    mocks.request.mockResolvedValue(response(500, {}));
    await expect(submitPoReceipt({ ...input, name: saved.name, modified: saved.modified }))
      .rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(4);
  });

  it.each([
    ["save", "STALE_VERSION"],
    ["save", "OPERATION_CONFLICT"],
  ])("treats the exact gateway 409 code as rejected (%s/%s)", async (action, code) => {
    mocks.request.mockResolvedValue(raw(409, { code }));
    if (action === "save") {
      await expect(savePoReceipt(input)).rejects.toMatchObject({ kind: "rejected" });
    } else {
      await expect(previewPoReceipt(base)).rejects.toMatchObject({ kind: "rejected" });
    }
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it("treats exact stale and conflict 409 bodies as rejected on submit and reads", async () => {
    const request = { ...input, name: saved.name, modified: saved.modified };
    mocks.request.mockResolvedValue(raw(409, { code: "STALE_VERSION" }));
    await expect(submitPoReceipt(request)).rejects.toMatchObject({ kind: "rejected" });

    mocks.request.mockResolvedValue(raw(409, { code: "OPERATION_CONFLICT" }));
    await expect(submitPoReceipt(request)).rejects.toMatchObject({ kind: "rejected" });

    mocks.request.mockResolvedValue(raw(409, { code: "STALE_VERSION" }));
    await expect(previewPoReceipt(base)).rejects.toMatchObject({ kind: "rejected" });

    mocks.request.mockResolvedValue(raw(409, { code: "OPERATION_CONFLICT" }));
    await expect(readPoReceipt({ ...base, supplier_delivery_note: "DN-1" }))
      .rejects.toMatchObject({ kind: "rejected" });
    expect(mocks.request).toHaveBeenCalledTimes(4);
  });

  it.each([
    ["status fallback code", { code: "CONFLICT_STALE" }],
    ["another sanitized write code", { code: "WRITE_LOCKED" }],
    ["a wrapped code", { message: { code: "STALE_VERSION" } }],
    ["a stray field", { code: "STALE_VERSION", message: "stale" }],
    ["an empty object", {}],
    ["a string body", "STALE_VERSION"],
    ["a forged code without confirmation", { code: "STALE_VERSION", traceback: "x" }],
  ])("keeps an ambiguous 409 write (%s) uncertain without retrying", async (_label, body) => {
    const request = { ...input, name: saved.name, modified: saved.modified };
    mocks.request.mockResolvedValue(raw(409, body));
    await expect(savePoReceipt(input)).rejects.toMatchObject({ kind: "uncertain" });
    await expect(submitPoReceipt(request)).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(2);
  });

  it("keeps an unreadable or malformed 409 body uncertain on writes and unavailable on reads", async () => {
    const request = { ...input, name: saved.name, modified: saved.modified };
    mocks.request.mockResolvedValueOnce({
      status: 409,
      ok: false,
      json: vi.fn().mockRejectedValue(new Error("bad json")),
    });
    await expect(savePoReceipt(input)).rejects.toMatchObject({ kind: "uncertain" });

    mocks.request.mockResolvedValueOnce(raw(409, { code: "STALE_VERSION" }));
    await expect(submitPoReceipt(request)).rejects.toMatchObject({ kind: "rejected" });

    mocks.request.mockResolvedValueOnce(raw(409, { code: "CONFLICT_STALE" }));
    await expect(previewPoReceipt(base)).rejects.toMatchObject({ kind: "unavailable" });

    mocks.request.mockResolvedValueOnce(raw(409, { message: { code: "STALE_VERSION" } }));
    await expect(readPoReceipt({ ...base, supplier_delivery_note: "DN-1" }))
      .rejects.toMatchObject({ kind: "unavailable" });
    expect(mocks.request).toHaveBeenCalledTimes(4);
  });

  it("never returns a confirmed conflict as handled after the session changes mid-body-read", async () => {
    let finish: (value: unknown) => void = () => {};
    mocks.request.mockResolvedValue({
      status: 409,
      ok: false,
      json: () => new Promise((resolve) => { finish = resolve; }),
    });
    const pending = savePoReceipt(input);
    await vi.waitFor(() => expect(mocks.request).toHaveBeenCalledTimes(1));
    mocks.current.mockReturnValue(false);
    finish({ code: "STALE_VERSION" });
    await expect(pending).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it("does not dispatch writes without a token or when the bound session is stale", async () => {
    mocks.token.mockReturnValue(null);
    await expect(savePoReceipt(input)).rejects.toMatchObject({ kind: "denied" });
    expect(mocks.request).not.toHaveBeenCalled();

    mocks.token.mockReturnValue("csrf");
    mocks.current.mockReturnValue(false);
    await expect(previewPoReceipt(base)).rejects.toMatchObject({ kind: "denied" });
    expect(mocks.request).not.toHaveBeenCalled();
  });

  it("never returns a write result after the session changes mid-flight", async () => {
    let finish: (value: unknown) => void = () => {};
    mocks.request.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const pending = submitPoReceipt({ ...input, name: saved.name, modified: saved.modified });
    await vi.waitFor(() => expect(mocks.request).toHaveBeenCalledTimes(1));
    mocks.current.mockReturnValue(false);
    finish(response(200, submitted));
    await expect(pending).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it("never returns a read result after the session csrf rotates mid-flight", async () => {
    let finish: (value: unknown) => void = () => {};
    mocks.request.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const pending = readPoReceipt(input);
    await vi.waitFor(() => expect(mocks.request).toHaveBeenCalledTimes(1));
    mocks.token.mockReturnValue("rotated-csrf");
    finish(response(200, saved));
    await expect(pending).rejects.toMatchObject({ kind: "unavailable" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["blank purchase order", { ...base, purchase_order: " " }],
    ["blank line", { ...base, purchase_order_item: "" }],
    ["blank po version", { ...base, po_modified: "" }],
    ["blank company", { ...base, company: "" }],
    ["blank supplier", { ...base, supplier: "" }],
    ["blank item", { ...base, item_code: "" }],
    ["control characters", { ...base, supplier: "SUP\u0000" }],
  ])("rejects %s before dispatch", async (_label, invalid) => {
    await expect(previewPoReceipt(invalid)).rejects.toMatchObject({ kind: "rejected" });
    await expect(savePoReceipt({ ...input, ...invalid })).rejects.toMatchObject({ kind: "rejected" });
    await expect(readPoReceipt({ ...input, ...invalid })).rejects.toMatchObject({ kind: "rejected" });
    expect(mocks.request).not.toHaveBeenCalled();
  });

  it("rejects invalid save and submit inputs before dispatch", async () => {
    await expect(savePoReceipt({ ...input, supplier_delivery_note: "" }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(savePoReceipt({ ...input, warehouse: " " }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(savePoReceipt({ ...input, qty: 0 }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(savePoReceipt({ ...input, qty: Number.NaN }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(savePoReceipt({ ...input, qty: Infinity }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(submitPoReceipt({ ...input, name: "", modified: saved.modified }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(submitPoReceipt({ ...input, name: "new-1", modified: saved.modified }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(submitPoReceipt({ ...input, name: saved.name, modified: " " }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(readPoReceipt({ ...base, supplier_delivery_note: "" }))
      .rejects.toMatchObject({ kind: "rejected" });
    expect(mocks.request).not.toHaveBeenCalled();
  });
});

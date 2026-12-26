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
  SupplierInvoiceError,
  previewSupplierInvoice,
  readSupplierInvoice,
  saveSupplierInvoice,
  type SupplierInvoiceInput,
  type SupplierInvoiceSource,
} from "./supplier-invoices";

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

const source: SupplierInvoiceSource = {
  receipt: "PR-1",
  receipt_modified: "2026-12-07 10:00:00",
};

const input: SupplierInvoiceInput = {
  ...source,
  receipt_item: "PR-ROW-1",
  company: "CLINIC-A",
  supplier: "SUP-1",
  item_code: "MED-1",
  currency: "THB",
  qty: 4,
  rate: 25,
  grand_total: 100,
  bill_no: "INV-001",
  bill_date: "2026-12-07",
};

const previewed = {
  ...source,
  receipt_item: "PR-ROW-1",
  company: "CLINIC-A",
  supplier: "SUP-1",
  item_code: "MED-1",
  currency: "THB",
  qty: 4,
  rate: 25,
  grand_total: 100,
  bill_no: null,
  bill_date: null,
  uom: "Nos",
  name: null,
  modified: null,
  docstatus: 0 as const,
};

const saved = {
  ...input,
  uom: "Nos",
  name: "PINV-1",
  modified: "2026-12-07 11:00:00",
  docstatus: 0 as const,
};

const submitted = {
  ...saved,
  modified: "2026-12-07 12:00:00",
  docstatus: 1 as const,
};

const { receipt_item, item_code, qty, rate, ...header } = input;
const firstLine = { receipt_item, item_code, qty, rate, uom: "Nos" };
const secondLine = { receipt_item: "PR-ROW-2", item_code, qty: 2, rate: 15, uom: "Box" };
const lines = [firstLine, secondLine];
const multiInput = { ...header, items: lines };
const multiPreview = { ...multiInput, bill_no: null, bill_date: null, name: null, modified: null, docstatus: 0 };
const multiSaved = { ...multiInput, name: saved.name, modified: saved.modified, docstatus: 0 };

beforeEach(() => {
  vi.clearAllMocks();
  mocks.request.mockReset();
  mocks.current.mockReturnValue(true);
  mocks.token.mockReturnValue("csrf");
});

describe("native supplier invoice transport", () => {
  it("round-trips ordered multiline preview, save and status using all line fields", async () => {
    mocks.request.mockResolvedValueOnce(response(200, multiPreview))
      .mockResolvedValueOnce(response(200, multiSaved))
      .mockResolvedValueOnce(response(200, { ...multiSaved, docstatus: 1 }));
    await expect(previewSupplierInvoice(source)).resolves.toEqual(multiPreview);
    await expect(saveSupplierInvoice(multiInput)).resolves.toEqual(multiSaved);
    await expect(readSupplierInvoice(multiInput)).resolves.toEqual({ ...multiSaved, docstatus: 1 });
    expect(mocks.request.mock.calls.map(([method, init]) => [method, JSON.parse(init.body)])).toEqual([
      ["clinic_ui.api.supplier_invoices.preview", source],
      ["clinic_ui.api.supplier_invoices.save", multiInput],
      ["clinic_ui.api.supplier_invoices.status", multiInput],
    ]);
  });

  it("does not cap the number of native invoice lines", async () => {
    const items = Array.from({ length: 101 }, (_, index) => ({ ...firstLine, receipt_item: `PR-ROW-${index + 1}` }));
    mocks.request.mockResolvedValueOnce(response(200, { ...multiPreview, items }));
    await expect(previewSupplierInvoice(source)).resolves.toEqual({ ...multiPreview, items });
  });

  it.each([
    ["only one item", { ...multiPreview, items: lines.slice(0, 1) }],
    ["mixed cardinality", { ...multiPreview, rate: 10 }],
    ["duplicate receipt line", { ...multiPreview, items: [lines[0], { ...lines[1], receipt_item }] }],
    ["invalid second quantity", { ...multiPreview, items: [lines[0], { ...lines[1], qty: Infinity }] }],
    ["missing second UOM", { ...multiPreview, items: [lines[0], { ...lines[1], uom: undefined }] }],
    ["extra nested key", { ...multiPreview, items: [lines[0], { ...lines[1], warehouse: "Store" }] }],
  ])("rejects a malformed multiline preview with %s", async (_, message) => {
    mocks.request.mockResolvedValueOnce(response(200, message));
    await expect(previewSupplierInvoice(source)).rejects.toMatchObject({ kind: "unavailable" });
  });

  it("rejects malformed multiline input without dispatching a write", async () => {
    const malformed = { ...multiInput, items: [firstLine, { ...secondLine, rate: 0 }] };
    const mixed = { ...multiInput, qty };
    await expect(saveSupplierInvoice(malformed)).rejects.toMatchObject({ kind: "rejected" });
    await expect(saveSupplierInvoice(mixed)).rejects.toMatchObject({ kind: "rejected" });
    expect(mocks.request).not.toHaveBeenCalled();
  });

  it.each([
    ["changed UOM", [lines[0], { ...lines[1], uom: "Bag" }]],
    ["changed amount", [lines[0], { ...lines[1], rate: 16 }]],
    ["changed receipt line", [lines[0], { ...lines[1], receipt_item: "PR-ROW-3" }]],
    ["reordered lines", [...lines].reverse()],
  ])("does not confirm a multiline save or status with %s", async (_, items) => {
    mocks.request.mockResolvedValue(response(200, { ...multiSaved, items }));
    await expect(saveSupplierInvoice(multiInput)).rejects.toMatchObject({ kind: "uncertain" });
    await expect(readSupplierInvoice(multiInput)).rejects.toMatchObject({ kind: "unavailable" });
    expect(mocks.request).toHaveBeenCalledTimes(2);
  });

  it("previews a supplier invoice from the flat source with four nulls", async () => {
    mocks.request.mockResolvedValue(response(200, previewed));
    const signal = new AbortController().signal;

    await expect(previewSupplierInvoice(source, signal)).resolves.toEqual(previewed);
    expect(mocks.request).toHaveBeenCalledTimes(1);
    const [method, init] = mocks.request.mock.calls[0]!;
    expect(method).toBe("clinic_ui.api.supplier_invoices.preview");
    expect(init).toMatchObject({
      method: "POST",
      mode: "same-origin",
      redirect: "error",
      signal,
      headers: { "content-type": "application/json", "X-Frappe-CSRF-Token": "csrf" },
    });
    expect(JSON.parse(init.body)).toEqual(source);
  });

  it.each([
    ["a non-null bill number", { ...previewed, bill_no: "INV-001" }],
    ["a non-null bill date", { ...previewed, bill_date: "2026-12-07" }],
    ["a named draft", { ...previewed, name: "PINV-1" }],
    ["a modified timestamp", { ...previewed, modified: "2026-12-07 11:00:00" }],
    ["a submitted status", { ...previewed, docstatus: 1 }],
    ["a zero quantity", { ...previewed, qty: 0 }],
    ["a non-finite quantity", { ...previewed, qty: Infinity }],
    ["a zero rate", { ...previewed, rate: 0 }],
    ["a negative total", { ...previewed, grand_total: -1 }],
    ["another receipt", { ...previewed, receipt: "PR-2" }],
    ["another receipt version", { ...previewed, receipt_modified: "2026-12-07 10:30:00" }],
    ["a blank receipt line", { ...previewed, receipt_item: "" }],
    ["a blank company", { ...previewed, company: " " }],
    ["a blank supplier", { ...previewed, supplier: "" }],
    ["a blank item", { ...previewed, item_code: "" }],
    ["a blank currency", { ...previewed, currency: "" }],
    ["a blank uom", { ...previewed, uom: " " }],
    ["a stray field", { ...previewed, site: "clinic" }],
    ["a missing field", (() => { const { uom: _uom, ...rest } = previewed; return rest; })()],
  ])("refuses a preview containing %s", async (_label, message) => {
    mocks.request.mockResolvedValue(response(200, message));
    await expect(previewSupplierInvoice(source)).rejects.toMatchObject({ kind: "unavailable" });
  });

  it("saves one supplier invoice with the flat input and returns the exact named draft", async () => {
    mocks.request.mockResolvedValue(response(200, saved));

    await expect(saveSupplierInvoice(input)).resolves.toEqual(saved);
    expect(mocks.request).toHaveBeenCalledTimes(1);
    const [method, init] = mocks.request.mock.calls[0]!;
    expect(method).toBe("clinic_ui.api.supplier_invoices.save");
    expect(init).toMatchObject({
      method: "POST",
      mode: "same-origin",
      redirect: "error",
      headers: { "content-type": "application/json", "X-Frappe-CSRF-Token": "csrf" },
    });
    expect(JSON.parse(init.body)).toEqual(input);
  });

  it.each([
    ["a null name", { ...saved, name: null }],
    ["a temporary name", { ...saved, name: "new-1" }],
    ["a null modified", { ...saved, modified: null }],
    ["a submitted status", { ...saved, docstatus: 1 }],
    ["a null bill number", { ...saved, bill_no: null }],
    ["a null bill date", { ...saved, bill_date: null }],
    ["an invalid bill date", { ...saved, bill_date: "2026-02-30" }],
    ["a changed receipt", { ...saved, receipt: "PR-2" }],
    ["a changed receipt version", { ...saved, receipt_modified: "2026-12-07 10:30:00" }],
    ["a changed receipt line", { ...saved, receipt_item: "PR-ROW-2" }],
    ["a changed company", { ...saved, company: "CLINIC-B" }],
    ["a changed supplier", { ...saved, supplier: "SUP-2" }],
    ["a changed item", { ...saved, item_code: "MED-2" }],
    ["a changed currency", { ...saved, currency: "USD" }],
    ["a changed quantity", { ...saved, qty: 5 }],
    ["a changed rate", { ...saved, rate: 26 }],
    ["a changed total", { ...saved, grand_total: 104 }],
    ["a changed bill number", { ...saved, bill_no: "INV-002" }],
    ["a changed bill date", { ...saved, bill_date: "2026-12-08" }],
    ["a non-string uom", { ...saved, uom: 1 }],
    ["an extra field", { ...saved, children: [] }],
    ["a missing field", (() => { const { uom: _uom, ...rest } = saved; return rest; })()],
  ])("treats a save response containing %s as uncertain", async (_label, message) => {
    mocks.request.mockResolvedValue(response(200, message));
    await expect(saveSupplierInvoice(input)).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it("treats a lost or unreadable save response as uncertain and never retries", async () => {
    mocks.request.mockRejectedValueOnce(new Error("socket closed"));
    await expect(saveSupplierInvoice(input)).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(1);

    mocks.request.mockResolvedValueOnce({
      status: 200,
      ok: true,
      json: vi.fn().mockRejectedValue(new Error("bad json")),
    });
    await expect(saveSupplierInvoice(input)).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(2);
  });

  it("matches the dispatched save fields even if the caller later mutates its input", async () => {
    const editable = { ...input };
    mocks.request.mockResolvedValue(response(200, { ...saved, bill_no: "INV-002" }));
    const pending = saveSupplierInvoice(editable);
    editable.bill_no = "INV-002";
    await expect(pending).rejects.toMatchObject({ kind: "uncertain" });
  });

  it("reads an absent invoice as null and a present invoice by flat input", async () => {
    mocks.request.mockResolvedValue(response(200, null));
    await expect(readSupplierInvoice(input)).resolves.toBeNull();

    mocks.request.mockResolvedValue(response(200, saved));
    await expect(readSupplierInvoice(input)).resolves.toEqual(saved);
    const [method, init] = mocks.request.mock.calls[1]!;
    expect(method).toBe("clinic_ui.api.supplier_invoices.status");
    expect(init).toMatchObject({ method: "POST", mode: "same-origin", redirect: "error" });
    expect(JSON.parse(init.body)).toEqual(input);
  });

  it("accepts a submitted status response with exact request fields", async () => {
    mocks.request.mockResolvedValue(response(200, submitted));
    await expect(readSupplierInvoice(input)).resolves.toEqual(submitted);
  });

  it.each([
    ["a null name", { ...submitted, name: null }],
    ["a temporary name", { ...submitted, name: "new-1" }],
    ["a null modified", { ...submitted, modified: null }],
    ["a null bill number", { ...submitted, bill_no: null }],
    ["a null bill date", { ...submitted, bill_date: null }],
    ["another receipt", { ...submitted, receipt: "PR-2" }],
    ["another receipt version", { ...submitted, receipt_modified: "2026-12-07 10:30:00" }],
    ["another receipt line", { ...submitted, receipt_item: "PR-ROW-2" }],
    ["another company", { ...submitted, company: "CLINIC-B" }],
    ["another supplier", { ...submitted, supplier: "SUP-2" }],
    ["another item", { ...submitted, item_code: "MED-2" }],
    ["another currency", { ...submitted, currency: "USD" }],
    ["another quantity", { ...submitted, qty: 5 }],
    ["another rate", { ...submitted, rate: 26 }],
    ["another total", { ...submitted, grand_total: 104 }],
    ["another bill number", { ...submitted, bill_no: "INV-002" }],
    ["another bill date", { ...submitted, bill_date: "2026-12-08" }],
    ["an extra field", { ...submitted, site: "clinic" }],
  ])("refuses a status response with %s", async (_label, message) => {
    mocks.request.mockResolvedValue(response(200, message));
    await expect(readSupplierInvoice(input)).rejects.toMatchObject({ kind: "unavailable" });
  });

  it("classifies denied, rejected and unavailable responses without leaking server text", async () => {
    mocks.request.mockResolvedValue(response(403, { exception: "private traceback" }));
    const denied = await previewSupplierInvoice(source).catch((error) => error);
    expect(denied).toBeInstanceOf(SupplierInvoiceError);
    expect(denied.kind).toBe("denied");
    expect(String(denied)).not.toContain("private traceback");

    mocks.request.mockResolvedValue(response(422, { exception: "private traceback" }));
    await expect(saveSupplierInvoice(input)).rejects.toMatchObject({ kind: "rejected" });

    mocks.request.mockResolvedValue(response(500, { exception: "private traceback" }));
    await expect(readSupplierInvoice(input)).rejects.toMatchObject({ kind: "unavailable" });

    mocks.request.mockResolvedValue(response(500, {}));
    await expect(saveSupplierInvoice(input)).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(4);
  });

  it.each([
    ["preview", "STALE_VERSION"],
    ["preview", "OPERATION_CONFLICT"],
    ["save", "STALE_VERSION"],
    ["save", "OPERATION_CONFLICT"],
    ["status", "STALE_VERSION"],
    ["status", "OPERATION_CONFLICT"],
  ])("treats the exact gateway 409 code as rejected (%s/%s)", async (action, code) => {
    mocks.request.mockResolvedValue(raw(409, { code }));
    if (action === "preview") {
      await expect(previewSupplierInvoice(source)).rejects.toMatchObject({ kind: "rejected" });
    } else if (action === "save") {
      await expect(saveSupplierInvoice(input)).rejects.toMatchObject({ kind: "rejected" });
    } else {
      await expect(readSupplierInvoice(input)).rejects.toMatchObject({ kind: "rejected" });
    }
    expect(mocks.request).toHaveBeenCalledTimes(1);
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
    mocks.request.mockResolvedValue(raw(409, body));
    await expect(saveSupplierInvoice(input)).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it("keeps an unreadable or malformed 409 body uncertain on writes and unavailable on reads", async () => {
    mocks.request.mockResolvedValueOnce({
      status: 409,
      ok: false,
      json: vi.fn().mockRejectedValue(new Error("bad json")),
    });
    await expect(saveSupplierInvoice(input)).rejects.toMatchObject({ kind: "uncertain" });

    mocks.request.mockResolvedValueOnce(raw(409, { code: "CONFLICT_STALE" }));
    await expect(previewSupplierInvoice(source)).rejects.toMatchObject({ kind: "unavailable" });

    mocks.request.mockResolvedValueOnce(raw(409, { message: { code: "STALE_VERSION" } }));
    await expect(readSupplierInvoice(input)).rejects.toMatchObject({ kind: "unavailable" });
    expect(mocks.request).toHaveBeenCalledTimes(3);
  });

  it("never returns a confirmed conflict as handled after the session changes mid-body-read", async () => {
    let finish: (value: unknown) => void = () => {};
    mocks.request.mockResolvedValue({
      status: 409,
      ok: false,
      json: () => new Promise((resolve) => { finish = resolve; }),
    });
    const pending = saveSupplierInvoice(input);
    await vi.waitFor(() => expect(mocks.request).toHaveBeenCalledTimes(1));
    mocks.current.mockReturnValue(false);
    finish({ code: "STALE_VERSION" });
    await expect(pending).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it("does not dispatch without a token or when the bound session is stale", async () => {
    mocks.token.mockReturnValue(null);
    await expect(saveSupplierInvoice(input)).rejects.toMatchObject({ kind: "denied" });
    expect(mocks.request).not.toHaveBeenCalled();

    mocks.token.mockReturnValue("csrf");
    mocks.current.mockReturnValue(false);
    await expect(previewSupplierInvoice(source)).rejects.toMatchObject({ kind: "denied" });
    expect(mocks.request).not.toHaveBeenCalled();
  });

  it("never returns a write result after the session changes mid-flight", async () => {
    let finish: (value: unknown) => void = () => {};
    mocks.request.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const pending = saveSupplierInvoice(input);
    await vi.waitFor(() => expect(mocks.request).toHaveBeenCalledTimes(1));
    mocks.current.mockReturnValue(false);
    finish(response(200, saved));
    await expect(pending).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it("never returns a read result after the session csrf rotates mid-flight", async () => {
    let finish: (value: unknown) => void = () => {};
    mocks.request.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const pending = readSupplierInvoice(input);
    await vi.waitFor(() => expect(mocks.request).toHaveBeenCalledTimes(1));
    mocks.token.mockReturnValue("rotated-csrf");
    finish(response(200, saved));
    await expect(pending).rejects.toMatchObject({ kind: "unavailable" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["blank receipt", { ...source, receipt: " " }],
    ["blank receipt version", { ...source, receipt_modified: "" }],
    ["control characters", { ...source, receipt: "PR\u0000" }],
    ["overlong receipt", { ...source, receipt: "R".repeat(141) }],
  ])("rejects %s before dispatch", async (_label, invalid) => {
    await expect(previewSupplierInvoice(invalid)).rejects.toMatchObject({ kind: "rejected" });
    expect(mocks.request).not.toHaveBeenCalled();
  });

  it("rejects invalid save and read inputs before dispatch", async () => {
    await expect(saveSupplierInvoice({ ...input, receipt_item: "" }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(saveSupplierInvoice({ ...input, company: " " }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(saveSupplierInvoice({ ...input, supplier: "SUP\u007f" }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(saveSupplierInvoice({ ...input, item_code: "" }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(saveSupplierInvoice({ ...input, currency: " " }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(saveSupplierInvoice({ ...input, qty: 0 }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(saveSupplierInvoice({ ...input, qty: Number.NaN }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(saveSupplierInvoice({ ...input, qty: Infinity }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(saveSupplierInvoice({ ...input, rate: 0 }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(saveSupplierInvoice({ ...input, grand_total: -1 }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(saveSupplierInvoice({ ...input, bill_no: "" }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(saveSupplierInvoice({ ...input, bill_date: "07/12/2026" }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(saveSupplierInvoice({ ...input, bill_date: "2026-02-30" }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(saveSupplierInvoice({ ...input, bill_date: "2026-12-07 " }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(readSupplierInvoice({ ...input, receipt: "" }))
      .rejects.toMatchObject({ kind: "rejected" });
    await expect(readSupplierInvoice({ ...input, grand_total: 0 }))
      .rejects.toMatchObject({ kind: "rejected" });
    expect(mocks.request).not.toHaveBeenCalled();
  });
});

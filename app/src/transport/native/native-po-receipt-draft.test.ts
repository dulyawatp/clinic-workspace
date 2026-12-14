import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  request: vi.fn(),
  current: vi.fn(() => true),
  token: vi.fn(() => "csrf"),
  permission: vi.fn(async () => true),
}));

vi.mock("./frappe", () => ({
  frappeRequest: mocks.request,
  FRAPPE_CSRF_HEADER: "X-Frappe-CSRF-Token",
  captureClinicRequestContext: () => () => mocks.current(),
}));
vi.mock("./session", () => ({ nativeCsrfToken: mocks.token }));
vi.mock("./purchase-permission", () => ({
  readPurchasePermission: mocks.permission,
}));

import { mapPurchaseReceiptFromOrder } from "./native-procurement-mapping";
import {
  NativePoReceiptDraftError,
  saveNativePoReceiptDraft,
} from "./native-po-receipt-draft";

const mappedReceipt = (overrides: Record<string, unknown> = {}) => ({
  doctype: "Purchase Receipt",
  name: "new-purchase-receipt-1",
  docstatus: 0,
  is_return: 0,
  supplier: "SUP-1",
  company: "Clinic Ltd",
  currency: "THB",
  items: [{
    name: "new-purchase-receipt-item-1",
    item_code: "MED-1",
    qty: 4,
    rate: 12.5,
    amount: 50,
    warehouse: "WH-DEFAULT",
    batch_no: "",
    use_serial_batch_fields: 1,
    serial_and_batch_bundle: null,
    serial_no: "",
    purchase_order: "PO-1",
    purchase_order_item: "PO-ROW-7",
  }],
  ...overrides,
});

const savedReceipt = (overrides: Record<string, unknown> = {}) => ({
  doctype: "Purchase Receipt",
  name: "MAT-PR-0001",
  modified: "2026-12-07 12:00:00",
  docstatus: 0,
  items: [{
    purchase_order: "PO-1",
    purchase_order_item: "PO-ROW-7",
    qty: 2.5,
    warehouse: "WH-RECEIVE",
    batch_no: "BATCH-1",
  }],
  ...overrides,
});

const response = (status: number, message: unknown) => ({
  status,
  ok: status >= 200 && status < 300,
  json: vi.fn().mockResolvedValue({ message }),
});

async function makeMappedDraft(document = mappedReceipt()) {
  mocks.request.mockResolvedValueOnce(response(200, document));
  return mapPurchaseReceiptFromOrder("PO-1", "PO-ROW-7");
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.current.mockReturnValue(true);
  mocks.token.mockReturnValue("csrf");
  mocks.permission.mockResolvedValue(true);
});

describe("native mapped purchase receipt draft save", () => {
  it("sends only the native mapped document with the reviewed row fields changed", async () => {
    const original = mappedReceipt();
    const draft = await makeMappedDraft(original);
    mocks.request.mockClear();
    mocks.request.mockResolvedValueOnce(response(200, savedReceipt()));

    await expect(saveNativePoReceiptDraft(draft, {
      quantity: 2.5,
      warehouse: "WH-RECEIVE",
      batch: "BATCH-1",
    })).resolves.toEqual({
      purchaseReceipt: "MAT-PR-0001",
      modified: "2026-12-07 12:00:00",
      docstatus: 0,
    });

    expect(mocks.permission).toHaveBeenCalledExactlyOnceWith(
      "Purchase Receipt", "create", undefined, undefined,
    );
    expect(mocks.request).toHaveBeenCalledExactlyOnceWith(
      "frappe.client.save",
      expect.objectContaining({
        method: "POST",
        mode: "same-origin",
        redirect: "error",
        headers: expect.objectContaining({ "X-Frappe-CSRF-Token": "csrf" }),
        body: JSON.stringify({
          doc: {
            ...original,
            items: [{
              ...original.items[0],
              qty: 2.5,
              warehouse: "WH-RECEIVE",
              batch_no: "BATCH-1",
            }],
          },
        }),
      }),
    );
    const [, init] = mocks.request.mock.calls[0]!;
    expect(init.body).not.toContain("recalculate");
    expect(mocks.request.mock.calls.every(([method]) => method === "frappe.client.save"))
      .toBe(true);
  });

  it("passes the caller signal to the exact native create permission check", async () => {
    const draft = await makeMappedDraft();
    mocks.request.mockClear();
    mocks.request.mockResolvedValueOnce(response(200, savedReceipt()));
    const signal = new AbortController().signal;

    await saveNativePoReceiptDraft(draft, {
      quantity: 2.5, warehouse: "WH-RECEIVE", batch: "BATCH-1",
    }, signal);

    expect(mocks.permission).toHaveBeenCalledExactlyOnceWith(
      "Purchase Receipt", "create", undefined, signal,
    );
    expect(mocks.request.mock.calls[0]?.[1]).toMatchObject({ signal });
  });

  it("does not send the save when native create permission is denied", async () => {
    const draft = await makeMappedDraft();
    mocks.request.mockClear();
    mocks.permission.mockResolvedValueOnce(false);

    await expect(saveNativePoReceiptDraft(draft, {
      quantity: 2.5, warehouse: "WH-RECEIVE", batch: "BATCH-1",
    })).rejects.toMatchObject({ kind: "denied" });
    expect(mocks.request).not.toHaveBeenCalled();
  });

  it("snapshots reviewed fields before the deferred permission check", async () => {
    const draft = await makeMappedDraft();
    mocks.request.mockClear();
    let resolvePermission: (permitted: boolean) => void = () => {};
    mocks.permission.mockImplementationOnce(() => new Promise((resolve) => {
      resolvePermission = resolve;
    }));
    const input = {
      quantity: 2.5,
      warehouse: "WH-RECEIVE",
      batch: "BATCH-1",
    };
    const pending = saveNativePoReceiptDraft(draft, input);
    await vi.waitFor(() => expect(mocks.permission).toHaveBeenCalledTimes(1));
    input.quantity = 99;
    input.warehouse = "WH-CHANGED";
    input.batch = "BATCH-CHANGED";
    mocks.request.mockResolvedValueOnce(response(200, savedReceipt()));
    resolvePermission(true);

    await expect(pending).resolves.toMatchObject({ purchaseReceipt: "MAT-PR-0001" });
    expect(JSON.parse(mocks.request.mock.calls[0]![1].body as string).doc.items[0])
      .toMatchObject({ qty: 2.5, warehouse: "WH-RECEIVE", batch_no: "BATCH-1" });
  });

  it.each([
    ["zero quantity", { quantity: 0, warehouse: "WH-RECEIVE", batch: "BATCH-1" }],
    ["infinite quantity", { quantity: Infinity, warehouse: "WH-RECEIVE", batch: "BATCH-1" }],
    ["blank warehouse", { quantity: 1, warehouse: " ", batch: "BATCH-1" }],
    ["oversized batch", { quantity: 1, warehouse: "WH-RECEIVE", batch: "B".repeat(141) }],
  ])("rejects %s before permission or mutation", async (_label, input) => {
    const draft = await makeMappedDraft();
    mocks.request.mockClear();

    await expect(saveNativePoReceiptDraft(draft, input)).rejects.toBeInstanceOf(
      NativePoReceiptDraftError,
    );
    expect(mocks.permission).not.toHaveBeenCalled();
    expect(mocks.request).not.toHaveBeenCalled();
  });

  it.each([
    ["serial/batch flag off", mappedReceipt({ items: [{
      ...mappedReceipt().items[0], use_serial_batch_fields: 0,
    }] })],
    ["existing serial batch bundle", mappedReceipt({ items: [{
      ...mappedReceipt().items[0], serial_and_batch_bundle: "BUNDLE-1",
    }] })],
    ["existing serial assignment", mappedReceipt({ items: [{
      ...mappedReceipt().items[0], serial_no: "SERIAL-1",
    }] })],
    ["return document", mappedReceipt({ is_return: 1 })],
    ["subcontracted receipt", mappedReceipt({ is_subcontracted: 1 })],
    ["supplied materials", mappedReceipt({ supplied_items: [{ item_code: "SUPPLIED-1" }] })],
    ["already named persisted document", mappedReceipt({ name: "MAT-PR-OLD" })],
  ])("refuses unsupported mapped source: %s", async (_label, document) => {
    const draft = await makeMappedDraft(document);
    mocks.request.mockClear();

    await expect(saveNativePoReceiptDraft(draft, {
      quantity: 2, warehouse: "WH-RECEIVE", batch: "BATCH-1",
    })).rejects.toBeInstanceOf(NativePoReceiptDraftError);
    expect(mocks.permission).not.toHaveBeenCalled();
    expect(mocks.request).not.toHaveBeenCalled();
  });

  it("never repeats a dispatched native save after an uncertain response", async () => {
    const draft = await makeMappedDraft();
    mocks.request.mockClear();
    mocks.request.mockRejectedValueOnce(new Error("network dropped"));
    const input = { quantity: 2, warehouse: "WH-RECEIVE", batch: "BATCH-1" };

    await expect(saveNativePoReceiptDraft(draft, input)).rejects.toMatchObject({
      kind: "uncertain",
    });
    await expect(saveNativePoReceiptDraft(draft, input)).rejects.toMatchObject({
      kind: "uncertain",
    });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["server error", response(503, {})],
    ["invalid response", response(200, { doctype: "Purchase Receipt", docstatus: 1 })],
    ["wrong source line", response(200, savedReceipt({ items: [{
      purchase_order: "PO-1", purchase_order_item: "PO-OTHER", qty: 2,
      warehouse: "WH-RECEIVE", batch_no: "BATCH-1",
    }] }))],
    ["wrong reviewed values", response(200, savedReceipt({ items: [{
      purchase_order: "PO-1", purchase_order_item: "PO-ROW-7", qty: 3,
      warehouse: "WH-OTHER", batch_no: "BATCH-OTHER",
    }] }))],
  ])("treats %s as uncertain without retry", async (_label, result) => {
    const draft = await makeMappedDraft();
    mocks.request.mockClear();
    mocks.request.mockResolvedValueOnce(result);

    await expect(saveNativePoReceiptDraft(draft, {
      quantity: 2, warehouse: "WH-RECEIVE", batch: "BATCH-1",
    })).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it("conservatively classifies a native validation refusal and makes no replay", async () => {
    const draft = await makeMappedDraft();
    mocks.request.mockClear();
    mocks.request.mockResolvedValueOnce(response(417, { exception: "private traceback" }));

    const error = await saveNativePoReceiptDraft(draft, {
      quantity: 2, warehouse: "WH-RECEIVE", batch: "BATCH-1",
    }).catch((cause) => cause);
    expect(error).toMatchObject({ kind: "rejected" });
    expect(String(error)).not.toContain("private traceback");
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it("does not dispatch when context is lost before save and returns uncertain if lost after dispatch", async () => {
    const draftBefore = await makeMappedDraft();
    mocks.request.mockClear();
    mocks.current.mockReturnValue(false);
    await expect(saveNativePoReceiptDraft(draftBefore, {
      quantity: 2, warehouse: "WH-RECEIVE", batch: "BATCH-1",
    })).rejects.toBeInstanceOf(NativePoReceiptDraftError);
    expect(mocks.request).not.toHaveBeenCalled();

    mocks.current.mockReturnValue(true);
    const draftAfter = await makeMappedDraft();
    mocks.request.mockClear();
    let finish: (value: ReturnType<typeof response>) => void = () => {};
    mocks.request.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const pending = saveNativePoReceiptDraft(draftAfter, {
      quantity: 2, warehouse: "WH-RECEIVE", batch: "BATCH-1",
    });
    await vi.waitFor(() => expect(mocks.request).toHaveBeenCalledTimes(1));
    mocks.current.mockReturnValue(false);
    finish(response(200, savedReceipt()));
    await expect(pending).rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });
});

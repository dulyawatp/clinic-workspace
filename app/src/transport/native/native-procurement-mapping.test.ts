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
  mapPurchaseInvoiceFromReceipt,
  mapPurchaseReceiptFromOrder,
  mapSupplierPaymentFromInvoice,
  NativeProcurementMappingError,
  readPurchaseOrderReceiptSource,
  readNativeProcurementDraft,
} from "./native-procurement-mapping";

const result = (status: number, message: unknown) => ({
  status,
  ok: status >= 200 && status < 300,
  json: vi.fn().mockResolvedValue({ message }),
});

const sameSkuPurchaseOrderLines = [
  { name: "PO-ROW-A", item_code: "MED-1" },
  { name: "PO-ROW-B", item_code: "MED-1" },
];

const receiptDraft = {
  doctype: "Purchase Receipt",
  docstatus: 0,
  supplier: "SUP-1",
  items: [
    { item_code: sameSkuPurchaseOrderLines[1]!.item_code, purchase_order: "PO-1", purchase_order_item: "PO-ROW-B" },
  ],
};

const invoiceDraft = {
  doctype: "Purchase Invoice",
  docstatus: 0,
  items: [
    { item_code: "MED-1", purchase_receipt: "PR-1", pr_detail: "PR-ROW-A" },
    { item_code: "MED-1", purchase_receipt: "PR-1", pr_detail: "PR-ROW-B" },
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
  mocks.current.mockReturnValue(true);
  mocks.token.mockReturnValue("csrf");
});

describe("native ERPNext procurement mapping", () => {
  it("reads a submitted purchase order's exact native child IDs while distinguishing same-SKU lines", async () => {
    const purchaseOrder = {
      doctype: "Purchase Order",
      name: "PO /1",
      docstatus: 1,
      supplier: "SUP-1",
      status: "Completed",
      items: [
        { name: "PO-ROW-A", item_code: "MED-1", item_name: "Medicine A", rate: 30 },
        { name: "PO-ROW-B", item_code: "MED-1", item_name: "Medicine B", rate: 40 },
      ],
      unrelated_links: [{ doctype: "Other", name: "SECRET" }],
    };
    mocks.request.mockResolvedValue(result(200, purchaseOrder));
    const signal = new AbortController().signal;

    await expect(readPurchaseOrderReceiptSource("PO /1", signal)).resolves.toEqual({
      purchaseOrder: "PO /1",
      supplier: "SUP-1",
      items: [
        { lineId: "PO-ROW-A", itemCode: "MED-1", label: "Medicine A" },
        { lineId: "PO-ROW-B", itemCode: "MED-1", label: "Medicine B" },
      ],
    });
    expect(mocks.request).toHaveBeenCalledWith(
      "frappe.client.get?doctype=Purchase+Order&name=PO+%2F1",
      expect.objectContaining({
        method: "GET",
        mode: "same-origin",
        redirect: "error",
        signal,
      }),
    );
    const [method, init] = mocks.request.mock.calls[0]!;
    expect(method).toContain("frappe.client.get?");
    expect(init.method).toBe("GET");
    expect(init.body).toBeUndefined();
    expect(init.headers).toMatchObject({ "X-Frappe-CSRF-Token": "csrf" });
  });

  it("carries the optional document company and modified when the purchase order supplies them", async () => {
    mocks.request.mockResolvedValue(result(200, {
      doctype: "Purchase Order",
      name: "PO-1",
      docstatus: 1,
      supplier: "SUP-1",
      company: "CLINIC-A",
      modified: "2026-12-07 10:00:00",
      items: [{ name: "ROW-1", item_code: "MED-1" }],
    }));

    await expect(readPurchaseOrderReceiptSource("PO-1")).resolves.toEqual({
      purchaseOrder: "PO-1",
      supplier: "SUP-1",
      company: "CLINIC-A",
      modified: "2026-12-07 10:00:00",
      items: [{ lineId: "ROW-1", itemCode: "MED-1" }],
    });
  });

  it("omits company and modified when the purchase order does not provide them", async () => {
    mocks.request.mockResolvedValue(result(200, {
      doctype: "Purchase Order",
      name: "PO-1",
      docstatus: 1,
      supplier: "SUP-1",
      items: [{ name: "ROW-1", item_code: "MED-1" }],
    }));

    const source = await readPurchaseOrderReceiptSource("PO-1");
    expect(source).toEqual({
      purchaseOrder: "PO-1",
      supplier: "SUP-1",
      items: [{ lineId: "ROW-1", itemCode: "MED-1" }],
    });
    expect(source).not.toHaveProperty("company");
    expect(source).not.toHaveProperty("modified");
  });

  it.each([
    ["blank company", { company: " " }],
    ["non-string company", { company: 7 }],
    ["blank modified", { modified: "" }],
    ["non-string modified", { modified: null }],
  ])("refuses a purchase order with an invalid optional %s", async (_label, extra) => {
    mocks.request.mockResolvedValue(result(200, {
      doctype: "Purchase Order",
      name: "PO-1",
      docstatus: 1,
      supplier: "SUP-1",
      items: [{ name: "ROW-1", item_code: "MED-1" }],
      ...extra,
    }));
    await expect(readPurchaseOrderReceiptSource("PO-1")).rejects.toBeInstanceOf(
      NativeProcurementMappingError,
    );
  });

  it.each([
    ["wrong doctype", { doctype: "Purchase Receipt", name: "PO-1", docstatus: 1, supplier: "SUP-1", items: [] }],
    ["wrong name", { doctype: "Purchase Order", name: "PO-2", docstatus: 1, supplier: "SUP-1", items: [] }],
    ["not submitted", { doctype: "Purchase Order", name: "PO-1", docstatus: 0, supplier: "SUP-1", items: [] }],
    ["missing supplier", { doctype: "Purchase Order", name: "PO-1", docstatus: 1, items: [] }],
    ["missing native child name", { doctype: "Purchase Order", name: "PO-1", docstatus: 1, supplier: "SUP-1", items: [{ item_code: "MED-1" }] }],
    ["duplicate native child names", { doctype: "Purchase Order", name: "PO-1", docstatus: 1, supplier: "SUP-1", items: [{ name: "ROW-1", item_code: "MED-1" }, { name: "ROW-1", item_code: "MED-2" }] }],
    ["missing safe item code", { doctype: "Purchase Order", name: "PO-1", docstatus: 1, supplier: "SUP-1", items: [{ name: "ROW-1" }] }],
  ])("refuses a PO receipt source with %s", async (_label, document) => {
    mocks.request.mockResolvedValue(result(200, document));
    await expect(readPurchaseOrderReceiptSource("PO-1")).rejects.toBeInstanceOf(
      NativeProcurementMappingError,
    );
  });

  it("refuses a forbidden or stale purchase-order source without retrying or writing", async () => {
    mocks.request.mockResolvedValue(result(403, { exception: "private traceback" }));
    const forbidden = await readPurchaseOrderReceiptSource("PO-1").catch((error) => error);
    expect(forbidden).toBeInstanceOf(NativeProcurementMappingError);
    expect(String(forbidden)).not.toContain("private traceback");
    expect(mocks.request).toHaveBeenCalledTimes(1);
    expect(mocks.request.mock.calls[0]?.[1]).toMatchObject({ method: "GET" });

    vi.clearAllMocks();
    let finish: (response: ReturnType<typeof result>) => void = () => {};
    mocks.request.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const pending = readPurchaseOrderReceiptSource("PO-1");
    await vi.waitFor(() => expect(mocks.request).toHaveBeenCalledTimes(1));
    mocks.current.mockReturnValue(false);
    finish(result(200, {
      doctype: "Purchase Order", name: "PO-1", docstatus: 1, supplier: "SUP-1",
      items: [{ name: "ROW-1", item_code: "MED-1" }],
    }));
    await expect(pending).rejects.toBeInstanceOf(NativeProcurementMappingError);
    expect(mocks.request).toHaveBeenCalledTimes(1);
    expect(mocks.request.mock.calls[0]?.[1]).toMatchObject({ method: "GET" });
  });

  it("maps one exact purchase-order child through ERPNext and retains the draft only in memory", async () => {
    mocks.request.mockResolvedValue(result(200, receiptDraft));
    const draft = await mapPurchaseReceiptFromOrder(
      "PO-1",
      sameSkuPurchaseOrderLines[1]!.name,
    );

    expect(mocks.request).toHaveBeenCalledWith(
      "erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_receipt",
      expect.objectContaining({
        method: "POST",
        mode: "same-origin",
        redirect: "error",
        body: JSON.stringify({
          source_name: "PO-1",
          args: { filtered_children: ["PO-ROW-B"] },
        }),
        headers: expect.objectContaining({ "X-Frappe-CSRF-Token": "csrf" }),
      }),
    );
    expect(draft).toMatchObject({ doctype: "Purchase Receipt", docstatus: 0 });
    expect(draft).not.toHaveProperty("document");
    expect(readNativeProcurementDraft(draft)).toEqual(receiptDraft);
  });

  it("refuses reads from a retained draft after the captured workspace changes", async () => {
    mocks.request.mockResolvedValue(result(200, receiptDraft));
    const draft = await mapPurchaseReceiptFromOrder("PO-1", "PO-ROW-B");
    mocks.current.mockReturnValue(false);

    expect(() => readNativeProcurementDraft(draft)).toThrow(NativeProcurementMappingError);
  });

  it("refuses reads from a retained draft after the csrf snapshot changes", async () => {
    mocks.request.mockResolvedValue(result(200, receiptDraft));
    const draft = await mapPurchaseReceiptFromOrder("PO-1", "PO-ROW-B");
    mocks.token.mockReturnValue("rotated-csrf");

    expect(() => readNativeProcurementDraft(draft)).toThrow(NativeProcurementMappingError);
  });

  it("returns an independent snapshot so nested UI edits cannot mutate the remembered draft", async () => {
    mocks.request.mockResolvedValue(result(200, {
      ...receiptDraft,
      items: [{ ...receiptDraft.items[0], qty: 3 }],
    }));
    const draft = await mapPurchaseReceiptFromOrder("PO-1", "PO-ROW-B");
    const snapshot = readNativeProcurementDraft(draft) as {
      items: Array<{ qty: number }>;
    };
    snapshot.items[0]!.qty = 999;

    expect(readNativeProcurementDraft(draft)).toMatchObject({
      items: [{ qty: 3 }],
    });
  });

  it("rejects a purchase-order child that belongs to another parent before dispatch", async () => {
    await expect(mapPurchaseReceiptFromOrder("PO-1", " ")).rejects.toBeInstanceOf(
      NativeProcurementMappingError,
    );
    expect(mocks.request).not.toHaveBeenCalled();
  });

  it("maps a receipt to an ERPNext invoice draft with every exact source-line link", async () => {
    mocks.request.mockResolvedValue(result(200, invoiceDraft));
    const draft = await mapPurchaseInvoiceFromReceipt("PR-1");

    expect(mocks.request).toHaveBeenCalledWith(
      "erpnext.stock.doctype.purchase_receipt.purchase_receipt.make_purchase_invoice",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ source_name: "PR-1" }),
      }),
    );
    expect(readNativeProcurementDraft(draft)).toEqual(invoiceDraft);
  });

  it.each([
    ["wrong receipt", [{ purchase_receipt: "PR-2", pr_detail: "ROW-1" }]],
    ["missing source row", [{ purchase_receipt: "PR-1", pr_detail: " " }]],
    ["missing items", []],
  ])("rejects an invoice draft with %s", async (_label, items) => {
    mocks.request.mockResolvedValue(result(200, { ...invoiceDraft, items }));
    await expect(mapPurchaseInvoiceFromReceipt("PR-1")).rejects.toBeInstanceOf(
      NativeProcurementMappingError,
    );
  });

  it("maps a supplier payment from only the exact purchase invoice identity", async () => {
    const paymentDraft = {
      doctype: "Payment Entry",
      docstatus: 0,
      payment_type: "Pay",
      party_type: "Supplier",
      references: [{
        reference_doctype: "Purchase Invoice",
        reference_name: "PINV-1",
      }],
    };
    mocks.request.mockResolvedValue(result(200, paymentDraft));
    const draft = await mapSupplierPaymentFromInvoice("PINV-1");

    expect(mocks.request).toHaveBeenCalledWith(
      "erpnext.accounts.doctype.payment_entry.payment_entry.get_payment_entry",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ dt: "Purchase Invoice", dn: "PINV-1" }),
      }),
    );
    expect(readNativeProcurementDraft(draft)).toEqual(paymentDraft);
  });

  it("rejects a payment draft that references a different invoice", async () => {
    mocks.request.mockResolvedValue(result(200, {
      doctype: "Payment Entry",
      docstatus: 0,
      payment_type: "Pay",
      party_type: "Supplier",
      references: [{ reference_doctype: "Purchase Invoice", reference_name: "PINV-2" }],
    }));
    await expect(mapSupplierPaymentFromInvoice("PINV-1")).rejects.toBeInstanceOf(
      NativeProcurementMappingError,
    );
  });

  it("does not dispatch when the captured clinic context is already stale", async () => {
    mocks.current.mockReturnValue(false);
    await expect(mapPurchaseReceiptFromOrder("PO-1", "ROW-1")).rejects.toBeInstanceOf(
      NativeProcurementMappingError,
    );
    expect(mocks.request).not.toHaveBeenCalled();
  });

  it("rejects a deferred result when the clinic context changes before decode", async () => {
    let finish: (response: ReturnType<typeof result>) => void = () => {};
    mocks.request.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    const pending = mapPurchaseReceiptFromOrder("PO-1", "ROW-1");
    await vi.waitFor(() => expect(mocks.request).toHaveBeenCalledTimes(1));
    mocks.current.mockReturnValue(false);
    finish(result(200, receiptDraft));
    await expect(pending).rejects.toBeInstanceOf(NativeProcurementMappingError);
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });

  it("rejects a decoded draft when the csrf snapshot changes during response decoding", async () => {
    let finish: (value: unknown) => void = () => {};
    mocks.request.mockResolvedValue({
      status: 200,
      ok: true,
      json: () => new Promise((resolve) => { finish = resolve; }),
    });
    const pending = mapPurchaseReceiptFromOrder("PO-1", "ROW-1");
    await vi.waitFor(() => expect(mocks.request).toHaveBeenCalledTimes(1));
    mocks.token.mockReturnValue("rotated-csrf");
    finish({ message: receiptDraft });
    await expect(pending).rejects.toBeInstanceOf(NativeProcurementMappingError);
  });

  it.each([
    ["wrong target doctype", { ...receiptDraft, doctype: "Purchase Invoice" }],
    ["submitted target", { ...receiptDraft, docstatus: 1 }],
    ["wrong parent link", {
      ...receiptDraft,
      items: [{ item_code: "MED-1", purchase_order: "PO-2", purchase_order_item: "ROW-1" }],
    }],
    ["wrong child link", {
      ...receiptDraft,
      items: [{ item_code: "MED-1", purchase_order: "PO-1", purchase_order_item: "ROW-2" }],
    }],
  ])("rejects a PO mapping with %s", async (_label, message) => {
    mocks.request.mockResolvedValue(result(200, message));
    await expect(mapPurchaseReceiptFromOrder("PO-1", "ROW-1")).rejects.toBeInstanceOf(
      NativeProcurementMappingError,
    );
  });

  it("does not dispatch without a csrf snapshot and maps forbidden responses without plaintext", async () => {
    mocks.token.mockReturnValue(null);
    await expect(mapPurchaseReceiptFromOrder("PO-1", "ROW-1")).rejects.toBeInstanceOf(
      NativeProcurementMappingError,
    );
    expect(mocks.request).not.toHaveBeenCalled();

    mocks.token.mockReturnValue("csrf");
    mocks.request.mockResolvedValue(result(403, { exception: "private traceback" }));
    const error = await mapPurchaseReceiptFromOrder("PO-1", "ROW-1").catch((cause) => cause);
    expect(error).toBeInstanceOf(NativeProcurementMappingError);
    expect(String(error)).not.toContain("private traceback");
    expect(mocks.request).toHaveBeenCalledTimes(1);
  });
});

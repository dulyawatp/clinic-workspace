import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  request: vi.fn(),
  current: vi.fn(() => true),
  token: vi.fn(() => "csrf"),
}));

vi.mock("./frappe", () => ({
  frappeRequest: mocks.request,
  FRAPPE_CSRF_HEADER: "X-Frappe-CSRF-Token",
  captureClinicRequestContext: () => () => mocks.current(),
}));
vi.mock("./session", () => ({ nativeCsrfToken: mocks.token }));

import {
  readPurchaseOrderDraft,
  savePurchaseOrderDraftChanges,
  submitExistingPurchaseOrderDraft,
  NativePurchaseOrderActionsError,
} from "./purchase-order-actions";

const draft = {
  purchase_order: "PO-1",
  modified: "2026-12-07 10:00:00",
  docstatus: 0 as const,
  supplier: "SUP-1",
  items: [{ line_id: "row-1", item_code: "ITEM-1", qty: 2, rate: 5 }],
};
const response = (status: number, message: unknown) => ({
  status, ok: status >= 200 && status < 300, json: vi.fn().mockResolvedValue({ message }),
});

beforeEach(() => {
  vi.clearAllMocks();
  mocks.current.mockReturnValue(true);
  mocks.token.mockReturnValue("csrf");
});

describe("versioned enrolled purchase order actions", () => {
  it("reads the exact existing form endpoint and parses its wrapped draft", async () => {
    mocks.request.mockResolvedValue(response(200, draft));
    expect(await readPurchaseOrderDraft("PO-1")).toEqual(draft);
    expect(mocks.request).toHaveBeenCalledWith(
      "clinic_ui.api.purchase_order_actions.form?purchase_order=PO-1",
      expect.objectContaining({ method: "GET", mode: "same-origin", redirect: "error" }),
    );
  });

  it("saves only line IDs, quantity and rate with the optimistic modified version", async () => {
    mocks.request.mockResolvedValue(response(200, draft));
    await savePurchaseOrderDraftChanges({
      purchase_order: "PO-1", modified: draft.modified,
      items: [{ line_id: "row-1", qty: 3, rate: 5 }],
    });
    expect(mocks.request).toHaveBeenCalledWith("clinic_ui.api.purchase_order_actions.save", expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ purchase_order: "PO-1", modified: draft.modified, items: [{ line_id: "row-1", qty: 3, rate: 5 }] }),
    }));
  });

  it("submits the exact existing draft identity and version", async () => {
    mocks.request.mockResolvedValue(response(200, { purchase_order: "PO-1", modified: "later", docstatus: 1 }));
    expect(await submitExistingPurchaseOrderDraft({ purchase_order: "PO-1", modified: draft.modified }))
      .toEqual({ purchase_order: "PO-1", modified: "later", docstatus: 1 });
    expect(mocks.request).toHaveBeenCalledWith("clinic_ui.api.purchase_order_actions.submit", expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ purchase_order: "PO-1", modified: draft.modified }),
    }));
  });

  it("rejects malformed, duplicate or mis-targeted receipts as uncertain", async () => {
    mocks.request.mockResolvedValue(response(200, { ...draft, purchase_order: "PO-2" }));
    await expect(readPurchaseOrderDraft("PO-1")).rejects.toMatchObject({ kind: "uncertain" });
    mocks.request.mockResolvedValue(response(200, { ...draft, items: [draft.items[0], draft.items[0]] }));
    await expect(readPurchaseOrderDraft("PO-1")).rejects.toMatchObject({ kind: "uncertain" });
    mocks.request.mockResolvedValue(response(200, { ...draft, items: [{ ...draft.items[0], qty: Infinity }] }));
    await expect(readPurchaseOrderDraft("PO-1")).rejects.toMatchObject({ kind: "uncertain" });
  });

  it("classifies refusal and known version conflict without replaying", async () => {
    mocks.request.mockResolvedValueOnce(response(403, {}));
    await expect(submitExistingPurchaseOrderDraft({ purchase_order: "PO-1", modified: draft.modified }))
      .rejects.toMatchObject({ kind: "forbidden" });
    mocks.request.mockResolvedValueOnce({ ...response(409, {}), json: vi.fn().mockResolvedValue({ code: "STALE_VERSION" }) });
    await expect(submitExistingPurchaseOrderDraft({ purchase_order: "PO-1", modified: draft.modified }))
      .rejects.toMatchObject({ kind: "conflict" });
    mocks.request.mockResolvedValueOnce(response(409, { code: "conflict" }));
    await expect(submitExistingPurchaseOrderDraft({ purchase_order: "PO-1", modified: draft.modified }))
      .rejects.toMatchObject({ kind: "uncertain" });
    expect(mocks.request).toHaveBeenCalledTimes(3);
  });

  it("does not dispatch without a token or when the bound context is stale", async () => {
    mocks.token.mockReturnValue("");
    await expect(submitExistingPurchaseOrderDraft({ purchase_order: "PO-1", modified: draft.modified }))
      .rejects.toBeInstanceOf(NativePurchaseOrderActionsError);
    expect(mocks.request).not.toHaveBeenCalled();
    mocks.token.mockReturnValue("csrf");
    mocks.current.mockReturnValue(false);
    await expect(submitExistingPurchaseOrderDraft({ purchase_order: "PO-1", modified: draft.modified }))
      .rejects.toMatchObject({ kind: "unavailable" });
    expect(mocks.request).not.toHaveBeenCalled();
  });
});

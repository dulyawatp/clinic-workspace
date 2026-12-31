import { beforeEach, describe, expect, it, vi } from "vitest";
import { frappeRequest } from "./frappe";
import { postReceipt } from "./receipt-draft";
import {
  type LotDraftInput,
  type LotReceipt,
  postReceiptLotDraft,
  readReceiptLotOptions,
  readReceiptLotStatus,
  saveReceiptLotDraft,
} from "./receipt-lots";

vi.mock("./session", () => ({ nativeCsrfToken: () => "csrf" }));
vi.mock("./frappe", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./frappe")>()),
  frappeRequest: vi.fn(),
}));

const lots = Array.from({ length: 51 }, (_, i) => ({
  batch_no: `LOT-${i + 1}`,
  qty: i === 0 ? 64 : 0.1,
}));
const input: LotDraftInput = {
  company: "Clinic Co",
  supplier: "SUP-1",
  supplier_delivery_note: "DN-1",
  warehouse: "Stores - C",
  item_code: "GAUZE",
  stock_uom: "Nos",
  qty: 69,
  rate: 10,
  lots,
};
const draft: LotReceipt = {
  ...input,
  name: "PR-1",
  currency: "THB",
  version: "draft",
  docstatus: 0,
  can_save: true,
  can_submit: true,
  posting_date: "2026-12-01",
  purchase_order: null,
  purchase_order_item: null,
  net_total: 690,
  grand_total: 690,
  lots: lots.map((lot) => ({ ...lot, expiry_date: null })),
};
const target = { name: draft.name };
const signal = new AbortController().signal;
const reply = (message: unknown) =>
  new Response(JSON.stringify({ message }), { status: 200 });
const mocked = vi.mocked(frappeRequest);
const source = {
  purchase_order: "PO-1",
  purchase_order_item: "PO-ROW-2",
  po_modified: "2026-12-31 09:00:00",
};
const linkedInput = { ...input, ...source };
const linked = { ...draft, ...source };
const delivery = {
  company: input.company,
  supplier: input.supplier,
  supplier_delivery_note: input.supplier_delivery_note,
};
const recoveryKey = { ...delivery, ...source };
const recovered = {
  ...linked, po_modified: "2026-12-31 10:00:00", can_save: false, can_submit: false,
};

beforeEach(() => {
  mocked.mockReset();
});

describe("PO-linked receipt lots", () => {
  it("classifies only the exact allowance rejection from signed lot submit", async () => {
    mocked.mockResolvedValueOnce(new Response('{"code":"OVER_RECEIPT_ALLOWANCE"}', { status: 417 }));
    await expect(postReceiptLotDraft(linked))
      .rejects.toMatchObject({ kind: "rejected", reason: "OVER_RECEIPT_ALLOWANCE", message: "rejected" });
    expect(mocked).toHaveBeenCalledExactlyOnceWith("clinic_ui.api.purchase_receipts.submit_lot_draft", expect.objectContaining({
      body: JSON.stringify({ name: linked.name, version: linked.version }),
    }));
  });
  it.each([
    [417, '{"code":"OVER_RECEIPT_ALLOWANCE","extra":true}', "rejected"],
    [417, '["OVER_RECEIPT_ALLOWANCE"]', "rejected"],
    [417, '{"code":"OVER_RECEIPT_ALLOWANCE"', "rejected"],
    [417, '{"code":"VALIDATION_ERROR"}', "rejected"],
    [422, '{"code":"OVER_RECEIPT_ALLOWANCE"}', "rejected"],
    [403, '{"code":"OVER_RECEIPT_ALLOWANCE"}', "denied"],
    [500, '{"code":"OVER_RECEIPT_ALLOWANCE"}', "unavailable"],
  ])("keeps %s with body %j on the existing lot submit fallback", async (status, body, kind) => {
    mocked.mockResolvedValueOnce(new Response(body, { status }));
    const pending = postReceiptLotDraft(linked);
    await expect(pending).rejects.toMatchObject({ kind });
    await expect(pending).rejects.not.toHaveProperty("reason", "OVER_RECEIPT_ALLOWANCE");
    expect(mocked).toHaveBeenCalledTimes(1);
  });
  it.each([
    () => saveReceiptLotDraft(linkedInput, "THB"),
    () => readReceiptLotStatus(target, signal),
    () => postReceipt(linked),
  ])("does not expose the specific 417 reason from another receipt endpoint", async (request) => {
    mocked.mockResolvedValueOnce(new Response('{"code":"OVER_RECEIPT_ALLOWANCE"}', { status: 417 }));
    const pending = request();
    await expect(pending).rejects.toMatchObject({ kind: "rejected" });
    await expect(pending).rejects.not.toHaveProperty("reason", "OVER_RECEIPT_ALLOWANCE");
  });
  it("sends the flat source on create and signed edit of the selected child", async () => {
    const edited = { ...linked, version: "edited" };
    const workingCopy = { ...linkedInput, currency: linked.currency, lots: linked.lots };
    mocked.mockResolvedValueOnce(reply(linked)).mockResolvedValueOnce(reply(edited));

    await expect(saveReceiptLotDraft(workingCopy, "THB")).resolves.toEqual(linked);
    await expect(saveReceiptLotDraft(linkedInput, "THB", linked)).resolves.toEqual(edited);
    expect(mocked.mock.calls.map(([method, init]) => [method, JSON.parse(String(init?.body))])).toEqual([
      ["clinic_ui.api.purchase_receipts.save_lot_draft", linkedInput],
      ["clinic_ui.api.purchase_receipts.save_lot_draft", { ...linkedInput, name: linked.name, version: linked.version }],
    ]);
  });

  it.each([
    { lots: [{ batch_no: "LOT-1", qty: 1 }] },
    { purchase_order_item: undefined },
    { po_modified: "" },
  ])("rejects mismatched allocations or partial source before dispatch (%j)", async (fields) => {
    await expect(saveReceiptLotDraft({ ...linkedInput, ...fields } as typeof linkedInput, "THB"))
      .rejects.toMatchObject({ kind: "rejected" });
    expect(mocked).not.toHaveBeenCalled();
  });

  it.each([
    { purchase_order_item: "PO-ROW-1" },
    { po_modified: "older" },
  ])("rejects editing against different reviewed source (%j)", async (fields) => {
    await expect(saveReceiptLotDraft({ ...linkedInput, ...fields }, "THB", linked))
      .rejects.toMatchObject({ kind: "rejected" });
    expect(mocked).not.toHaveBeenCalled();
  });

  it.each([
    { purchase_order: "OTHER" },
    { purchase_order_item: "PO-ROW-1" },
    { po_modified: "older" },
    { po_modified: undefined },
    { purchase_order: null, purchase_order_item: null, po_modified: undefined },
  ])("rejects a save confirmation with different or missing source (%j)", async (fields) => {
    mocked.mockResolvedValue(reply({ ...linked, ...fields }));
    await expect(saveReceiptLotDraft(linkedInput, "THB")).rejects.toMatchObject({ kind: "unavailable" });
    expect(mocked).toHaveBeenCalledTimes(1);
  });

  it("reports stale or revoked responses without retrying the write", async () => {
    mocked.mockResolvedValueOnce(new Response(JSON.stringify({ code: "STALE_VERSION" }), { status: 409 }))
      .mockResolvedValueOnce(new Response(null, { status: 403 }));
    await expect(saveReceiptLotDraft(linkedInput, "THB", linked))
      .rejects.toMatchObject({ kind: "conflict", conflictCode: "STALE_VERSION" });
    await expect(postReceiptLotDraft(linked)).rejects.toMatchObject({ kind: "denied" });
    expect(mocked).toHaveBeenCalledTimes(2);
  });

  it("recovers a lost save exactly once by read-only delivery key, even with an advanced revision", async () => {
    const entered = { ...linkedInput, qty: 6, lots: [{ batch_no: "LOT-1", qty: 5 }, { batch_no: "LOT-2", qty: 1 }] };
    const found = { ...recovered, qty: entered.qty, net_total: 60, grand_total: 60,
      lots: entered.lots.map((lot) => ({ ...lot, expiry_date: null })) };
    const lost = new Error("lost response");
    mocked.mockRejectedValueOnce(lost).mockResolvedValueOnce(reply(found));
    await expect(saveReceiptLotDraft(entered, "THB")).rejects.toBe(lost);
    await expect(readReceiptLotStatus(entered, signal)).resolves.toEqual(found);
    expect(mocked.mock.calls.map(([method, init]) => [method, JSON.parse(String(init?.body))])).toEqual([
      ["clinic_ui.api.purchase_receipts.save_lot_draft", entered],
      ["clinic_ui.api.purchase_receipts.lot_status", recoveryKey],
    ]);
    await expect(saveReceiptLotDraft(entered, "THB", found)).rejects.toMatchObject({ kind: "rejected" });
    await expect(postReceiptLotDraft(found)).rejects.toMatchObject({ kind: "rejected" });
    expect(mocked).toHaveBeenCalledTimes(2);
  });

  it.each([
    { purchase_order_item: "PO-ROW-1" },
    { purchase_order: null, purchase_order_item: null, po_modified: undefined },
    { po_modified: null },
    { po_modified: undefined },
    { can_save: true },
    { can_submit: true },
  ])("refuses recovery with incorrect source or actionable controls (%j)", async (fields) => {
    mocked.mockResolvedValue(reply({ ...recovered, ...fields }));
    await expect(readReceiptLotStatus(recoveryKey, signal)).rejects.toMatchObject({ kind: "unavailable" });
  });

  it("rejects partial delivery source before dispatch", async () => {
    await expect(readReceiptLotStatus({ ...recoveryKey, po_modified: undefined } as unknown as typeof recoveryKey, signal))
      .rejects.toMatchObject({ kind: "rejected" });
    expect(mocked).not.toHaveBeenCalled();
  });

  it("rejects a mixed named and delivery recovery target before dispatch", async () => {
    const other = { ...linked, name: "PR-OTHER" };
    mocked.mockResolvedValue(reply(other));
    await expect(readReceiptLotStatus({ ...recoveryKey, name: other.name }, signal))
      .rejects.toMatchObject({ kind: "rejected" });
    expect(mocked).not.toHaveBeenCalled();
  });

  it("still allows an explicit named review to return actionable linked draft", async () => {
    mocked.mockResolvedValue(reply(linked));
    await expect(readReceiptLotStatus({ name: linked.name }, signal)).resolves.toEqual(linked);
    expect(mocked).toHaveBeenCalledWith("clinic_ui.api.purchase_receipts.lot_status", expect.objectContaining({
      body: JSON.stringify({ name: linked.name }),
    }));
  });

  it("does not recover a linked result from a standalone delivery key", async () => {
    mocked.mockResolvedValue(reply(recovered));
    await expect(readReceiptLotStatus(delivery, signal)).rejects.toMatchObject({ kind: "unavailable" });
  });

  it("posts by exact signed name and version, retaining the selected child as PO revision advances", async () => {
    const posted = { ...recovered, version: "posted", docstatus: 1 };
    mocked.mockResolvedValueOnce(reply({ ...posted, purchase_order_item: "PO-ROW-1" })).mockResolvedValueOnce(reply(posted));
    await expect(postReceiptLotDraft(linked)).rejects.toMatchObject({ kind: "unavailable" });
    await expect(postReceiptLotDraft(linked)).resolves.toEqual(posted);
    expect(mocked).toHaveBeenLastCalledWith("clinic_ui.api.purchase_receipts.submit_lot_draft", expect.objectContaining({
      body: JSON.stringify({ name: linked.name, version: linked.version }),
    }));
  });
});

describe("standalone receipt lots", () => {
  const duplicateLot = lots[1];
  const lastLot = lots.at(-1);
  const duplicateReviewedLot = draft.lots[1];
  const lastReviewedLot = draft.lots.at(-1);
  if (!duplicateLot || !lastLot || !duplicateReviewedLot || !lastReviewedLot) {
    throw new Error(
      "Expected duplicate and final lot fixtures for malformed allocations",
    );
  }

  it("discards standalone delivery action hints until an explicit named review", async () => {
    const reviewed = { ...draft, version: "fresh-named-version" };
    mocked.mockResolvedValueOnce(reply(draft)).mockResolvedValueOnce(reply(reviewed));
    await expect(readReceiptLotStatus(delivery, signal)).resolves.toEqual({
      ...draft, can_save: false, can_submit: false,
    });
    await expect(readReceiptLotStatus(target, signal)).resolves.toEqual(reviewed);
    expect(mocked.mock.calls.map(([method, init]) => [method, JSON.parse(String(init?.body))])).toEqual([
      ["clinic_ui.api.purchase_receipts.lot_status", delivery],
      ["clinic_ui.api.purchase_receipts.lot_status", target],
    ]);
  });

  it("saves 64 plus fifty 0.1 lots without losing quantity or batch identity", async () => {
    mocked.mockResolvedValue(reply(draft));
    await expect(saveReceiptLotDraft(input, "THB")).resolves.toEqual(draft);
    const [method, init] = mocked.mock.calls[0] ?? [];
    expect(method).toBe("clinic_ui.api.purchase_receipts.save_lot_draft");
    expect(JSON.parse(String(init?.body))).toEqual(input);
  });

  it("reads and posts the same 51-lot allocation", async () => {
    const posted = {
      ...draft,
      version: "posted",
      docstatus: 1,
      can_save: false,
      can_submit: false,
      lots: [...draft.lots].reverse(),
    };
    mocked
      .mockResolvedValueOnce(reply(draft))
      .mockResolvedValueOnce(reply(posted));
    await expect(readReceiptLotStatus(target, signal)).resolves.toEqual(draft);
    await expect(postReceiptLotDraft(draft)).resolves.toEqual(posted);
    expect(JSON.parse(String(mocked.mock.calls[1]?.[1]?.body))).toEqual({
      ...target,
      version: draft.version,
    });
  });

  it.each([
    ["duplicate batch", [...lots.slice(0, -1), duplicateLot]],
    ["wrong total", [...lots.slice(0, -1), { ...lastLot, qty: 0.11 }]],
    ["empty allocation", []],
  ])("rejects saving %s without sending", async (_label, badLots) => {
    await expect(
      saveReceiptLotDraft({ ...input, lots: badLots }, "THB"),
    ).rejects.toMatchObject({ kind: "rejected" });
    expect(mocked).not.toHaveBeenCalled();
  });

  it.each([
    [
      "duplicate batch",
      { lots: [...draft.lots.slice(0, -1), duplicateReviewedLot] },
    ],
    ["wrong total", { qty: 69.01 }],
    [
      "invalid lot quantity",
      { lots: [...draft.lots.slice(0, -1), { ...lastReviewedLot, qty: 0 }] },
    ],
    ["wrong receipt identity", { name: "OTHER" }],
  ])("rejects a status response with %s", async (_label, overrides) => {
    mocked.mockResolvedValue(reply({ ...draft, ...overrides }));
    await expect(readReceiptLotStatus(target, signal)).rejects.toMatchObject({
      kind: "unavailable",
    });
  });

  it("keeps the independent lookup page bound", async () => {
    const choices = Array.from({ length: 201 }, (_, i) => ({
      name: `LOT-${i + 1}`,
      expiry_date: null,
    }));
    const page = {
      item_code: input.item_code,
      stock_uom: input.stock_uom,
      has_more: true,
      lots: choices,
    };
    mocked
      .mockResolvedValueOnce(reply({ ...page, lots: choices.slice(0, 200) }))
      .mockResolvedValueOnce(reply(page));
    await expect(
      readReceiptLotOptions(input.item_code, input.stock_uom, "", signal),
    ).resolves.toMatchObject({ has_more: true, lots: choices.slice(0, 200) });
    await expect(
      readReceiptLotOptions(input.item_code, input.stock_uom, "", signal),
    ).rejects.toMatchObject({ kind: "unavailable" });
  });
});

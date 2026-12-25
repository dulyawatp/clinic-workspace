import { beforeEach, describe, expect, it, vi } from "vitest";
import { frappeRequest } from "./frappe";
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

beforeEach(() => {
  mocked.mockReset();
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

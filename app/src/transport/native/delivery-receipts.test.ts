import { beforeEach, describe, expect, it, vi } from "vitest";
import { frappeRequest } from "./frappe";
import { ReceiptRequestError } from "./receipt-draft";
import { createDeliveryDraft, deliveryDraftInput, readDeliveryStatus, type DeliveryDraftInput } from "./delivery-receipts";

vi.mock("./session", () => ({ nativeCsrfToken: () => "csrf" }));
vi.mock("./frappe", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./frappe")>()), frappeRequest: vi.fn(),
}));

const VERSION = "a".repeat(64);
const input: DeliveryDraftInput = {
  company: "Clinic Co", supplier: "SUP-1", supplier_delivery_note: "DN-0001", warehouse: "Stores - C",
  items: [
    { item_code: "ITEM-PLAIN", qty: 5, rate: 10, lots: [] },
    { item_code: "ITEM-TRACKED", qty: 10, rate: 10, lots: [{ batch_no: "B-A", qty: 6 }, { batch_no: "B-B", qty: 4 }] },
  ],
};
const expected = { currency: "THB", stockUoms: ["Nos", "Nos"], tracked: [false, true] };
const reviewedItems = [
  { line_id: "row-1", item_code: "ITEM-PLAIN", stock_uom: "Nos", qty: 5, rate: 10,
    allocation_state: "not_required", lots: [] },
  { line_id: "row-2", item_code: "ITEM-TRACKED", stock_uom: "Nos", qty: 10, rate: 10, allocation_state: "allocated",
    lots: [{ batch_no: "B-B", qty: 4, expiry_date: null }, { batch_no: "B-A", qty: 6, expiry_date: "2030-01-31" }] },
];
const review = (overrides: Record<string, unknown> = {}) => ({
  company: "Clinic Co", supplier: "SUP-1", supplier_delivery_note: "DN-0001", name: "MAT-DN-0001",
  warehouse: "Stores - C", currency: "THB", posting_date: "2026-12-01", net_total: 150, grand_total: 150,
  items: reviewedItems, docstatus: 0, can_save: false, can_submit: false, version: VERSION, ...overrides,
});
const reply = (status: number, body: unknown = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const mocked = vi.mocked(frappeRequest);

beforeEach(() => { mocked.mockReset(); });

describe("createDeliveryDraft", () => {
  it("accepts an exact draft, with lots matched order-insensitively and nullable expiry", async () => {
    mocked.mockResolvedValue(reply(200, { message: review() }));
    const result = await createDeliveryDraft(input, expected);
    expect(result.name).toBe("MAT-DN-0001");
    expect(mocked).toHaveBeenCalledTimes(1);
    const [method, init] = mocked.mock.calls[0] ?? [];
    expect(method).toBe("clinic_ui.api.purchase_receipts.save_delivery_draft");
    expect(JSON.parse(String(init?.body))).toEqual({
      company: "Clinic Co", supplier: "SUP-1", supplier_delivery_note: "DN-0001", warehouse: "Stores - C",
      items: [
        { line_id: null, item_code: "ITEM-PLAIN", qty: 5, rate: 10, lots: [] },
        { line_id: null, item_code: "ITEM-TRACKED", qty: 10, rate: 10,
          lots: [{ batch_no: "B-A", qty: 6 }, { batch_no: "B-B", qty: 4 }] },
      ],
    });
  });

  it("maps a 409 to a conflict and never retries", async () => {
    mocked.mockResolvedValue(reply(409, { code: "OPERATION_CONFLICT" }));
    await expect(createDeliveryDraft(input, expected)).rejects.toMatchObject({ kind: "conflict" });
    expect(mocked).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["can_submit true", review({ can_submit: true })],
    ["can_save true", review({ can_save: true })],
    ["posted docstatus", review({ docstatus: 1 })],
    ["uppercase version", review({ version: "A".repeat(64) })],
    ["unknown extra field", review({ unit: "Box" })],
    ["non-canonical posting date", review({ posting_date: "2026-02-30" })],
    ["company identity", review({ company: "Other Co" })],
    ["warehouse identity", review({ warehouse: "Other - C" })],
    ["currency", review({ currency: "USD" })],
    ["item code", review({ items: [{ ...reviewedItems[0], item_code: "OTHER" }, reviewedItems[1]] })],
    ["qty", review({ items: [{ ...reviewedItems[0], qty: 6 }, reviewedItems[1]] })],
    ["rate", review({ items: [reviewedItems[0], { ...reviewedItems[1], rate: 11 }] })],
    ["stock uom", review({ items: [{ ...reviewedItems[0], stock_uom: "Box" }, reviewedItems[1]] })],
    ["split 7+3", review({ items: [reviewedItems[0], { ...reviewedItems[1],
      lots: [{ batch_no: "B-A", qty: 7, expiry_date: null }, { batch_no: "B-B", qty: 3, expiry_date: null }] }] })],
    ["allocated without lots", review({ items: [reviewedItems[0], { ...reviewedItems[1], lots: [] }] })],
    ["lots on not_required row", review({ items: [{ ...reviewedItems[0],
      lots: [{ batch_no: "B-A", qty: 5, expiry_date: null }] }, reviewedItems[1]] })],
    ["duplicate line id", review({ items: [reviewedItems[0], { ...reviewedItems[1], line_id: "row-1" }] })],
  ])("rejects a response with %s as unavailable", async (_label, body) => {
    mocked.mockResolvedValue(reply(200, { message: body }));
    await expect(createDeliveryDraft(input, expected)).rejects.toMatchObject({ kind: "unavailable" });
  });

  it("rejects a request body with a unit or identity field before sending", async () => {
    const bad = { ...input, items: [{ ...input.items[0], unit: "Box" }] } as unknown as DeliveryDraftInput;
    await expect(createDeliveryDraft(bad, { currency: "THB", stockUoms: ["Nos"], tracked: [false] })).rejects.toBeInstanceOf(ReceiptRequestError);
    expect(mocked).not.toHaveBeenCalled();
    expect(deliveryDraftInput.safeParse(bad).success).toBe(false);
  });
});

describe("readDeliveryStatus", () => {
  it("accepts an exact name and an explicit null message", async () => {
    mocked.mockResolvedValueOnce(reply(200, { message: review() }));
    await expect(readDeliveryStatus({ name: "MAT-DN-0001" })).resolves.toMatchObject({ name: "MAT-DN-0001" });
    mocked.mockResolvedValueOnce(reply(200, { message: null }));
    await expect(readDeliveryStatus({ company: "Clinic Co", supplier: "SUP-1", supplier_delivery_note: "DN-0001" }))
      .resolves.toBeNull();
  });

  it("rejects a missing message key, a name mismatch and a scoped-key mismatch", async () => {
    mocked.mockResolvedValueOnce(reply(200, {}));
    await expect(readDeliveryStatus({ name: "MAT-DN-0001" })).rejects.toMatchObject({ kind: "unavailable" });
    mocked.mockResolvedValueOnce(reply(200, { message: review({ name: "OTHER" }) }));
    await expect(readDeliveryStatus({ name: "MAT-DN-0001" })).rejects.toMatchObject({ kind: "unavailable" });
    mocked.mockResolvedValueOnce(reply(200, { message: review({ supplier: "SUP-9" }) }));
    await expect(readDeliveryStatus({ company: "Clinic Co", supplier: "SUP-1", supplier_delivery_note: "DN-0001" }))
      .rejects.toMatchObject({ kind: "unavailable" });
  });
});

describe("zero-lot allocation states", () => {
  const zeroInput: DeliveryDraftInput = {
    ...input,
    items: [
      { item_code: "ITEM-PLAIN", qty: 5, rate: 10, lots: [] },
      { item_code: "ITEM-TRACKED", qty: 10, rate: 10, lots: [] },
    ],
  };
  const zeroExpected = { currency: "THB", stockUoms: ["Nos", "Nos"], tracked: [false, true] };
  const row = (item_code: string, qty: number, allocation_state: string, lots: unknown[] = []) =>
    ({ line_id: `row-${item_code}`, item_code, stock_uom: "Nos", qty, rate: 10, allocation_state, lots });

  it("accepts ordinary not_required and tracked unallocated zero-lot rows", async () => {
    mocked.mockResolvedValue(reply(200, { message: review({ items: [
      row("ITEM-PLAIN", 5, "not_required"), row("ITEM-TRACKED", 10, "unallocated"),
    ] }) }));
    await expect(createDeliveryDraft(zeroInput, zeroExpected)).resolves.toMatchObject({ name: "MAT-DN-0001" });
  });

  it.each([
    ["ordinary reported as unallocated", [row("ITEM-PLAIN", 5, "unallocated"), row("ITEM-TRACKED", 10, "not_required")]],
    ["tracked reported as not_required", [row("ITEM-PLAIN", 5, "not_required"), row("ITEM-TRACKED", 10, "not_required")]],
    ["tracked reported as allocated with no lots", [row("ITEM-PLAIN", 5, "not_required"), row("ITEM-TRACKED", 10, "allocated")]],
  ])("rejects swapped or wrong zero-lot state: %s", async (_label, items) => {
    mocked.mockResolvedValue(reply(200, { message: review({ items }) }));
    await expect(createDeliveryDraft(zeroInput, zeroExpected)).rejects.toMatchObject({ kind: "unavailable" });
    expect(mocked).toHaveBeenCalledTimes(1);
  });

  it("confirms a valid tracked allocation and preserves an exact null lot expiry", async () => {
    mocked.mockResolvedValue(reply(200, { message: review({ items: [
      reviewedItems[0], { ...reviewedItems[1], lots: [{ batch_no: "B-A", qty: 6, expiry_date: null },
        { batch_no: "B-B", qty: 4, expiry_date: "2030-01-31" }] },
    ] }) }));
    const result = await createDeliveryDraft(input, expected);
    const lots = result.items[1]?.lots ?? [];
    expect(lots.find((lot) => lot.batch_no === "B-A")?.expiry_date).toBeNull();
    expect(lots.find((lot) => lot.batch_no === "B-B")?.expiry_date).toBe("2030-01-31");
    expect(result.items[1]?.allocation_state).toBe("allocated");
  });

  it.each([
    ["tracked count short", { ...zeroExpected, tracked: [false] }],
    ["tracked count long", { ...zeroExpected, tracked: [false, true, true] }],
    ["ordinary row with lots", zeroExpected],
    ["empty currency", { ...zeroExpected, currency: "" }],
    ["empty stock uom", { ...zeroExpected, stockUoms: ["", "Nos"] }],
  ])("does not dispatch on invalid local expectation: %s", async (_label, bad) => {
    const lotted = _label === "ordinary row with lots"
      ? { ...zeroInput, items: [{ ...zeroInput.items[0]!, lots: [{ batch_no: "B-A", qty: 5 }] }, zeroInput.items[1]!] }
      : zeroInput;
    await expect(createDeliveryDraft(lotted, bad)).rejects.toMatchObject({ kind: "rejected" });
    expect(mocked).not.toHaveBeenCalled();
  });
});

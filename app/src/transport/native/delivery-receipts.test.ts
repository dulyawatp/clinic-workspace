import { beforeEach, describe, expect, it, vi } from "vitest";
import { frappeRequest } from "./frappe";
import { ReceiptRequestError } from "./receipt-draft";
import {
  createDeliveryDraft, deliveryDraftInput, readDeliveryStatus, saveDeliveryDraft, submitDeliveryDraft,
  type DeliveryDraftInput,
} from "./delivery-receipts";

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
    ["item code", review({ items: [{ ...reviewedItems[0]!, item_code: "OTHER" }, reviewedItems[1]!] })],
    ["qty", review({ items: [{ ...reviewedItems[0]!, qty: 6 }, reviewedItems[1]!] })],
    ["rate", review({ items: [reviewedItems[0]!, { ...reviewedItems[1]!, rate: 11 }] })],
    ["stock uom", review({ items: [{ ...reviewedItems[0]!, stock_uom: "Box" }, reviewedItems[1]!] })],
    ["split 7+3", review({ items: [reviewedItems[0]!, { ...reviewedItems[1]!,
      lots: [{ batch_no: "B-A", qty: 7, expiry_date: null }, { batch_no: "B-B", qty: 3, expiry_date: null }] }] })],
    ["allocated without lots", review({ items: [reviewedItems[0]!, { ...reviewedItems[1]!, lots: [] }] })],
    ["lots on not_required row", review({ items: [{ ...reviewedItems[0]!,
      lots: [{ batch_no: "B-A", qty: 5, expiry_date: null }] }, reviewedItems[1]!] })],
    ["duplicate line id", review({ items: [reviewedItems[0]!, { ...reviewedItems[1]!, line_id: "row-1" }] })],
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
      reviewedItems[0]!, { ...reviewedItems[1]!, lots: [{ batch_no: "B-A", qty: 6, expiry_date: null },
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
    ["sparse tracked flags", { ...zeroExpected, tracked: [false, undefined] as unknown as boolean[] }],
  ])("does not dispatch on invalid local expectation: %s", async (_label, bad) => {
    const lotted = _label === "ordinary row with lots"
      ? { ...zeroInput, items: [{ ...zeroInput.items[0]!, lots: [{ batch_no: "B-A", qty: 5 }] }, zeroInput.items[1]!] }
      : zeroInput;
    await expect(createDeliveryDraft(lotted, bad)).rejects.toMatchObject({ kind: "rejected" });
    expect(mocked).not.toHaveBeenCalled();
  });
});

const editableReview = (overrides: Record<string, unknown> = {}) => review({
  can_save: true,
  items: [reviewedItems[0]!, { ...reviewedItems[1]!, allocation_state: "unallocated", lots: [] }],
  ...overrides,
});
const actionableReview = (overrides: Record<string, unknown> = {}) => review({
  can_save: false, can_submit: true, submit_version: "b".repeat(64), ...overrides,
});
const dualActionReview = (overrides: Record<string, unknown> = {}) => review({
  can_save: true, can_submit: true, submit_version: "b".repeat(64), ...overrides,
});
const editInput = {
  items: [
    { line_id: "row-1", item_code: "ITEM-PLAIN", qty: 5, rate: 10, lots: [] },
    { line_id: "row-2", item_code: "ITEM-TRACKED", qty: 10, rate: 10,
      lots: [{ batch_no: "B-A", qty: 7 }, { batch_no: "B-B", qty: 3 }] },
  ],
};
const editExpected = { currency: "THB", stockUoms: ["Nos", "Nos"], tracked: [false, true] };
const posted = (source: Record<string, any> = actionableReview()) => {
  const { submit_version: _submitVersion, ...data } = source;
  return { ...data, docstatus: 1 as const, can_save: false as const, can_submit: false as const };
};

describe("delivery with 64 plus fifty 0.1 lots on one item", () => {
  const [plainItem, trackedItem] = input.items;
  if (!plainItem || !trackedItem) throw new Error("Expected plain and tracked delivery item fixtures");
  const lots = Array.from({ length: 51 }, (_, i) => ({ batch_no: `LOT-${i + 1}`, qty: i === 0 ? 64 : 0.1 }));
  const item = { ...trackedItem, qty: 69, lots };
  const delivery = { ...input, items: [item] };
  const expectedItem = { currency: "THB", stockUoms: ["Nos"], tracked: [true] };
  const editItem = { ...item, line_id: "row-2" };
  const reviewedLots = [...lots].reverse().map((lot) => ({ ...lot, expiry_date: null }));
  const [firstReviewedLot, secondReviewedLot] = reviewedLots;
  if (!firstReviewedLot || !secondReviewedLot) throw new Error("Expected two reviewed lot fixtures");
  const row = { ...editItem, stock_uom: "Nos", allocation_state: "allocated" as const, lots: reviewedLots };
  const created = {
    ...review(), items: [row], net_total: 690, grand_total: 690,
    docstatus: 0 as const, can_save: false as const, can_submit: false as const,
  };
  const editable = { ...created, can_save: true as const };
  const actionable = { ...editable, can_submit: true as const, submit_version: "b".repeat(64) };

  it("creates a delivery and sends all 51 allocations", async () => {
    mocked.mockResolvedValue(reply(200, { message: created }));
    await expect(createDeliveryDraft(delivery, expectedItem)).resolves.toEqual(created);
    expect(JSON.parse(String(mocked.mock.calls[0]?.[1]?.body)).items).toEqual([{ ...item, line_id: null }]);
  });

  it("saves an authorized edit without truncating allocations", async () => {
    const unallocated = { ...editable, items: [{ ...row, allocation_state: "unallocated" as const, lots: [] }] };
    mocked.mockResolvedValue(reply(200, { message: actionable }));
    await expect(saveDeliveryDraft(unallocated, { items: [editItem] }, expectedItem)).resolves.toEqual(actionable);
    expect(JSON.parse(String(mocked.mock.calls[0]?.[1]?.body)).items).toEqual([editItem]);
  });

  it("reads and submits an exact 51-lot snapshot", async () => {
    const submitted = posted(actionable);
    mocked.mockResolvedValueOnce(reply(200, { message: actionable }))
      .mockResolvedValueOnce(reply(200, { message: submitted }));
    await expect(readDeliveryStatus({ name: created.name })).resolves.toEqual(actionable);
    await expect(submitDeliveryDraft(actionable)).resolves.toEqual(submitted);
    expect(JSON.parse(String(mocked.mock.calls[1]?.[1]?.body))).toEqual({
      name: created.name, version: actionable.submit_version,
    });
  });

  it.each([
    ["duplicate batch", { lots: [...reviewedLots.slice(1), secondReviewedLot] }],
    ["changed allocation state", { allocation_state: "unallocated" }],
    ["changed lot split", { lots: [...reviewedLots.slice(2),
      { ...firstReviewedLot, qty: 0.05 }, { ...secondReviewedLot, qty: 0.15 }] }],
    ["changed item identity", { item_code: "OTHER" }],
  ])("rejects a create response with %s", async (_label, overrides) => {
    mocked.mockResolvedValue(reply(200, { message: { ...created, items: [{ ...row, ...overrides }] } }));
    await expect(createDeliveryDraft(delivery, expectedItem)).rejects.toMatchObject({ kind: "unavailable" });
    expect(mocked).toHaveBeenCalledTimes(1);
  });

  it("still rejects more than 50 delivery items before sending", async () => {
    const items = Array.from({ length: 51 }, (_, i) => ({ ...plainItem, item_code: `ITEM-${i + 1}` }));
    await expect(createDeliveryDraft({ ...delivery, items }, {
      ...expectedItem, stockUoms: items.map(() => "Nos"), tracked: items.map(() => false),
    })).rejects.toMatchObject({ kind: "rejected" });
    expect(mocked).not.toHaveBeenCalled();
  });
});

describe("edit and submit delivery drafts", () => {
  it("edits only an authorized frozen draft and preserves row identity", async () => {
    const response = editableReview({ items: [reviewedItems[0]!, {
      ...reviewedItems[1]!, lots: [{ batch_no: "B-B", qty: 3, expiry_date: null },
        { batch_no: "B-A", qty: 7, expiry_date: "2030-01-31" }],
    }] });
    mocked.mockResolvedValue(reply(200, { message: response }));
    const result = await import("./delivery-receipts").then(({ saveDeliveryDraft }) =>
      saveDeliveryDraft(editableReview() as never, editInput, editExpected));
    expect(result.items.map((row) => row.line_id)).toEqual(["row-1", "row-2"]);
    expect(result.items[1]?.lots.find((entry) => entry.batch_no === "B-B")?.expiry_date).toBeNull();
    const [method, init] = mocked.mock.calls[0] ?? [];
    expect(method).toBe("clinic_ui.api.purchase_receipts.save_delivery_draft");
    expect(JSON.parse(String(init?.body))).toEqual({
      name: "MAT-DN-0001", version: VERSION, company: "Clinic Co", supplier: "SUP-1",
      supplier_delivery_note: "DN-0001", warehouse: "Stores - C", items: editInput.items,
    });
  });

  it("does not dispatch an edit without editable authority or with changed row identity", async () => {
    const { saveDeliveryDraft } = await import("./delivery-receipts");
    await expect(saveDeliveryDraft(review() as never, editInput, editExpected)).rejects.toMatchObject({ kind: "rejected" });
    await expect(saveDeliveryDraft(editableReview() as never, {
      ...editInput, items: [{ ...editInput.items[0]!, line_id: "new-row" }, editInput.items[1]!],
    }, editExpected)).rejects.toMatchObject({ kind: "rejected" });
    expect(mocked).not.toHaveBeenCalled();
  });

  it("accepts both edit and submit authority on a fully allocated draft", async () => {
    const { saveDeliveryDraft } = await import("./delivery-receipts");
    mocked.mockResolvedValue(reply(200, { message: dualActionReview({ items: [reviewedItems[0]!, {
      ...reviewedItems[1]!, lots: [{ batch_no: "B-A", qty: 7, expiry_date: null },
        { batch_no: "B-B", qty: 3, expiry_date: null }],
    }] }) }));
    await expect(saveDeliveryDraft(dualActionReview() as never, editInput, editExpected))
      .resolves.toMatchObject({ can_save: true, can_submit: true });
    expect(mocked).toHaveBeenCalledTimes(1);
  });

  it("accepts a conservative read-only edit response to require a fresh exact read", async () => {
    const { saveDeliveryDraft } = await import("./delivery-receipts");
    mocked.mockResolvedValue(reply(200, { message: review({ items: [reviewedItems[0]!, {
      ...reviewedItems[1]!, lots: [{ batch_no: "B-A", qty: 7, expiry_date: null },
        { batch_no: "B-B", qty: 3, expiry_date: null }],
    }] }) }));
    await expect(saveDeliveryDraft(editableReview() as never, editInput, editExpected))
      .resolves.toMatchObject({ can_save: false, can_submit: false });
  });

  it("rejects quantity or rate drift before dispatch and amount drift after edit", async () => {
    const { saveDeliveryDraft } = await import("./delivery-receipts");
    await expect(saveDeliveryDraft(editableReview() as never, {
      items: [{ ...editInput.items[0]!, qty: 6 }, editInput.items[1]!],
    }, editExpected)).rejects.toMatchObject({ kind: "rejected" });
    await expect(saveDeliveryDraft(editableReview() as never, {
      items: [editInput.items[0]!, { ...editInput.items[1]!, rate: 11 }],
    }, editExpected)).rejects.toMatchObject({ kind: "rejected" });
    expect(mocked).not.toHaveBeenCalled();
    mocked.mockResolvedValue(reply(200, { message: editableReview({
      net_total: 151,
      items: [reviewedItems[0]!, { ...reviewedItems[1]!, allocation_state: "allocated",
        lots: [{ batch_no: "B-A", qty: 7, expiry_date: null },
          { batch_no: "B-B", qty: 3, expiry_date: null }] }],
    }) }));
    await expect(saveDeliveryDraft(editableReview() as never, editInput, editExpected))
      .rejects.toMatchObject({ kind: "unavailable" });
  });

  it.each([
    ["swapped row IDs", editableReview({ items: [{ ...reviewedItems[0]!, line_id: "row-2" },
      { ...reviewedItems[1]!, line_id: "row-1", allocation_state: "allocated", lots: [
        { batch_no: "B-A", qty: 7, expiry_date: null }, { batch_no: "B-B", qty: 3, expiry_date: null },
      ] }] })],
    ["repeated row IDs", editableReview({ items: [reviewedItems[0]!, { ...reviewedItems[1]!, line_id: "row-1" }] })],
    ["wrong split", editableReview({ items: [reviewedItems[0]!, { ...reviewedItems[1]!, allocation_state: "allocated",
      lots: [{ batch_no: "B-A", qty: 6, expiry_date: null }, { batch_no: "B-B", qty: 4, expiry_date: null }] }] })],
    ["posted result", posted()],
  ])("treats an edit response with %s as unavailable", async (_label, response) => {
    const { saveDeliveryDraft } = await import("./delivery-receipts");
    mocked.mockResolvedValue(reply(200, { message: response }));
    await expect(saveDeliveryDraft(editableReview() as never, editInput, editExpected))
      .rejects.toMatchObject({ kind: "unavailable" });
  });

  it("submits only with separate submit authority and the submit version", async () => {
    const { submitDeliveryDraft } = await import("./delivery-receipts");
    mocked.mockResolvedValue(reply(200, { message: posted() }));
    const result = await submitDeliveryDraft(actionableReview() as never);
    expect(result.docstatus).toBe(1);
    const [method, init] = mocked.mock.calls[0] ?? [];
    expect(method).toBe("clinic_ui.api.purchase_receipts.submit_delivery_draft");
    expect(JSON.parse(String(init?.body))).toEqual({ name: "MAT-DN-0001", version: "b".repeat(64) });
  });

  it("rejects locally unauthorized draft snapshots without dispatch", async () => {
    const { submitDeliveryDraft } = await import("./delivery-receipts");
    const cases = [
      review(), editableReview(), actionableReview({ submit_version: VERSION }),
      actionableReview({ submit_version: "B".repeat(64) }),
      editableReview({ submit_version: "c".repeat(64) }),
      dualActionReview({ items: [reviewedItems[0]!, {
        ...reviewedItems[1]!, allocation_state: "unallocated", lots: [],
      }] }),
    ];
    for (const candidate of cases) {
      await expect(submitDeliveryDraft(candidate as never)).rejects.toMatchObject({ kind: "rejected" });
    }
    expect(mocked).not.toHaveBeenCalled();
  });

  it.each([
    ["swapped rows", posted({ items: [reviewedItems[1]!, reviewedItems[0]!] })],
    ["repeated IDs", posted({ items: [reviewedItems[0]!, { ...reviewedItems[1]!, line_id: "row-1" }] })],
    ["wrong lot split", posted({ items: [reviewedItems[0]!, { ...reviewedItems[1]!, lots: [
      { batch_no: "B-A", qty: 7, expiry_date: null }, { batch_no: "B-B", qty: 3, expiry_date: null },
    ] }] })],
    ["malformed posted flags", { ...posted(), can_submit: true }],
    ["unverified posted status", { ...posted(), posted_verification: "unverified" }],
    ["changed expiry snapshot", posted({ items: [reviewedItems[0]!, { ...reviewedItems[1]!,
      lots: [{ batch_no: "B-B", qty: 4, expiry_date: "2032-01-01" },
        { batch_no: "B-A", qty: 6, expiry_date: "2030-01-31" }] }] })],
  ])("rejects submit response with %s as unavailable", async (_label, response) => {
    const { submitDeliveryDraft } = await import("./delivery-receipts");
    mocked.mockResolvedValue(reply(200, { message: response }));
    await expect(submitDeliveryDraft(actionableReview() as never)).rejects.toMatchObject({ kind: "unavailable" });
  });

  it("matches posted recovery only against the exact reviewed snapshot", async () => {
    const { matchesPostedDelivery } = await import("./delivery-receipts");
    expect(matchesPostedDelivery(actionableReview() as never, posted() as never)).toBe(true);
    expect(matchesPostedDelivery(actionableReview() as never, posted({ company: "Other Co" }) as never)).toBe(false);
    expect(matchesPostedDelivery(actionableReview() as never, review() as never)).toBe(false);
    expect(matchesPostedDelivery(actionableReview() as never, null)).toBe(false);
    expect(matchesPostedDelivery(review() as never, posted() as never)).toBe(false);
  });

  it("rejects the unpublished posted status extension on every lookup", async () => {
    const response = { ...posted(), posted_verification: "unverified" };
    mocked.mockImplementation(async () => reply(200, { message: response }));
    await expect(readDeliveryStatus({ name: "MAT-DN-0001" })).rejects.toMatchObject({ kind: "unavailable" });
    await expect(readDeliveryStatus({ company: "Clinic Co", supplier: "SUP-1", supplier_delivery_note: "DN-0001" }))
      .rejects.toMatchObject({ kind: "unavailable" });
  });

  it.each([
    ["cancelled state", { docstatus: 2 }],
    ["save authority", { can_save: true }],
    ["submit authority", { can_submit: true }],
    ["submit token", { submit_version: "b".repeat(64) }],
    ["extra fields", { extra: true }],
    ["unallocated items", { items: [{ ...reviewedItems[0]!, allocation_state: "unallocated", lots: [] }] }],
  ])("rejects posted exact reads with %s", async (_label, changes) => {
    mocked.mockResolvedValue(reply(200, { message: { ...posted(), ...changes } }));
    await expect(readDeliveryStatus({ name: "MAT-DN-0001" })).rejects.toMatchObject({ kind: "unavailable" });
  });

  it("status by exact key returns no action authority and rejects malformed posted flag combinations", async () => {
    mocked.mockResolvedValueOnce(reply(200, { message: review() }));
    const status = await readDeliveryStatus({ company: "Clinic Co", supplier: "SUP-1", supplier_delivery_note: "DN-0001" });
    expect(status?.can_submit).toBe(false);
    const { submitDeliveryDraft } = await import("./delivery-receipts");
    await expect(submitDeliveryDraft(status as never)).rejects.toMatchObject({ kind: "rejected" });
    mocked.mockResolvedValueOnce(reply(200, { message: { ...posted(), can_save: true } }));
    await expect(readDeliveryStatus({ name: "MAT-DN-0001" })).rejects.toMatchObject({ kind: "unavailable" });
    expect(mocked).toHaveBeenCalledTimes(2);
  });

  it("allows action authority only from exact-name status, never from a delivery key", async () => {
    const { submitDeliveryDraft } = await import("./delivery-receipts");
    mocked.mockResolvedValueOnce(reply(200, { message: actionableReview() }));
    const byName = await readDeliveryStatus({ name: "MAT-DN-0001" });
    expect(byName?.can_submit).toBe(true);
    mocked.mockResolvedValueOnce(reply(200, { message: posted() }));
    await expect(submitDeliveryDraft(byName as never)).resolves.toMatchObject({ docstatus: 1 });
    mocked.mockResolvedValueOnce(reply(200, { message: actionableReview() }));
    await expect(readDeliveryStatus({
      company: "Clinic Co", supplier: "SUP-1", supplier_delivery_note: "DN-0001",
    })).rejects.toMatchObject({ kind: "unavailable" });
    expect(mocked).toHaveBeenCalledTimes(3);
  });

  it("accepts dual authority from exact-name status and can use each distinct token", async () => {
    const { saveDeliveryDraft, submitDeliveryDraft } = await import("./delivery-receipts");
    mocked.mockResolvedValueOnce(reply(200, { message: dualActionReview() }));
    const exact = await readDeliveryStatus({ name: "MAT-DN-0001" });
    expect(exact).toMatchObject({ can_save: true, can_submit: true });
    mocked.mockResolvedValueOnce(reply(200, { message: dualActionReview({ items: [reviewedItems[0]!, {
      ...reviewedItems[1]!, lots: [{ batch_no: "B-A", qty: 7, expiry_date: null },
        { batch_no: "B-B", qty: 3, expiry_date: null }],
    }] }) }));
    const edited = await saveDeliveryDraft(exact as never, editInput, editExpected);
    expect(edited).toMatchObject({ can_save: true, can_submit: true });
    mocked.mockResolvedValueOnce(reply(200, { message: posted(edited as Record<string, any>) }));
    await expect(submitDeliveryDraft(edited as never)).resolves.toMatchObject({ docstatus: 1 });
    const calls = mocked.mock.calls.slice(1);
    expect(JSON.parse(String(calls[0]?.[1]?.body))).toMatchObject({ version: VERSION });
    expect(JSON.parse(String(calls[1]?.[1]?.body))).toEqual({ name: "MAT-DN-0001", version: "b".repeat(64) });
  });

  it("accepts a strict editable status only by exact name", async () => {
    mocked.mockResolvedValue(reply(200, { message: editableReview() }));
    const status = await readDeliveryStatus({ name: "MAT-DN-0001" });
    expect(status?.can_save).toBe(true);
    expect(status?.can_submit).toBe(false);
  });
});

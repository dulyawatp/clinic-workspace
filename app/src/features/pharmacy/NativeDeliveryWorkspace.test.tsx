import { webcrypto } from "node:crypto";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { installDialogMethods } from "../../test/dialog";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { setClinicRequestContext } from "../../transport/native/frappe";
import * as deliveryTransport from "../../transport/native/delivery-receipts";
import type { DeliveryEditInput, DeliveryEditReview } from "../../transport/native/delivery-receipts";
import { NativeDeliveryWorkspace } from "./NativeDeliveryWorkspace";
import { PharmacyReceivePage } from "./PharmacyReceivePage";
import { receiptDraftGuardKeys, receiptPostGuardKey } from "./receipt-write-intent";

const method = "/api/method/clinic_ui.api.purchase_receipts.";
const inventoryMethod = "/api/method/clinic_ui.api.inventory.";
const path = ROUTES.pharmacyReceive;
const key = { company: "Clinic Co", supplier: "Supply Co", supplier_delivery_note: "DN-7" };
const options = {
  companies: [{ name: "Clinic Co", currency: "THB" }, { name: "Other Co", currency: "THB" }],
  suppliers: [{ name: "Supply Co" }], items: [], can_create: true,
  warehouses: [{ name: "Main stores", company: "Clinic Co" }, { name: "Other store", company: "Other Co" }],
};
const lines = [
  { line_id: "ROW-A", item_code: "PLAIN", stock_uom: "Box", qty: 5, rate: 2, allocation_state: "not_required", lots: [] },
  { line_id: "ROW-B", item_code: "TRACKED", stock_uom: "Box", qty: 10, rate: 3, allocation_state: "unallocated", lots: [] },
];
const review = {
  ...key, name: "PR-7", warehouse: "Main stores", currency: "THB", posting_date: "2026-12-01",
  net_total: 40, grand_total: 40, items: lines, docstatus: 0, can_save: false, can_submit: false,
  version: "a".repeat(64),
};
const allocated = [{ ...lines[0] }, { ...lines[1], allocation_state: "allocated",
  lots: [{ batch_no: "LOT-X", qty: 10, expiry_date: "2027-01-01" }] }];
const editReview = { ...review, can_save: true };
const postReview = { ...editReview, items: allocated, can_submit: true, submit_version: "b".repeat(64) };
const posted = { ...review, items: allocated, version: "c".repeat(64), docstatus: 1 };

vi.mock("./NativeDeliveryLotEditor", () => ({
  NativeDeliveryLotEditor: ({ snapshot, busy, onSave }: {
    snapshot: DeliveryEditReview; busy: boolean; onSave: (input: DeliveryEditInput) => void;
  }) => <button disabled={busy} onClick={() => onSave({ items: snapshot.items.map((row) => ({
    line_id: row.line_id, item_code: row.item_code, qty: row.qty, rate: row.rate,
    lots: row.line_id === "ROW-B" ? [{ batch_no: "LOT-X", qty: 10 }] : [],
  })) })}>Save test lot assignments</button>,
}));

const reply = (message: unknown) => HttpResponse.json({ message });
const open = () => renderWithDataRouter([{ path, element: <PharmacyReceivePage /> }],
  { initialEntries: [`${path}?view=new`], role: "PHA", sessionMode: "live" });
const openExact = () => renderWithDataRouter([{ path, element: <NativeDeliveryWorkspace receiptName="PR-7" /> }],
  { initialEntries: [path], role: "PHA", sessionMode: "live" });
const held = new Set<string>();
let locksAvailable = true;
const locks = {
  request: vi.fn(async (name: string, _: LockOptions, callback: (lock: Lock | null) => Promise<unknown>) => {
    if (held.has(name)) return callback(null);
    held.add(name);
    try { return await callback({ name, mode: "exclusive" }); }
    finally { held.delete(name); }
  }),
};
const setOptions = (can_record_delivery?: unknown) =>
  server.use(http.post(`${method}options`, () => reply({ ...options, can_record_delivery })));

async function header() {
  await screen.findByRole("button", { name: "Record delivery" });
  fireEvent.change(screen.getByLabelText("Supplier’s delivery reference"), { target: { value: "DN-7" } });
  fireEvent.change(screen.getByLabelText("Supplier", { exact: true }), { target: { value: "Supply Co" } });
  fireEvent.change(screen.getByLabelText("Company", { exact: true }), { target: { value: "Clinic Co" } });
  fireEvent.change(screen.getByLabelText("Destination warehouse"), { target: { value: "Main stores" } });
}

async function mixed() {
  await header();
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Add item" }));
  await user.type(screen.getByRole("searchbox", { name: "Item code or name" }), "box");
  await user.click(screen.getByRole("button", { name: "Search" }));
  const choose = await screen.findByRole("button", { name: /Plain gauze/ });
  await user.click(choose);
  const add = screen.queryByRole("button", { name: /Tracked gauze/ });
  if (!add) {
    await user.click(screen.getByRole("button", { name: "Add item" }));
  }
  await user.click(await screen.findByRole("button", { name: /Tracked gauze/ }));
  const qtys = screen.getAllByRole("spinbutton", { name: "Received quantity (Box)" });
  const rates = screen.getAllByRole("spinbutton", { name: /Unit purchase cost/ });
  fireEvent.change(qtys[0]!, { target: { value: "5" } });
  fireEvent.change(qtys[1]!, { target: { value: "10" } });
  fireEvent.change(rates[0]!, { target: { value: "2" } });
  fireEvent.change(rates[1]!, { target: { value: "3" } });
  return user;
}

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  vi.stubGlobal("crypto", webcrypto);
  vi.stubGlobal("navigator", new Proxy(navigator, {
    get: (target, key) => key === "locks" ? (locksAvailable ? locks : undefined) : Reflect.get(target, key, target),
  }));
  locksAvailable = true;
  locks.request.mockClear();
  held.clear();
  localStorage.setItem(LOCALE_KEY, "en");
  server.use(
    http.post(`${inventoryMethod}stock_item_setup_options`, () => reply({ item_groups: [], uoms: [], can_create: false })),
    http.get(NATIVE_BOOTSTRAP, () => reply({
      mode: "live", sessionEpoch: "delivery-epoch", csrfToken: "native-csrf",
      user: { id: "delivery-pharmacy", displayName: "Pharmacy", roles: ["PHA"] },
      eligibleWorkspaces: ["PHA"], capabilities: { "write.stock.receive": "enabled" },
    })),
    http.get("/api/resource/Item", () => HttpResponse.json({ data: [
      { name: "PLAIN", item_code: "PLAIN", item_name: "Plain gauze", stock_uom: "Box", disabled: 0,
        is_stock_item: 1, has_batch_no: 0 },
      { name: "TRACKED", item_code: "TRACKED", item_name: "Tracked gauze", stock_uom: "Box", disabled: 0,
        is_stock_item: 1, has_batch_no: 1 },
    ] })),
  );
});

it("keeps receipt fields and rows mounted; exact setup item needs explicit receipt selection", async () => {
  const restore = installDialogMethods();
  try {
    setOptions(true);
    const item = { code: "NEW", name: "New supply", group: "Supplies", uom: "Box", tracking: "ordinary", track_expiry: false };
    const create = vi.fn();
    const receiptWrite = vi.fn();
    server.use(
      http.post(`${method}save_delivery_draft`, () => { receiptWrite(); return new HttpResponse(null, { status: 500 }); }),
      http.post(`${method}submit_delivery_draft`, () => { receiptWrite(); return new HttpResponse(null, { status: 500 }); }),
      http.post(`${inventoryMethod}stock_item_setup_options`, () => reply({ item_groups: ["Supplies"], uoms: ["Box"], can_create: true })),
      http.post(`${inventoryMethod}create_stock_item`, async ({ request }) => {
        create(await request.json());
        return reply(item);
      }),
    );
    open();
    const user = await mixed();
    await user.click(await screen.findByRole("button", { name: "New stock item" }));
    const dialog = within(screen.getByRole("dialog", { name: "New stock item" }));
    await user.type(dialog.getByLabelText("Item code"), item.code);
    await user.type(dialog.getByLabelText("Item name"), item.name);
    await user.selectOptions(dialog.getByLabelText("Item group"), item.group);
    await user.selectOptions(dialog.getByLabelText("Stock unit"), item.uom);
    await user.click(dialog.getByRole("button", { name: "Create stock item" }));
    expect(await dialog.findByText("Stock item NEW verified.")).toBeVisible();
    expect(dialog.queryByRole("button", { name: "Add batch" })).not.toBeInTheDocument();
    server.use(http.get("/api/resource/Item", ({ request }) => {
      const query = new URL(request.url).searchParams;
      const filters = JSON.parse(query.get("filters")!);
      const row = { name: "NEW", item_code: "NEW", item_name: "New supply", stock_uom: "Box",
        disabled: 0, is_stock_item: 1, has_batch_no: 0 };
      return HttpResponse.json({ data: filters.item_code === item.code && !query.has("or_filters")
        ? [row, { ...row, name: "new", item_code: "new" }, { ...row, name: "wrong-unit", stock_uom: "Each" }]
        : Array.from({ length: 26 }, (_, n) => ({ ...row, name: `A-NEW-${n}`, item_code: `A-NEW-${n}` })) });
    }));
    await user.click(dialog.getByRole("button", { name: "Find item in receipt" }));
    const result = await screen.findByRole("button", { name: /New supply · NEW/ });
    expect(screen.getAllByRole("button", { name: /New supply · NEW/i })).toHaveLength(1);
    expect(screen.getAllByRole("spinbutton", { name: "Received quantity (Box)" })).toHaveLength(2);
    await user.click(result);
    const qtys = screen.getAllByRole("spinbutton", { name: "Received quantity (Box)" });
    expect(qtys).toHaveLength(3);
    expect(qtys[0]).toHaveValue(5);
    expect(qtys[1]).toHaveValue(10);
    expect(screen.getByLabelText("Supplier’s delivery reference")).toHaveValue("DN-7");
    expect(create).toHaveBeenCalledExactlyOnceWith(item);
    expect(receiptWrite).not.toHaveBeenCalled();
  } finally { restore(); }
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

it("reopens the created name before saving lot assignments to the same immutable lines", async () => {
  setOptions(true);
  const reads: unknown[] = [];
  const saves: unknown[] = [];
  server.use(http.post(`${method}delivery_status`, async ({ request }) => {
    reads.push(await request.json());
    return reply(editReview);
  }), http.post(`${method}save_delivery_draft`, async ({ request }) => {
    saves.push(await request.json());
    return reply(saves.length === 1 ? review : { ...postReview, version: "d".repeat(64) });
  }));
  open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByRole("heading", { name: "Receipt PR-7" });
  expect(reads).toEqual([]);
  expect(screen.queryByRole("button", { name: "Edit draft" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Review exact receipt PR-7" }));
  await user.click(await screen.findByRole("button", { name: "Edit draft" }));
  await user.click(screen.getByRole("button", { name: "Save test lot assignments" }));
  await screen.findByRole("button", { name: "Review receipt" });
  expect(reads).toEqual([{ name: "PR-7" }]);
  expect(saves[1]).toEqual({ ...key, warehouse: "Main stores", name: "PR-7", version: review.version,
    items: [
      { line_id: "ROW-A", item_code: "PLAIN", qty: 5, rate: 2, lots: [] },
      { line_id: "ROW-B", item_code: "TRACKED", qty: 10, rate: 3, lots: [{ batch_no: "LOT-X", qty: 10 }] },
    ] });
});

it("keeps exact review read-only without explicit server grants", async () => {
  setOptions(true);
  server.use(http.post(`${method}delivery_status`, () => reply(review)));
  openExact();
  await screen.findByRole("heading", { name: "Receipt PR-7" });
  expect(screen.queryByRole("button", { name: "Edit draft" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Review receipt" })).not.toBeInTheDocument();
});

it("posts once after deliberate exact recheck and recovers uncertainty without replay", async () => {
  setOptions(true);
  const reads: unknown[] = [];
  const submits: unknown[] = [];
  let status: unknown = { ...postReview, can_save: false };
  const postKey = receiptPostGuardKey(review.name);
  server.use(http.post(`${method}delivery_status`, async ({ request }) => {
    reads.push(await request.json());
    return reply(status);
  }), http.post(`${method}submit_delivery_draft`, async ({ request }) => {
    submits.push(await request.json());
    expect(held.has(receiptDraftGuardKeys(key)[0])).toBe(true);
    expect(held.has(postKey)).toBe(true);
    expect(localStorage.getItem(postKey)).toMatch(/^delivery-post-v1:[\da-f]{64}:[\da-f-]{36}$/);
    return new HttpResponse(null, { status: 503 });
  }));
  openExact();
  const user = userEvent.setup();
  await screen.findByRole("heading", { name: "Receipt PR-7" });
  expect(screen.queryByRole("button", { name: "Edit draft" })).not.toBeInTheDocument();
  await user.click(await screen.findByRole("button", { name: "Review receipt" }));
  const post = await screen.findByRole("button", { name: "Post receipt" });
  expect(reads).toEqual([{ name: "PR-7" }, { name: "PR-7" }]);
  expect(submits).toEqual([]);
  fireEvent.click(post);
  fireEvent.click(post);
  await screen.findByText(/Posting couldn’t be confirmed/);
  const check = screen.getByRole("button", { name: "Check receipt status" });
  await user.click(check);
  await waitFor(() => expect(check).toBeEnabled());
  expect(reads).toHaveLength(3);
  expect(screen.queryByRole("button", { name: "Review receipt" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(localStorage.getItem(postKey)).not.toBeNull();
  status = posted;
  await user.click(check);
  await screen.findByText("Posted · Read-only", { exact: true });
  expect(submits).toEqual([{ name: "PR-7", version: postReview.submit_version }]);
  expect(reads).toEqual(Array.from({ length: 4 }, () => ({ name: "PR-7" })));
  expect(screen.queryByRole("button", { name: "Edit draft" })).not.toBeInTheDocument();
  expect(localStorage.getItem(postKey)).toBeNull();
});

it("does not enter confirmation when the fresh exact post snapshot changed", async () => {
  setOptions(true);
  let status = postReview;
  const post = vi.fn();
  server.use(http.post(`${method}delivery_status`, () => reply(status)),
    http.post(`${method}submit_delivery_draft`, post));
  openExact();
  const user = userEvent.setup();
  const reviewButton = await screen.findByRole("button", { name: "Review receipt" });
  status = { ...postReview, posting_date: "2026-12-02", submit_version: "e".repeat(64) };
  await user.click(reviewButton);
  await screen.findByText(/The delivery or receipt has changed/);
  expect(screen.getByText("2026-12-02")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(post).not.toHaveBeenCalled();
});

it("refreshes changed receipt facts from exact status and requires a new Review step", async () => {
  setOptions(true);
  let status: unknown = postReview;
  const post = vi.fn();
  server.use(http.post(`${method}delivery_status`, () => reply(status)),
    http.post(`${method}submit_delivery_draft`, post));
  openExact();
  const user = userEvent.setup();
  const reviewButton = await screen.findByRole("button", { name: "Review receipt" });
  status = null;
  await user.click(reviewButton);
  const check = await screen.findByRole("button", { name: "Review exact receipt PR-7" });
  status = { ...postReview, posting_date: "2026-12-02", submit_version: "e".repeat(64) };
  await user.click(check);
  const freshReview = await screen.findByRole("button", { name: "Review receipt" });
  expect(screen.getByText("2026-12-02")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(post).not.toHaveBeenCalled();
  await user.click(freshReview);
  await screen.findByRole("button", { name: "Post receipt" });
  expect(post).not.toHaveBeenCalled();
});

it.each([
  { action: "save_delivery_draft", opener: "Edit draft", final: "Save test lot assignments",
    code: "STALE_VERSION", markerKey: receiptDraftGuardKeys(key)[0] },
  { action: "submit_delivery_draft", opener: "Review receipt", final: "Post receipt",
    code: "OPERATION_CONFLICT", markerKey: receiptPostGuardKey(review.name) },
])("refreshes after definitive $code from $action without a repeat write", async ({
  action, opener, final, code, markerKey,
}) => {
  setOptions(true);
  const reads: unknown[] = [];
  let status = action === "submit_delivery_draft" ? postReview : editReview;
  const write = vi.fn(() => {
    expect(localStorage.getItem(markerKey)).not.toBeNull();
    status = { ...postReview, posting_date: "2026-12-02", submit_version: "e".repeat(64) };
    return HttpResponse.json({ message: { code } }, { status: 409 });
  });
  server.use(http.post(`${method}${action}`, write), http.post(`${method}delivery_status`, async ({ request }) => {
    reads.push(await request.json());
    return reply(status);
  }));
  openExact();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: opener }));
  await user.click(await screen.findByRole("button", { name: final }));
  await screen.findByText("2026-12-02");
  expect(screen.queryByRole("button", { name: final })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Review receipt" })).toBeEnabled();
  expect(localStorage.getItem(markerKey)).toBeNull();
  expect(write).toHaveBeenCalledTimes(1);
  expect(reads).toEqual(Array.from({ length: action === "submit_delivery_draft" ? 3 : 2 }, () => ({ name: "PR-7" })));
});

it("does not unlock an unstructured post conflict on a changed exact draft", async () => {
  setOptions(true);
  const markerKey = receiptPostGuardKey(review.name);
  let status = postReview;
  const post = vi.fn(() => new HttpResponse(null, { status: 409 }));
  server.use(http.post(`${method}delivery_status`, () => reply(status)),
    http.post(`${method}submit_delivery_draft`, post));
  openExact();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Review receipt" }));
  await user.click(await screen.findByRole("button", { name: "Post receipt" }));
  const check = await screen.findByRole("button", { name: "Check receipt status" });
  const marker = localStorage.getItem(markerKey);
  expect(marker).not.toBeNull();
  status = { ...postReview, posting_date: "2026-12-02", submit_version: "e".repeat(64) };
  await user.click(check);
  await waitFor(() => expect(check).toBeEnabled());
  expect(localStorage.getItem(markerKey)).toBe(marker);
  expect(screen.queryByRole("button", { name: "Review receipt" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(post).toHaveBeenCalledTimes(1);
});

it.each([
  { opener: "Edit draft", final: "Save test lot assignments", markerKey: receiptDraftGuardKeys(key)[0] },
  { opener: "Review receipt", final: "Post receipt", markerKey: receiptPostGuardKey(review.name) },
])("keeps a mismatched $final success guarded at the workspace seam", async ({ opener, final, markerKey }) => {
  setOptions(true);
  const mismatchedPosted = deliveryTransport.deliveryReview.parse({ ...posted, posting_date: "2026-12-02" });
  if (mismatchedPosted.docstatus !== 1) throw new Error("Expected a posted fixture");
  // Bypass the transport's own success matching to exercise workspace's guard-clear boundary.
  const write = opener === "Edit draft"
    ? vi.spyOn(deliveryTransport, "saveDeliveryDraft").mockResolvedValueOnce(deliveryTransport.deliveryEditResponse.parse(editReview))
    : vi.spyOn(deliveryTransport, "submitDeliveryDraft").mockResolvedValueOnce(mismatchedPosted);
  server.use(http.post(`${method}delivery_status`, () => reply(opener === "Edit draft" ? editReview : postReview)));
  openExact();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: opener }));
  await user.click(await screen.findByRole("button", { name: final }));
  const check = await screen.findByRole("button", { name: "Check receipt status" });
  const marker = localStorage.getItem(markerKey);
  expect(marker).not.toBeNull();
  await user.click(check);
  await waitFor(() => expect(check).toBeEnabled());
  expect(localStorage.getItem(markerKey)).toBe(marker);
  expect(screen.queryByRole("button", { name: "Edit draft" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Review receipt" })).not.toBeInTheDocument();
  expect(write).toHaveBeenCalledTimes(1);
});

it("keeps uncertain edits read-only until exact lot assignments match", async () => {
  setOptions(true);
  const canonical = receiptDraftGuardKeys(key)[0];
  const save = vi.fn(() => {
    expect(held.has(canonical)).toBe(true);
    expect(localStorage.getItem(canonical)).toMatch(/^delivery-edit-v1:[\da-f]{64}:[\da-f-]{36}$/);
    return new HttpResponse(null, { status: 503 });
  });
  const reads: unknown[] = [];
  let status: unknown = editReview;
  server.use(http.post(`${method}save_delivery_draft`, save), http.post(`${method}delivery_status`, async ({ request }) => {
    reads.push(await request.json());
    return reply(status);
  }));
  openExact();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit draft" }));
  const saveButton = screen.getByRole("button", { name: "Save test lot assignments" });
  fireEvent.click(saveButton);
  fireEvent.click(saveButton);
  const check = await screen.findByRole("button", { name: "Check receipt status" });
  await user.click(check);
  await waitFor(() => expect(check).toBeEnabled());
  expect(localStorage.getItem(canonical)).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Edit draft" })).not.toBeInTheDocument();
  status = { ...postReview, version: "d".repeat(64) };
  await user.click(check);
  await screen.findByRole("button", { name: "Review receipt" });
  expect(localStorage.getItem(canonical)).toBeNull();
  expect(save).toHaveBeenCalledTimes(1);
  expect(reads).toEqual(Array.from({ length: 3 }, () => ({ name: "PR-7" })));
});

it.each([receiptDraftGuardKeys(key)[0], receiptPostGuardKey(review.name)])(
  "does not start writes or clear a foreign intent at %s", async (markerKey) => {
    setOptions(true);
    localStorage.setItem(markerKey, "foreign-write-marker");
    const status = vi.fn(() => reply(postReview));
    server.use(http.post(`${method}delivery_status`, status));
    openExact();
    const user = userEvent.setup();
    const check = await screen.findByRole("button", { name: "Check receipt status" });
    await user.click(check);
    await waitFor(() => expect(status).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole("button", { name: "Edit draft" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review receipt" })).not.toBeInTheDocument();
    expect(localStorage.getItem(markerKey)).toBe("foreign-write-marker");
  },
);

it.each([undefined, false, "true"])("retains legacy entry for capability %s", async (capability) => {
  setOptions(capability);
  const save = vi.fn();
  const check = vi.fn();
  server.use(http.post(`${method}save_delivery_draft`, save), http.post(`${method}delivery_status`, check));
  open();
  await screen.findByRole("searchbox", { name: "Item code or name" });
  expect(screen.queryByRole("button", { name: "Record delivery" })).not.toBeInTheDocument();
  expect(save).not.toHaveBeenCalled();
  expect(check).not.toHaveBeenCalled();
});

it("does not switch an already interactive legacy entry after options fail", async () => {
  const calls = vi.fn(() => new HttpResponse(null, { status: 503 }));
  server.use(http.post(`${method}options`, calls));
  open();
  const legacySearch = await screen.findByRole("searchbox", { name: "Item code or name" });
  fireEvent.change(legacySearch, { target: { value: "gauze" } });
  const later = vi.fn(() => reply({ ...options, can_record_delivery: true }));
  server.use(http.post(`${method}options`, later));
  fireEvent.change(legacySearch, { target: { value: "gauze box" } });
  expect(legacySearch).toHaveValue("gauze box");
  expect(screen.queryByRole("button", { name: "Record delivery" })).not.toBeInTheDocument();
  expect(calls).toHaveBeenCalled();
  expect(later).not.toHaveBeenCalled();
});

it("records one mixed native draft and does not silently move rows to another company", async () => {
  setOptions(true);
  const requests: unknown[] = [];
  server.use(http.post(`${method}save_delivery_draft`, async ({ request }) => {
    expect(request.headers.get("X-Clinic-Workspace")).toBe("PHA");
    expect(request.headers.get("X-Clinic-Session-Epoch")).toBe("delivery-epoch");
    expect(Object.keys(localStorage).some((name) => name.startsWith("clinic.receipt.draft."))).toBe(true);
    requests.push(await request.json());
    return reply(review);
  }));
  open();
  await mixed();
  fireEvent.change(screen.getByLabelText("Company", { exact: true }), { target: { value: "Other Co" } });
  expect(screen.getByLabelText("Company", { exact: true })).toHaveValue("Clinic Co");
  const record = screen.getByRole("button", { name: "Record delivery" });
  fireEvent.click(record);
  fireEvent.click(record);
  await screen.findByRole("heading", { name: "Receipt PR-7" });
  const unload = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(unload);
  expect(unload.defaultPrevented).toBe(false);
  expect(requests).toEqual([{ ...key, warehouse: "Main stores", items: [
    { line_id: null, item_code: "PLAIN", qty: 5, rate: 2, lots: [] },
    { line_id: null, item_code: "TRACKED", qty: 10, rate: 3, lots: [] },
  ] }]);
});

it("keeps mismatched empty tracking uncertain and requires deliberate two-step recovery after reload", async () => {
  setOptions(true);
  const save = vi.fn(() => reply({ ...review, items: [lines[0], { ...lines[1], allocation_state: "not_required" }] }));
  const reads: unknown[] = [];
  server.use(http.post(`${method}save_delivery_draft`, save),
    http.post(`${method}delivery_status`, async ({ request }) => {
      reads.push(await request.json());
      return reply(review);
    }));
  const { unmount } = open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByText(/The result is unknown/);
  expect(screen.queryByRole("heading", { name: "Receipt PR-7" })).not.toBeInTheDocument();
  unmount();
  open();
  await header();
  expect(reads).toEqual([]);
  await user.click(screen.getByRole("button", { name: "Check delivery reference" }));
  await screen.findByRole("button", { name: "Review exact receipt PR-7" });
  expect(screen.queryByRole("heading", { name: "Receipt PR-7" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Review exact receipt PR-7" }));
  await screen.findByRole("heading", { name: "Receipt PR-7" });
  expect(reads).toEqual([key, { name: "PR-7" }]);
  expect(save).toHaveBeenCalledTimes(1);
});

it("does not send a draft when durable storage is unavailable", async () => {
  setOptions(true);
  const save = vi.fn(() => reply(review));
  server.use(http.post(`${method}save_delivery_draft`, save));
  open();
  const user = await mixed();
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new Error("storage"); });
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await waitFor(() => expect(screen.getByText(/Browser storage is unavailable/)).toBeVisible());
  expect(save).not.toHaveBeenCalled();
});

it("allows correction after definite validation rejection but never unlocks an uncertain missing attempt", async () => {
  setOptions(true);
  let code = 417;
  const attempts: string[] = [];
  const save = vi.fn(() => {
    const guard = Object.keys(localStorage).find((name) => name.startsWith("clinic.receipt.draft."));
    attempts.push(guard ? (localStorage.getItem(guard) ?? "") : "");
    return new HttpResponse(null, { status: code });
  });
  const status = vi.fn(() => reply(null));
  server.use(http.post(`${method}save_delivery_draft`, save), http.post(`${method}delivery_status`, status));
  const { unmount } = open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByText(/This draft was not accepted/);
  expect(screen.getByRole("button", { name: "Record delivery" })).toBeEnabled();
  code = 503;
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByText(/The result is unknown/);
  unmount();
  open();
  await mixed();
  await user.click(screen.getByRole("button", { name: "Check delivery reference" }));
  await screen.findByText(/No receipt was found/);
  expect(screen.getByRole("button", { name: "Record delivery" })).toBeDisabled();
  expect(save).toHaveBeenCalledTimes(2);
  expect(attempts[0]).not.toBe(attempts[1]);
  expect(status).toHaveBeenCalledTimes(1);
});

it("freezes uncertain rows and business reference, including equivalent Unicode, until an explicit blank reset", async () => {
  setOptions(true);
  const save = vi.fn(() => new HttpResponse(null, { status: 503 }));
  server.use(http.post(`${method}save_delivery_draft`, save));
  open();
  const user = await mixed();
  const reference = screen.getByLabelText("Supplier’s delivery reference");
  fireEvent.change(reference, { target: { value: "DN-é" } });
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByText(/The result is unknown/);
  expect(reference).toBeDisabled();
  expect(screen.getAllByLabelText("Received quantity (Box)", { selector: "input" })[0]).toBeDisabled();
  expect(screen.getByRole("button", { name: "Check delivery reference" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "Record delivery" })).toBeDisabled();
  vi.spyOn(window, "confirm").mockReturnValue(true);
  await user.click(screen.getByRole("button", { name: "Start a fresh draft" }));
  expect(reference).toHaveValue("");
  expect(screen.queryByRole("spinbutton", { name: "Received quantity (Box)" })).not.toBeInTheDocument();
  await header();
  fireEvent.change(reference, { target: { value: "DN-e\u0301" } });
  await screen.findByText(/The result is unknown/);
  expect(screen.getByRole("button", { name: "Record delivery" })).toBeDisabled();
  expect(save).toHaveBeenCalledTimes(1);
});

it("holds a cross-tab lock through dispatch and does not clear a replaced marker after rejection", async () => {
  setOptions(true);
  let release = () => {};
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const save = vi.fn(async () => {
    await pending;
    return new HttpResponse(null, { status: 417 });
  });
  server.use(http.post(`${method}save_delivery_draft`, save));
  open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  const [name] = locks.request.mock.calls[0] ?? [];
  expect(name).toBeTruthy();
  await locks.request(name!, { ifAvailable: true }, async (lock) => expect(lock).toBeNull());
  const guard = Object.keys(localStorage).find((name) => name.startsWith("clinic.receipt.draft."));
  expect(guard).toBeTruthy();
  localStorage.setItem(guard!, "other-owned-marker");
  await act(async () => { release(); await pending; });
  await screen.findByText(/The result is unknown/);
  expect(localStorage.getItem(guard!)).toBe("other-owned-marker");
  expect(save).toHaveBeenCalledTimes(1);
});

it("fails closed when cross-tab locks are unavailable", async () => {
  setOptions(true);
  locksAvailable = false;
  const save = vi.fn(() => reply(review));
  server.use(http.post(`${method}save_delivery_draft`, save));
  open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByText(/Cross-tab protection is unavailable/);
  expect(save).not.toHaveBeenCalled();
});

it("cannot dispatch when another tab holds a canonical lock before its marker is stored", async () => {
  setOptions(true);
  const save = vi.fn(() => reply(review));
  server.use(http.post(`${method}save_delivery_draft`, save));
  open();
  const user = await mixed();
  const [canonical] = receiptDraftGuardKeys(key);
  held.add(canonical);
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByText(/The result is unknown/);
  expect(localStorage.getItem(canonical)).toBeNull();
  expect(save).not.toHaveBeenCalled();
});

it("revalidates request context after asynchronous lock acquisition", async () => {
  setOptions(true);
  let release = () => {};
  const awaited = new Promise<void>((resolve) => { release = resolve; });
  locks.request.mockImplementationOnce(async (name, _, callback) => {
    await awaited;
    return callback({ name, mode: "exclusive" });
  });
  const save = vi.fn(() => reply(review));
  server.use(http.post(`${method}save_delivery_draft`, save));
  open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await waitFor(() => expect(locks.request).toHaveBeenCalledTimes(1));
  await act(async () => {
    setClinicRequestContext({ workspace: "PHA", sessionEpoch: "stale-before-lock" });
    release();
    await awaited;
  });
  expect(localStorage.getItem(receiptDraftGuardKeys(key)[0])).toBeNull();
  expect(save).not.toHaveBeenCalled();
});

it("blocks a deployed decomposed alias without rewriting or removing its value", async () => {
  setOptions(true);
  const save = vi.fn(() => reply(review));
  server.use(http.post(`${method}save_delivery_draft`, save),
    http.post(`${method}delivery_status`, () => reply(null)));
  const parts = [key.company, key.supplier, "DN-e\u0301"].map((part) => part.toUpperCase());
  let hash = 0xcbf29ce484222325n;
  for (const char of JSON.stringify(parts)) {
    hash = BigInt.asUintN(64, (hash ^ BigInt(char.codePointAt(0)!)) * 0x100000001b3n);
  }
  const legacyAlias = `clinic.receipt.draft.${hash.toString(16)}`;
  localStorage.setItem(legacyAlias, "lot-intent-v1:old");
  open();
  const user = await mixed();
  fireEvent.change(screen.getByLabelText("Supplier’s delivery reference"), { target: { value: "DN-é" } });
  expect(screen.getByRole("button", { name: "Record delivery" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Check delivery reference" }));
  await screen.findByText(/No receipt was found/);
  expect(localStorage.getItem(legacyAlias)).toBe("lot-intent-v1:old");
  expect(save).not.toHaveBeenCalled();
});

it("blocks mixed historical aliases when only the reference is retyped in another Unicode form", async () => {
  const company = "Cli\u0301nic Co";
  server.use(http.post(`${method}options`, () => reply({
    ...options, can_record_delivery: true,
    companies: [...options.companies, { name: company, currency: "THB" }],
  })));
  let hash = 0xcbf29ce484222325n;
  for (const char of JSON.stringify([company, key.supplier, "DN-é"].map((part) => part.toUpperCase()))) {
    hash = BigInt.asUintN(64, (hash ^ BigInt(char.codePointAt(0)!)) * 0x100000001b3n);
  }
  const alias = `clinic.receipt.draft.${hash.toString(16)}`;
  localStorage.setItem(alias, "lot-intent-v1:mixed");
  open();
  await header();
  fireEvent.change(screen.getByLabelText("Company", { exact: true }), { target: { value: company } });
  fireEvent.change(screen.getByLabelText("Supplier’s delivery reference"), { target: { value: "DN-e\u0301" } });
  await screen.findByText(/The result is unknown/);
  expect(localStorage.getItem(alias)).toBe("lot-intent-v1:mixed");
});

it("warns before dirty Back or browser unload and restores list focus after deliberate discard", async () => {
  setOptions(true);
  server.use(http.post(`${method}list_receipts`, () => reply({ rows: [], next_offset: null })));
  renderWithDataRouter([{ path, element: <PharmacyReceivePage /> }],
    { initialEntries: [path], role: "PHA", sessionMode: "live" });
  const user = userEvent.setup();
  await user.click(await screen.findByRole("link", { name: "New receipt" }));
  await mixed();
  const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  const unload = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(unload);
  expect(unload.defaultPrevented).toBe(true);
  await user.click(screen.getByRole("link", { name: "Back to receipts" }));
  expect(screen.getAllByRole("spinbutton", { name: "Received quantity (Box)" })[0]).toHaveValue(5);
  await user.click(screen.getByRole("link", { name: "Back to receipts" }));
  expect(await screen.findByRole("link", { name: "New receipt" })).toHaveFocus();
  expect(confirm).toHaveBeenCalledTimes(2);
});

it("preserves the durable guard and never accepts a response after the request epoch changes", async () => {
  setOptions(true);
  let release = () => {};
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const save = vi.fn(async () => {
    await pending;
    return reply(review);
  });
  server.use(http.post(`${method}save_delivery_draft`, save));
  open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  await act(async () => {
    setClinicRequestContext({ workspace: "PHA", sessionEpoch: "replacement-epoch" });
    release();
    await pending;
  });
  expect(screen.queryByRole("heading", { name: "Receipt PR-7" })).not.toBeInTheDocument();
  expect(Object.keys(localStorage).some((name) => name.startsWith("clinic.receipt.draft."))).toBe(true);
});

it("retains a long-tail supplier for recovery after later searches, with exact-only wildcard handling", async () => {
  const searches: unknown[] = [];
  const recovery: unknown[] = [];
  server.use(
    http.post(`${method}options`, () => reply({ ...options, can_record_delivery: true, suppliers_has_more: true })),
    http.post(`${method}search_suppliers`, async ({ request }) => {
      const body = await request.json();
      searches.push(body);
      if (searches.length === 1) return reply({ suppliers: [{ name: "Long-tail Supply" }], has_more: true });
      return reply({ suppliers: [{ name: "Similar Supplier" }], has_more: false });
    }),
    http.post(`${method}delivery_status`, async ({ request }) => {
      recovery.push(await request.json());
      return reply(null);
    }),
  );
  open();
  await header();
  const user = userEvent.setup();
  const search = screen.getByRole("searchbox", { name: "Supplier ID" });
  fireEvent.change(search, { target: { value: "Long-tail" } });
  await user.click(screen.getByRole("button", { name: "Search suppliers" }));
  await screen.findByText(/More suppliers match/);
  expect(screen.getByRole("combobox", { name: "Supplier" })).toHaveValue("Supply Co");
  await user.click(await screen.findByRole("button", { name: "Long-tail Supply" }));
  expect(screen.getByRole("combobox", { name: "Supplier" })).toHaveValue("Long-tail Supply");
  fireEvent.change(search, { target: { value: "Native_%\\Supply" } });
  await user.click(screen.getByRole("button", { name: "Search suppliers" }));
  await screen.findByText(/No available suppliers match/);
  expect(screen.queryByRole("button", { name: "Similar Supplier" })).not.toBeInTheDocument();
  expect(screen.getByLabelText("Supplier’s delivery reference")).toHaveValue("DN-7");
  expect(screen.getByRole("combobox", { name: "Supplier" })).toHaveValue("Long-tail Supply");
  await user.click(screen.getByRole("button", { name: "Check delivery reference" }));
  await screen.findByText(/No receipt was found/);
  expect(searches).toEqual([
    { query: "Long-tail", exact: false },
    { query: "Native_%\\Supply", exact: true },
  ]);
  expect(recovery).toEqual([{ ...key, supplier: "Long-tail Supply" }]);
});

it.each([undefined, false])("does not offer or call supplier lookup when has_more is %s", async (suppliers_has_more) => {
  const search = vi.fn();
  server.use(
    http.post(`${method}options`, () => reply({ ...options, can_record_delivery: true, suppliers_has_more })),
    http.post(`${method}search_suppliers`, search),
  );
  open();
  await header();
  expect(screen.queryByRole("button", { name: "Search suppliers" })).not.toBeInTheDocument();
  expect(search).not.toHaveBeenCalled();
});

it("ignores superseded supplier results without changing selected supplier", async () => {
  let release = () => {};
  const older = new Promise<void>((resolve) => { release = resolve; });
  const search = vi.fn(async ({ request }: { request: Request }) => {
    const body = await request.json() as { query: string };
    if (body.query === "Old") {
      await older;
      return reply({ suppliers: [{ name: "Old Supplier" }] });
    }
    return reply({ suppliers: [{ name: "New Supplier" }] });
  });
  server.use(
    http.post(`${method}options`, () => reply({ ...options, can_record_delivery: true, suppliers_has_more: true })),
    http.post(`${method}search_suppliers`, search),
  );
  open();
  await header();
  const user = userEvent.setup();
  const input = screen.getByRole("searchbox", { name: "Supplier ID" });
  fireEvent.change(input, { target: { value: "Old" } });
  await user.click(screen.getByRole("button", { name: "Search suppliers" }));
  await waitFor(() => expect(search).toHaveBeenCalledTimes(1));
  fireEvent.change(input, { target: { value: "New" } });
  await user.click(screen.getByRole("button", { name: "Search suppliers" }));
  await screen.findByRole("button", { name: "New Supplier" });
  await act(async () => { release(); await older; });
  expect(screen.queryByRole("button", { name: "Old Supplier" })).not.toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: "Supplier" })).toHaveValue("Supply Co");
});

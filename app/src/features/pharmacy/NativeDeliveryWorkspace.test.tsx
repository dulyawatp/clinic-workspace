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
import * as stockSetup from "../../transport/native/stock-item-setup";
import { NativeDeliveryWorkspace } from "./NativeDeliveryWorkspace";
import { PharmacyReceivePage } from "./PharmacyReceivePage";
import { receiptDraftGuardKeys, receiptPostGuardKey } from "./receipt-write-intent";

const method = "/api/method/clinic_ui.api.purchase_receipts.";
const inventoryMethod = "/api/method/clinic_ui.api.inventory.";
const batchMethod = "/api/method/clinic_ui.api.receipt_batch_master.";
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
const postingUnavailable = "Posting isn’t available for this draft.";

let realLotEditor = false;
vi.mock("./NativeDeliveryLotEditor", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./NativeDeliveryLotEditor")>();
  return { NativeDeliveryLotEditor: (props: import("./NativeDeliveryLotEditor").NativeDeliveryLotEditorProps) => {
    if (realLotEditor) return <actual.NativeDeliveryLotEditor {...props} />;
    const { snapshot, busy, onSave } = props;
    return <button disabled={busy} onClick={() => onSave({ items: snapshot.items.map((row) => ({
    line_id: row.line_id, item_code: row.item_code, qty: row.qty, rate: row.rate,
    lots: row.line_id === "ROW-B" ? [{ batch_no: "LOT-X", qty: 10 }] : [],
    })) })}>Save test lot assignments</button>;
  } };
});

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
  realLotEditor = false;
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
    http.post(`${inventoryMethod}stock_item_setup_options`, () => reply({ item_groups: [], uoms: [], can_create: false,
      item_defaults: null, batch_tracking_available: false })),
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

it.each([false, true])("keeps receipt fields and exact handoff after an unconfirmed optional price (transport throws: %s)", async (throws) => {
  const restore = installDialogMethods();
  try {
    setOptions(true);
    const item_defaults = { is_stock_item: true, is_purchase_item: true, is_sales_item: true, has_batch_no: false,
      has_expiry_date: false, shelf_life_in_days: 0 };
    const item = { code: "NEW", name: "New supply", group: "Supplies", uom: "Box", ...item_defaults };
    const create = vi.fn();
    const price = vi.fn();
    const check = vi.fn();
    const receiptWrite = vi.fn();
    if (throws) {
      const createPrice = stockSetup.createStockItemPrice;
      vi.spyOn(stockSetup, "createStockItemPrice").mockImplementation(async (input) => {
        await createPrice(input);
        throw new Error("Response processing failed after dispatch");
      });
    }
    server.use(
      http.post(`${method}save_delivery_draft`, () => { receiptWrite(); return new HttpResponse(null, { status: 500 }); }),
      http.post(`${method}submit_delivery_draft`, () => { receiptWrite(); return new HttpResponse(null, { status: 500 }); }),
      http.post(`${inventoryMethod}stock_item_setup_options`, () => reply({ item_groups: ["Supplies"], uoms: ["Box"], can_create: true,
        item_defaults, batch_tracking_available: true })),
      http.post(`${inventoryMethod}create_stock_item`, async ({ request }) => {
        create(await request.json());
        return reply(item);
      }),
      http.post(`${inventoryMethod}stock_item_price_options`, () => reply({
        price_lists: [{ name: "Clinic Selling", currency: "THB" }, { name: "Other Selling", currency: "THB" }],
        default_price_list: "Clinic Selling",
      })),
      http.post(`${inventoryMethod}create_stock_item_price`, async ({ request }) => {
        price(await request.json());
        return HttpResponse.error();
      }),
      http.post(`${inventoryMethod}stock_item_price_status`, async ({ request }) => {
        check(await request.json());
        return reply(null);
      }),
    );
    open();
    const user = await mixed();
    const trigger = await screen.findByRole("button", { name: "Set up product" });
    expect(screen.getAllByRole("button", { name: "Set up product" })).toHaveLength(1);
    await user.click(trigger);
    const dialog = within(screen.getByRole("dialog", { name: "Set up product" }));
    await user.type(dialog.getByLabelText("Item code"), item.code);
    await user.type(dialog.getByLabelText("Item name"), item.name);
    await user.selectOptions(dialog.getByLabelText("Item group"), item.group);
    await user.selectOptions(dialog.getByLabelText("Stock unit"), item.uom);
    await user.click(dialog.getByRole("button", { name: "Save Item" }));
    expect(await dialog.findByText("Stock item NEW verified.")).toBeVisible();
    expect(dialog.queryByRole("button", { name: "Add batch" })).not.toBeInTheDocument();
    expect(price).not.toHaveBeenCalled();
    await user.click(await dialog.findByRole("button", { name: "Add selling price" }));
    expect(dialog.getByLabelText("Price List")).toHaveValue("Clinic Selling");
    await user.selectOptions(dialog.getByLabelText("Price List"), "Other Selling");
    await user.type(dialog.getByLabelText("Rate"), "0");
    await user.click(dialog.getByRole("button", { name: "Save selling price" }));
    await user.click(await dialog.findByRole("button", { name: "Check exact selling price" }));
    expect(await dialog.findByText(/Couldn’t verify the selling price/)).toBeVisible();
    expect(dialog.queryByRole("button", { name: "Save selling price" })).not.toBeInTheDocument();
    const priceInput = { item_code: "NEW", price_list: "Other Selling", price_list_rate: 0 };
    expect(price).toHaveBeenCalledExactlyOnceWith(priceInput);
    expect(check).toHaveBeenCalledExactlyOnceWith(priceInput);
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

it.each(["is_stock_item", "is_purchase_item"] as const)("does not offer receipt handoff without %s", async (field) => {
  const restore = installDialogMethods();
  try {
    setOptions(true);
    const item_defaults = { is_stock_item: true, is_purchase_item: true, is_sales_item: true,
      has_batch_no: false, has_expiry_date: false, shelf_life_in_days: 0, [field]: false };
    const item = { code: "UNRECEIVABLE", name: "Unavailable to receive", group: "Supplies", uom: "Box", ...item_defaults };
    server.use(
      http.post(`${inventoryMethod}stock_item_setup_options`, () => reply({
        item_groups: ["Supplies"], uoms: ["Box"], can_create: true, item_defaults, batch_tracking_available: true,
      })),
      http.post(`${inventoryMethod}create_stock_item`, () => reply(item)),
      http.post(`${inventoryMethod}stock_item_price_options`, () => reply({ price_lists: [], default_price_list: null })),
    );
    open();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Set up product" }));
    const dialog = within(screen.getByRole("dialog", { name: "Set up product" }));
    await user.type(dialog.getByLabelText("Item code"), item.code);
    await user.type(dialog.getByLabelText("Item name"), item.name);
    await user.selectOptions(dialog.getByLabelText("Item group"), item.group);
    await user.selectOptions(dialog.getByLabelText("Stock unit"), item.uom);
    await user.click(dialog.getByRole("button", { name: "Save Item" }));
    expect(await dialog.findByText("Stock item UNRECEIVABLE verified.")).toBeVisible();
    expect(dialog.queryByRole("button", { name: "Find item in receipt" })).not.toBeInTheDocument();
  } finally { restore(); }
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

const exactLot = { item_code: "TRACKED", query: "LOT-X", exact: true };
const version = "e".repeat(64);
const batchInput = { item: "TRACKED", batch_id: "LOT-X", expiry_date: "2027-01-03" };
const batchReply = { batch: { ...batchInput, name: "LOT-X", version, disabled: 0 }, version, can_delete: false };
const lotPage = (found = false) => ({ item_code: "TRACKED", stock_uom: "Box", has_more: false,
  lots: found ? [{ name: "LOT-X", expiry_date: "2027-01-03" }] : [] });

function lotPolicy(canCreate = true) {
  server.use(http.post(`${batchMethod}lots`, () => reply({
    item: { name: "TRACKED", has_batch_no: true, has_expiry_date: true, shelf_life_in_days: 0,
      naming: "manual", can_create: canCreate }, rows: [], next_offset: null,
  })));
}

async function openLot(reopen = false) {
  setOptions(true);
  if (reopen) {
    realLotEditor = true;
    server.use(http.post(`${method}delivery_status`, () => reply(editReview)));
    openExact();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Edit draft lots" }));
    await user.click(screen.getByText("Assign lots"));
    await user.click(screen.getByRole("button", { name: "Add lot" }));
    return user;
  }
  open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Assign lots" }));
  await user.click(screen.getByRole("button", { name: "Add lot" }));
  return user;
}

async function searchPrintedLot(user: Awaited<ReturnType<typeof openLot>>, id = "LOT-X") {
  const field = screen.getByRole("searchbox", { name: "Printed lot ID" });
  expect(field).toHaveFocus();
  await user.type(field, `${id}{Enter}`);
}

it("reuses an exact selectable lot without Batch-create permission and keeps incomplete assignments in the editor", async () => {
  lotPolicy(false);
  const lookup = vi.fn();
  const saves = vi.fn();
  server.use(http.post(`${method}lot_options`, async ({ request }) => {
    const body = await request.json() as { query: string };
    lookup(body);
    return reply({ ...lotPage(true), lots: [{ name: body.query, expiry_date: "2027-01-03" }] });
  }), http.post(`${method}save_delivery_draft`, () => { saves(); return HttpResponse.error(); }));
  const user = await openLot();
  await searchPrintedLot(user);
  await user.click(await screen.findByRole("button", { name: /LOT-X · Expiry/ }));
  expect(lookup).toHaveBeenCalledExactlyOnceWith(exactLot);
  const quantity = screen.getByRole("spinbutton", { name: "Assigned quantity (Box)" });
  expect(quantity).toHaveFocus();
  fireEvent.change(quantity, { target: { value: "6" } });
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  expect(screen.getByText("4 Box still to assign")).toBeVisible();
  expect(screen.getByText("Lot assignments not saved.")).toBeVisible();
  const blocker = screen.getByRole("link", { name: /Tracked gauze.*4 remaining/i });
  await user.click(blocker);
  const tracked = screen.getByRole("group", { name: /Tracked gauze/ });
  expect(tracked).toHaveFocus();
  const addAnother = within(tracked).getByRole("button", { name: "Add another lot" });
  expect(addAnother.parentElement?.parentElement).toHaveTextContent("4 Box still to assign");
  expect(quantity).toHaveValue(6);
  expect(screen.getAllByRole("spinbutton", { name: "Received quantity (Box)" })[0]).toHaveValue(5);
  expect(saves).not.toHaveBeenCalled();
  const received = within(tracked).getByRole("spinbutton", { name: "Received quantity (Box)" });
  await user.click(addAnother);
  expect(received).toHaveValue(10);
  await searchPrintedLot(user, "LOT-Y");
  await user.click(await screen.findByRole("button", { name: /LOT-Y · Expiry/ }));
  expect(received).toHaveValue(10);
  expect(within(tracked).getAllByRole("spinbutton", { name: "Assigned quantity (Box)" })[1]).toHaveValue(4);
  expect(within(tracked).getByText("Lot assignments not saved.")).toBeVisible();
  expect(screen.queryByRole("link", { name: /Tracked gauze.*4 remaining/i })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Record delivery" })).toBeEnabled();
  expect(saves).not.toHaveBeenCalled();
});

it.each([false, true])("leaves the save result unknown after losing a balanced split response (expanded: %s)", async (expanded) => {
  lotPolicy(false);
  let dropResponse = () => {};
  const response = new Promise<void>((resolve) => { dropResponse = resolve; });
  let committed = false;
  const save = vi.fn(async () => {
    committed = true;
    await response;
    return HttpResponse.error();
  });
  const recover = vi.fn(() => reply(committed ? { ...review, items: allocated } : null));
  server.use(
    http.post(`${method}lot_options`, () => reply(lotPage(true))),
    http.post(`${method}save_delivery_draft`, save),
    http.post(`${method}delivery_status`, recover),
  );
  const user = await openLot();
  await searchPrintedLot(user);
  await user.click(await screen.findByRole("button", { name: /LOT-X · Expiry/ }));
  const tracked = within(screen.getByRole("group", { name: /Tracked gauze/ }));
  if (!expanded) await user.click(tracked.getByRole("button", { name: "Hide lots" }));
  expect(tracked.getByText("10 of 10 Box assigned")).toBeVisible();
  expect(tracked.getByText("Lot assignments not saved.")).toBeVisible();
  const record = screen.getByRole("button", { name: "Record delivery" });
  await user.click(record);
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  const inFlightWording = tracked.queryByText("Lot assignments not saved.");
  dropResponse();
  await screen.findByText(/The result is unknown/);
  expect(tracked.getByText("10 of 10 Box assigned")).toBeVisible();
  expect(tracked.queryByText("Lot assignments not saved.")).not.toBeInTheDocument();
  expect(inFlightWording).toBeNull();
  expect(record).toBeDisabled();
  expect(recover).not.toHaveBeenCalled();
  const check = screen.getByRole("button", { name: "Check delivery reference" });
  expect(check).toBeEnabled();
  await user.click(check);
  await screen.findByRole("button", { name: "Review exact receipt PR-7" });
  expect(recover).toHaveBeenCalledTimes(1);
  expect(save).toHaveBeenCalledTimes(1);
});

it.each([false, true])("explicitly creates a prefilled exact lot and verifies it before use (reopened: %s)", async (reopen) => {
  lotPolicy();
  const creates = vi.fn();
  const lookup = vi.fn();
  let created = false;
  server.use(http.post(`${method}lot_options`, async ({ request }) => {
    lookup(await request.json());
    return reply(lotPage(created));
  }), http.post(`${batchMethod}create_lot`, async ({ request }) => {
    creates(await request.json());
    created = true;
    return reply(batchReply);
  }));
  const user = await openLot(reopen);
  expect(screen.queryByRole("button", { name: "Create lot" })).not.toBeInTheDocument();
  await searchPrintedLot(user);
  await user.click(await screen.findByRole("button", { name: "Create lot" }));
  expect(screen.getByLabelText("Lot ID")).toHaveValue("LOT-X");
  expect(screen.getByLabelText("Expiry date")).toBeRequired();
  expect(creates).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Back to lot search" }));
  expect(screen.getByRole("searchbox", { name: "Printed lot ID" })).toHaveFocus();
  expect(screen.getByRole("searchbox", { name: "Printed lot ID" })).toHaveValue("LOT-X");
  await user.keyboard("{Enter}");
  await user.click(await screen.findByRole("button", { name: "Create lot" }));
  await user.type(screen.getByLabelText("Expiry date"), "2027-01-03");
  await user.click(screen.getByRole("button", { name: "Create and use lot" }));
  expect(await screen.findByRole("spinbutton", { name: "Assigned quantity (Box)" })).toHaveFocus();
  expect(creates).toHaveBeenCalledExactlyOnceWith(batchInput);
  expect(lookup.mock.calls).toEqual([[exactLot], [exactLot], [exactLot], [exactLot]]);
});

it.each(["failed", "partial"] as const)("does not offer creation from a %s exact lookup", async (outcome) => {
  lotPolicy();
  server.use(http.post(`${method}lot_options`, () => outcome === "failed"
    ? HttpResponse.error() : reply({ ...lotPage(), may_have_more: true })));
  const user = await openLot();
  await searchPrintedLot(user);
  if (outcome === "failed") expect(await screen.findByRole("alert")).toHaveTextContent(/couldn’t search/i);
  else expect(await screen.findByText(/may not show every match/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Create lot" })).not.toBeInTheDocument();
});

it.each(["collision", "lost"] as const)("checks the same lot without replay after a native %s", async (outcome) => {
  lotPolicy();
  const creates = vi.fn();
  const checks = vi.fn();
  let found = false;
  server.use(http.post(`${method}lot_options`, () => reply(lotPage(found))),
    http.post(`${batchMethod}create_lot`, async ({ request }) => {
      creates(await request.json());
      return outcome === "collision" ? new HttpResponse(null, { status: 409 }) : HttpResponse.error();
    }),
    http.post(`${batchMethod}lot_detail`, async ({ request }) => {
      checks(await request.json());
      if (outcome === "collision") return new HttpResponse(null, { status: 404 });
      found = true;
      return reply(batchReply);
    }));
  const user = await openLot();
  await searchPrintedLot(user);
  await user.click(await screen.findByRole("button", { name: "Create lot" }));
  await user.type(screen.getByLabelText("Expiry date"), "2027-01-03");
  await user.click(screen.getByRole("button", { name: "Create and use lot" }));
  if (outcome === "lost") {
    await screen.findByRole("button", { name: "Check lot record" });
    await user.click(screen.getByRole("button", { name: "Back to lot search" }));
    await user.keyboard("{Enter}");
    await user.click(await screen.findByRole("button", { name: "Create lot" }));
  }
  await user.click(await screen.findByRole("button", { name: "Check lot record" }));
  if (outcome === "lost") {
    await user.click(await screen.findByRole("button", { name: "Use existing lot" }));
    expect(screen.getByRole("spinbutton", { name: "Assigned quantity (Box)" })).toHaveFocus();
  } else {
    expect(await screen.findByText(/couldn’t confirm a matching lot/i)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Create and use lot" })).not.toBeInTheDocument();
    expect(screen.queryByRole("spinbutton", { name: "Assigned quantity (Box)" })).not.toBeInTheDocument();
  }
  expect(creates).toHaveBeenCalledExactlyOnceWith(batchInput);
  expect(checks).toHaveBeenCalledExactlyOnceWith({ name: "LOT-X" });
});

it("automatically checks the exact receipt after create and lot edit guards are released", async () => {
  setOptions(true);
  const traffic: unknown[] = [];
  const saves: unknown[] = [];
  const canonical = receiptDraftGuardKeys(key)[0];
  const savedEdit = { ...postReview, version: "d".repeat(64) };
  server.use(http.post(`${method}delivery_status`, async ({ request }) => {
    traffic.push(["read", await request.json(), held.size, localStorage.getItem(canonical)]);
    return reply(saves.length === 1 ? editReview : savedEdit);
  }), http.post(`${method}save_delivery_draft`, async ({ request }) => {
    saves.push(await request.json());
    traffic.push("save");
    return reply(saves.length === 1 ? review : { ...review, items: allocated, version: savedEdit.version });
  }));
  open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByRole("heading", { name: "Receipt PR-7" });
  const exact = ["read", { name: "PR-7" }, 0, null];
  await waitFor(() => expect(traffic).toEqual(["save", exact]));
  await user.click(await screen.findByRole("button", { name: "Edit draft lots" }));
  await user.click(screen.getByRole("button", { name: "Save test lot assignments" }));
  await waitFor(() => expect(traffic).toEqual(["save", exact, "save", exact]));
  await screen.findByRole("button", { name: "Review for posting" });
  expect(saves[1]).toEqual({ ...key, warehouse: "Main stores", name: "PR-7", version: review.version,
    items: [
      { line_id: "ROW-A", item_code: "PLAIN", qty: 5, rate: 2, lots: [] },
      { line_id: "ROW-B", item_code: "TRACKED", qty: 10, rate: 3, lots: [{ batch_no: "LOT-X", qty: 10 }] },
    ] });
});

it.each(["failed", "missing", "mismatched", "mismatched posted"] as const)("keeps the confirmed draft saved after a %s exact read and retries only the read", async (outcome) => {
  setOptions(true);
  let completeRead!: (response: Response) => void;
  const firstRead = new Promise<Response>((resolve) => { completeRead = resolve; });
  const save = vi.fn(() => reply(review));
  const read = vi.fn(async ({ request }: { request: Request }) => {
    expect(await request.json()).toEqual({ name: "PR-7" });
    return read.mock.calls.length === 1 ? firstRead : reply(editReview);
  });
  server.use(http.post(`${method}save_delivery_draft`, save), http.post(`${method}delivery_status`, read));
  open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  expect(await screen.findByText("Draft saved · Checking receipt…")).toBeVisible();
  expect(screen.getByRole("heading", { name: "Receipt PR-7" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Edit draft lots" })).not.toBeInTheDocument();
  expect(screen.queryByText(postingUnavailable)).not.toBeInTheDocument();
  completeRead(outcome === "failed" ? new HttpResponse(null, { status: 503 }) :
    reply(outcome === "missing" ? null : {
      ...(outcome === "mismatched posted" ? posted : editReview), supplier_delivery_note: "OTHER",
    }));
  const retry = await screen.findByRole("button", { name: /Retry checking receipt/ });
  expect(screen.getByText(/Draft saved/)).toBeVisible();
  expect(screen.getByRole("heading", { name: "Receipt PR-7" })).toBeVisible();
  expect(screen.getByText("DN-7")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Edit draft lots" })).not.toBeInTheDocument();
  expect(screen.queryByText(postingUnavailable)).not.toBeInTheDocument();
  expect(read).toHaveBeenCalledTimes(1);
  await user.click(retry);
  await screen.findByRole("button", { name: "Edit draft lots" });
  expect(read).toHaveBeenCalledTimes(2);
  expect(save).toHaveBeenCalledTimes(1);
});

it("shows exact posted status read-only after confirmed save without touching a foreign marker", async () => {
  setOptions(true);
  const save = vi.fn(() => reply(review));
  const submit = vi.fn(() => reply(posted));
  const postKey = receiptPostGuardKey(review.name);
  const read = vi.fn(async ({ request }: { request: Request }) => {
    expect(await request.json()).toEqual({ name: review.name });
    localStorage.setItem(postKey, "foreign marker");
    return reply(posted);
  });
  server.use(http.post(`${method}save_delivery_draft`, save), http.post(`${method}delivery_status`, read),
    http.post(`${method}submit_delivery_draft`, submit));
  open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  expect(await screen.findByText("Posted · Read-only")).toBeVisible();
  expect(read).toHaveBeenCalledTimes(1);
  expect(screen.queryByText(/Draft saved|No stock was added/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /edit draft lots|review for posting|post receipt|retry checking receipt/i }))
    .not.toBeInTheDocument();
  expect(save).toHaveBeenCalledTimes(1);
  expect(submit).not.toHaveBeenCalled();
  expect(localStorage.getItem(postKey)).toBe("foreign marker");
});

it.each(["failed", "draft", "posted after moving focus"] as const)(
  "preserves keyboard focus through a delayed receipt retry: %s",
  async (outcome) => {
    setOptions(true);
    let completeRetry!: (response: Response) => void;
    const delayedRetry = new Promise<Response>((resolve) => { completeRetry = resolve; });
    const save = vi.fn(() => reply(review));
    const read = vi.fn(async ({ request }: { request: Request }) => {
      expect(await request.json()).toEqual({ name: "PR-7" });
      return read.mock.calls.length === 1 ? new HttpResponse(null, { status: 503 }) : delayedRetry;
    });
    server.use(http.post(`${method}save_delivery_draft`, save), http.post(`${method}delivery_status`, read));
    open();
    const user = await mixed();
    await user.click(screen.getByRole("button", { name: "Record delivery" }));
    const retry = await screen.findByRole("button", { name: "Retry checking receipt" });
    const heading = screen.getByRole("heading", { name: "Receipt PR-7" });
    await user.tab();
    expect(retry).toHaveFocus();
    await user.keyboard("{Enter}");
    await screen.findByText("Draft saved · Checking receipt…");
    expect(screen.queryByText(postingUnavailable)).not.toBeInTheDocument();
    await waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    expect(document.body).not.toHaveFocus();
    expect(retry).toHaveAttribute("aria-disabled", "true");
    await user.keyboard("{Enter}");

    const back = screen.getByRole("link", { name: "Back to receipts" });
    if (outcome === "posted after moving focus") {
      await user.tab({ shift: true });
      expect(back).toHaveFocus();
    }
    completeRetry(outcome === "failed" ? new HttpResponse(null, { status: 503 }) :
      reply(outcome === "draft" ? editReview : posted));
    if (outcome === "failed") {
      const availableRetry = await screen.findByRole("button", { name: "Retry checking receipt" });
      await waitFor(() => expect(availableRetry).toHaveAttribute("aria-disabled", "false"));
      expect(availableRetry).toHaveFocus();
    } else if (outcome === "draft") {
      await screen.findByRole("button", { name: "Edit draft lots" });
      expect(heading).toHaveFocus();
    } else {
      await screen.findByText("Posted · Read-only");
      expect(back).toHaveFocus();
    }
    expect(read).toHaveBeenCalledTimes(2);
    expect(save).toHaveBeenCalledTimes(1);
  },
);

it.each(["first inward", "synthetic eligible repeat"] as const)("shows stock first and posts once without a further read for %s", async (scenario) => {
  setOptions(true);
  const repeat = scenario === "synthetic eligible repeat";
  const facts = repeat ? { supplier_delivery_note: "DN-8", net_total: 55, grand_total: 55, items: [
    { ...allocated[0], rate: 5 }, { ...allocated[1], lots: [
      { batch_no: "LOT-X", qty: 4, expiry_date: "2027-01-01" },
      { batch_no: "LOT-Y", qty: 6, expiry_date: "2027-06-01" },
    ] },
  ] } : {};
  const read = vi.fn(() => reply({ ...postReview, ...facts }));
  const submit = vi.fn(() => reply({ ...posted, ...facts }));
  const save = vi.fn(() => new HttpResponse(null, { status: 503 }));
  const legacyPost = vi.fn(() => new HttpResponse(null, { status: 503 }));
  server.use(http.post(`${method}delivery_status`, read), http.post(`${method}submit_delivery_draft`, submit),
    http.post(`${method}save_delivery_draft`, save), http.post(`${method}submit`, legacyPost));
  openExact();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Review for posting" }));
  const post = await screen.findByRole("button", { name: "Post receipt" });
  expect(screen.getByText("LOT-X")).toBeVisible();
  const stockSection = screen.getByRole("region", { name: "Stock to receive" });
  const stock = within(stockSection);
  const details = screen.getByText("Receipt details and costs", { selector: "summary" }).closest("details")!;
  expect(stockSection.compareDocumentPosition(details) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(details).not.toHaveAttribute("open");
  expect(screen.getAllByRole("button", { name: "Post receipt" })).toHaveLength(1);
  expect(stock.getByText("Main stores")).toBeVisible();
  expect(stock.getByText("5 Box")).toBeVisible();
  expect(stock.getAllByText("10 Box")).toHaveLength(repeat ? 1 : 2);
  if (repeat) {
    expect(stock.getByText("4 Box")).toBeVisible();
    expect(stock.getByText("6 Box")).toBeVisible();
    expect(stock.getByText("LOT-Y")).toBeVisible();
  }
  expect(stock.getByText("LOT-X")).toBeVisible();
  expect(stock.getByText("2027-01-01")).toBeVisible();
  expect(screen.queryByRole("button", { name: "View lots" })).not.toBeInTheDocument();
  expect(submit).not.toHaveBeenCalled();
  expect(read).toHaveBeenCalledTimes(2);
  await user.click(post);
  await screen.findByText("Posted · Read-only", { exact: true });
  expect(submit).toHaveBeenCalledTimes(1);
  expect(read).toHaveBeenCalledTimes(2);
  expect(save).not.toHaveBeenCalled();
  expect(legacyPost).not.toHaveBeenCalled();
});

it.each([false, true])("explains unsupported posting even when editing is allowed: %s", async (editable) => {
  setOptions(true);
  server.use(http.post(`${method}delivery_status`, () => reply(editable ? editReview : review)));
  openExact();
  expect(await screen.findByText(postingUnavailable)).toBeVisible();
  expect(!!screen.queryByRole("button", { name: "Edit draft lots" })).toBe(editable);
  expect(screen.queryByRole("button", { name: "Review for posting" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
});

it("opens exact posted status without clearing an unowned marker or offering actions", async () => {
  setOptions(true);
  const postKey = receiptPostGuardKey(review.name);
  localStorage.setItem(postKey, "uncertain post");
  const read = vi.fn(() => reply(posted));
  const submit = vi.fn(() => new HttpResponse(null, { status: 503 }));
  server.use(http.post(`${method}delivery_status`, read), http.post(`${method}submit_delivery_draft`, submit));
  openExact();
  expect(await screen.findByText("Posted · Read-only")).toBeVisible();
  expect(screen.getByRole("heading", { name: "Receipt PR-7" })).toHaveFocus();
  expect(screen.queryByRole("button", { name: /edit draft lots|review for posting|post receipt|check receipt status/i }))
    .not.toBeInTheDocument();
  expect(localStorage.getItem(postKey)).toBe("uncertain post");
  expect(read).toHaveBeenCalledTimes(1);
  expect(submit).not.toHaveBeenCalled();
});

it.each([false, true])("posts a repeat once and preserves focus through mismatched then exact recovery (%s)", async (moveFocus) => {
  setOptions(true);
  const reads: unknown[] = [];
  const submits: unknown[] = [];
  const withSplit = (first: number, second: number) => [allocated[0], { ...allocated[1], lots: [
    { batch_no: "LOT-X", qty: first, expiry_date: "2027-01-01" },
    { batch_no: "LOT-Y", qty: second, expiry_date: "2027-06-01" },
  ] }];
  let status: unknown = { ...postReview, can_save: false, items: withSplit(4, 6) };
  let completeCheck!: (response: Response) => void;
  const verifiedRead = new Promise<Response>((resolve) => { completeCheck = resolve; });
  const postKey = receiptPostGuardKey(review.name);
  server.use(http.post(`${method}delivery_status`, async ({ request }) => {
    reads.push(await request.json());
    return reads.length === 4 ? verifiedRead : reply(status);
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
  expect(screen.queryByRole("button", { name: "Edit draft lots" })).not.toBeInTheDocument();
  await user.click(await screen.findByRole("button", { name: "Review for posting" }));
  const post = await screen.findByRole("button", { name: "Post receipt" });
  expect(reads).toEqual([{ name: "PR-7" }, { name: "PR-7" }]);
  expect(submits).toEqual([]);
  fireEvent.click(post);
  fireEvent.click(post);
  await screen.findByText(/Posting couldn’t be confirmed/);
  const check = screen.getByRole("button", { name: "Check receipt status" });
  const marker = localStorage.getItem(postKey);
  expect(marker).not.toBeNull();
  status = { ...posted, items: withSplit(6, 4) };
  check.focus();
  await user.keyboard("{Enter}");
  await waitFor(() => expect(reads).toHaveLength(3));
  await waitFor(() => expect(check).toHaveAttribute("aria-disabled", "false"));
  expect(check).toHaveFocus();
  expect(reads).toHaveLength(3);
  expect(screen.queryByText("Posted · Read-only")).not.toBeInTheDocument();
  expect(screen.getByText(/Posting couldn’t be confirmed/)).toBeVisible();
  expect(screen.queryByText(postingUnavailable)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Review for posting" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(localStorage.getItem(postKey)).toBe(marker);
  expect(submits).toHaveLength(1);
  await user.keyboard("{Enter}");
  await waitFor(() => expect(reads).toHaveLength(4));
  expect(check).toHaveFocus();
  await user.keyboard("{Enter}");
  const lots = screen.getByRole("button", { name: "View lots" });
  if (moveFocus) {
    await user.tab({ shift: true });
    expect(lots).toHaveFocus();
  }
  completeCheck(reply({ ...posted, items: withSplit(4, 6) }));
  await waitFor(() => expect(check).not.toBeInTheDocument());
  expect(moveFocus ? lots : screen.getByRole("heading", { name: "Receipt PR-7" })).toHaveFocus();
  expect(screen.getByText("Posted · Read-only")).toBeVisible();
  expect(submits).toEqual([{ name: "PR-7", version: postReview.submit_version }]);
  expect(reads).toEqual(Array.from({ length: 4 }, () => ({ name: "PR-7" })));
  expect(screen.queryByRole("button", { name: "Edit draft lots" })).not.toBeInTheDocument();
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
  const reviewButton = await screen.findByRole("button", { name: "Review for posting" });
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
  const reviewButton = await screen.findByRole("button", { name: "Review for posting" });
  status = null;
  await user.click(reviewButton);
  const check = await screen.findByRole("button", { name: "Review exact receipt PR-7" });
  status = { ...postReview, posting_date: "2026-12-02", submit_version: "e".repeat(64) };
  await user.click(check);
  const freshReview = await screen.findByRole("button", { name: "Review for posting" });
  expect(screen.getByText("2026-12-02")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(post).not.toHaveBeenCalled();
  await user.click(freshReview);
  await screen.findByRole("button", { name: "Post receipt" });
  expect(post).not.toHaveBeenCalled();
});

it.each([
   { action: "save_delivery_draft", opener: "Edit draft lots", final: "Save test lot assignments",
    code: "STALE_VERSION", markerKey: receiptDraftGuardKeys(key)[0] },
   { action: "submit_delivery_draft", opener: "Review for posting", final: "Post receipt",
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
  expect(screen.getByRole("button", { name: "Review for posting" })).toBeEnabled();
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
  await user.click(await screen.findByRole("button", { name: "Review for posting" }));
  await user.click(await screen.findByRole("button", { name: "Post receipt" }));
  const check = await screen.findByRole("button", { name: "Check receipt status" });
  const marker = localStorage.getItem(markerKey);
  expect(marker).not.toBeNull();
  status = { ...postReview, posting_date: "2026-12-02", submit_version: "e".repeat(64) };
  await user.click(check);
  await waitFor(() => expect(check).toHaveAttribute("aria-disabled", "false"));
  expect(localStorage.getItem(markerKey)).toBe(marker);
  expect(screen.queryByRole("button", { name: "Review for posting" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
  expect(post).toHaveBeenCalledTimes(1);
});

it.each([
   { opener: "Edit draft lots", final: "Save test lot assignments", markerKey: receiptDraftGuardKeys(key)[0] },
   { opener: "Review for posting", final: "Post receipt", markerKey: receiptPostGuardKey(review.name) },
])("keeps a mismatched $final success guarded at the workspace seam", async ({ opener, final, markerKey }) => {
  setOptions(true);
  const mismatchedPosted = deliveryTransport.deliveryReview.parse({ ...posted, posting_date: "2026-12-02" });
  if (mismatchedPosted.docstatus !== 1) throw new Error("Expected a posted fixture");
  // Bypass the transport's own success matching to exercise workspace's guard-clear boundary.
  const write = opener === "Edit draft lots"
    ? vi.spyOn(deliveryTransport, "saveDeliveryDraft").mockResolvedValueOnce(deliveryTransport.deliveryEditResponse.parse(editReview))
    : vi.spyOn(deliveryTransport, "submitDeliveryDraft").mockResolvedValueOnce(mismatchedPosted);
  server.use(http.post(`${method}delivery_status`, () => reply(opener === "Edit draft lots" ? editReview : postReview)));
  openExact();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: opener }));
  await user.click(await screen.findByRole("button", { name: final }));
  const check = await screen.findByRole("button", { name: "Check receipt status" });
  const marker = localStorage.getItem(markerKey);
  expect(marker).not.toBeNull();
  await user.click(check);
  await waitFor(() => expect(check).toHaveAttribute("aria-disabled", "false"));
  expect(localStorage.getItem(markerKey)).toBe(marker);
  expect(screen.queryByRole("button", { name: "Edit draft lots" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Review for posting" })).not.toBeInTheDocument();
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
  await user.click(await screen.findByRole("button", { name: "Edit draft lots" }));
  const saveButton = screen.getByRole("button", { name: "Save test lot assignments" });
  fireEvent.click(saveButton);
  fireEvent.click(saveButton);
  const check = await screen.findByRole("button", { name: "Check receipt status" });
  expect(reads).toEqual([{ name: "PR-7" }]);
  expect(screen.queryByText(/Draft saved/)).not.toBeInTheDocument();
  await user.click(check);
  await waitFor(() => expect(check).toHaveAttribute("aria-disabled", "false"));
  expect(localStorage.getItem(canonical)).not.toBeNull();
  expect(screen.queryByRole("button", { name: "Edit draft lots" })).not.toBeInTheDocument();
  status = { ...postReview, version: "d".repeat(64) };
  await user.click(check);
  await screen.findByRole("button", { name: "Review for posting" });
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
    expect(screen.queryByRole("button", { name: "Edit draft lots" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review for posting" })).not.toBeInTheDocument();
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
  }), http.post(`${method}delivery_status`, () => reply(review)));
  open();
  await mixed();
  fireEvent.change(screen.getByLabelText("Company", { exact: true }), { target: { value: "Other Co" } });
  expect(screen.getByLabelText("Company", { exact: true })).toHaveValue("Clinic Co");
  const record = screen.getByRole("button", { name: "Record delivery" });
  fireEvent.click(record);
  fireEvent.click(record);
  await screen.findByRole("heading", { name: "Receipt PR-7" });
  // The heading appears before the exact status read finishes.
  await waitFor(() => expect(screen.queryByText("Draft saved · Checking receipt…")).not.toBeInTheDocument());
  expect(screen.queryByRole("button", { name: "Retry checking receipt" })).not.toBeInTheDocument();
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
  expect(reads).toEqual([]);
  expect(screen.queryByText(/Draft saved/)).not.toBeInTheDocument();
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

it("does not settle an owned create marker from a posted receipt with mismatched quantities", async () => {
  setOptions(true);
  const save = vi.fn(() => new HttpResponse(null, { status: 503 }));
  const read = vi.fn(async ({ request }: { request: Request }) => {
    const target = await request.json();
    return reply("name" in target ? { ...posted, items: [{ ...lines[0], qty: 6 }], net_total: 12, grand_total: 12 }
      : { ...review, items: [lines[0]], net_total: 10, grand_total: 10 });
  });
  server.use(http.post(`${method}save_delivery_draft`, save), http.post(`${method}delivery_status`, read));
  open();
  const user = await mixed();
  const tracked = within(screen.getByRole("group", { name: /tracked gauze/i })).getByRole("button", { name: /remove/i });
  await user.click(tracked);
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByText(/The result is unknown/);
  const draftKey = receiptDraftGuardKeys(key)[0];
  const marker = localStorage.getItem(draftKey);
  expect(marker).toMatch(/^delivery-v2:/);
  await user.click(screen.getByRole("button", { name: "Check delivery reference" }));
  await user.click(await screen.findByRole("button", { name: "Review exact receipt PR-7" }));
  expect(await screen.findByText("Posted · Read-only")).toBeVisible();
  expect(localStorage.getItem(draftKey)).toBe(marker);
  expect(save).toHaveBeenCalledTimes(1);
  expect(read).toHaveBeenCalledTimes(2);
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
  expect(status).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Record delivery" })).toBeEnabled();
  code = 503;
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByText(/The result is unknown/);
  expect(status).not.toHaveBeenCalled();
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

it("pages supplier namesakes, sends literal terms, and uses the selected ID for recovery and writes", async () => {
  const searches: unknown[] = [];
  const recovery: unknown[] = [];
  const writes = vi.fn();
  server.use(
    http.post(`${method}options`, () => reply({ ...options, can_record_delivery: true, suppliers_has_more: true })),
    http.post(`${method}search_suppliers`, async ({ request }) => {
      const body = await request.json() as { query: string; offset?: number };
      searches.push(body);
      if (body.query !== "Long-tail") return reply({ suppliers: [], has_more: false });
      return body.offset === 25 ? reply({ suppliers: [
        { name: "SUP-025", supplier_name: "Long-tail Supply" },
        { name: "SUP-026", supplier_name: "Long-tail Supply" },
      ], has_more: false }) : reply({
        suppliers: [{ name: "SUP-001", supplier_name: "Long-tail Supply" }], has_more: true,
      });
    }),
    http.post(`${method}delivery_status`, async ({ request }) => {
      const body = await request.json() as { name?: string };
      recovery.push(body);
      return reply(body.name ? { ...review, supplier: "SUP-026" } : null);
    }),
    http.post(`${method}save_delivery_draft`, async ({ request }) => {
      writes(await request.json());
      return reply({ ...review, supplier: "SUP-026" });
    }),
  );
  open();
  const user = await mixed();
  await user.click(screen.getByRole("button", { name: "Done adding items" }));
  expect(screen.getByRole("button", { name: "Add item" })).toHaveFocus();
  expect(screen.queryByRole("searchbox", { name: "Item code or name" })).not.toBeInTheDocument();
  const details = screen.getByRole("group", { name: "Delivery details" });
  const supplier = within(details).getByRole("combobox", { name: "Supplier" });
  const lookup = within(details).getByRole("button", { name: "Find supplier" });
  expect(lookup.parentElement).toContainElement(supplier);
  expect(within(details).getByRole("button", { name: "Check delivery reference" }).parentElement)
    .toContainElement(within(details).getByLabelText("Supplier’s delivery reference"));
  await user.click(lookup);
  const search = within(details).getByRole("searchbox", { name: "Supplier name or ID" });
  expect(search).toHaveFocus();
  fireEvent.change(search, { target: { value: "Long-tail" } });
  await user.click(screen.getByRole("button", { name: "Search suppliers" }));
  await screen.findByRole("button", { name: "Long-tail Supply — SUP-001" });
  await user.click(screen.getByTestId("supplier-search-next"));
  await screen.findByRole("button", { name: "Long-tail Supply — SUP-025" });
  expect(search).toHaveValue("Long-tail");
  expect(supplier).toHaveValue("Supply Co");
  expect(writes).not.toHaveBeenCalled();
  await user.click(screen.getByTestId("supplier-search-prev"));
  await screen.findByRole("button", { name: "Long-tail Supply — SUP-001" });
  await user.click(screen.getByTestId("supplier-search-next"));
  await user.click(await screen.findByRole("button", { name: "Long-tail Supply — SUP-026" }));
  expect(supplier).toHaveValue("SUP-026");
  expect(supplier).toHaveFocus();
  expect(screen.queryByRole("searchbox", { name: "Supplier name or ID" })).not.toBeInTheDocument();
  expect(screen.getAllByRole("spinbutton", { name: "Received quantity (Box)" }).map((field) => (field as HTMLInputElement).value))
    .toEqual(["5", "10"]);
  expect(screen.getAllByRole("spinbutton", { name: /Unit purchase cost/ }).map((field) => (field as HTMLInputElement).value))
    .toEqual(["2", "3"]);
  await user.click(lookup);
  fireEvent.change(screen.getByRole("searchbox", { name: "Supplier name or ID" }), { target: { value: "Native_%\\Supply" } });
  await user.click(screen.getByRole("button", { name: "Search suppliers" }));
  await screen.findByText("No suppliers match that search.");
  expect(screen.getByLabelText("Supplier’s delivery reference")).toHaveValue("DN-7");
  expect(screen.getByRole("combobox", { name: "Supplier" })).toHaveValue("SUP-026");
  await user.click(screen.getByRole("button", { name: "Close supplier lookup" }));
  await user.click(screen.getByRole("button", { name: "Check delivery reference" }));
  await screen.findByText(/No receipt was found/);
  expect(searches).toEqual([
    { query: "Long-tail", exact: false, offset: 0 },
    { query: "Long-tail", exact: false, offset: 25 },
    { query: "Long-tail", exact: false, offset: 0 },
    { query: "Long-tail", exact: false, offset: 25 },
    { query: "Native_%\\Supply", exact: false, offset: 0 },
  ]);
  expect(recovery).toEqual([{ ...key, supplier: "SUP-026" }]);
  await user.click(screen.getByRole("button", { name: "Record delivery" }));
  await screen.findByRole("heading", { name: "Receipt PR-7" });
  expect(writes).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ ...key, supplier: "SUP-026" }));
});

it.each([undefined, false])("offers supplier lookup without calling it automatically when has_more is %s", async (suppliers_has_more) => {
  const search = vi.fn();
  server.use(
    http.post(`${method}options`, () => reply({ ...options, can_record_delivery: true, suppliers_has_more })),
    http.post(`${method}search_suppliers`, search),
  );
  open();
  await header();
  expect(screen.getByRole("button", { name: "Find supplier" })).toBeVisible();
  expect(search).not.toHaveBeenCalled();
});

it("ignores a superseded supplier page and resets the offset for a changed term", async () => {
  let release = () => {};
  const older = new Promise<void>((resolve) => { release = resolve; });
  const searches: unknown[] = [];
  const search = vi.fn(async ({ request }: { request: Request }) => {
    const body = await request.json() as { query: string; offset?: number };
    searches.push(body);
    if (body.query === "Old" && body.offset === 25) {
      await older;
      return reply({ suppliers: [{ name: "Old Supplier", supplier_name: "Older page" }] });
    }
    if (body.query === "Old") return reply({ suppliers: [{ name: "Old first page" }], has_more: true });
    return reply({ suppliers: [{ name: "New Supplier" }] });
  });
  server.use(
    http.post(`${method}options`, () => reply({ ...options, can_record_delivery: true, suppliers_has_more: true })),
    http.post(`${method}search_suppliers`, search),
  );
  open();
  await header();
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Find supplier" }));
  const input = screen.getByRole("searchbox", { name: "Supplier name or ID" });
  fireEvent.change(input, { target: { value: "Old" } });
  await user.click(screen.getByRole("button", { name: "Search suppliers" }));
  await screen.findByRole("button", { name: "Old first page" });
  await user.click(screen.getByTestId("supplier-search-next"));
  await waitFor(() => expect(search).toHaveBeenCalledTimes(2));
  fireEvent.change(input, { target: { value: "New" } });
  await user.click(screen.getByRole("button", { name: "Search suppliers" }));
  await screen.findByRole("button", { name: "New Supplier" });
  await act(async () => { release(); await older; });
  expect(searches).toEqual([
    { query: "Old", exact: false, offset: 0 },
    { query: "Old", exact: false, offset: 25 },
    { query: "New", exact: false, offset: 0 },
  ]);
  expect(screen.queryByRole("button", { name: "Older page — Old Supplier" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "New Supplier" })).toBeVisible();
  expect(screen.getByRole("combobox", { name: "Supplier" })).toHaveValue("Supply Co");
  await user.click(screen.getByRole("button", { name: "Close supplier lookup" }));
  expect(screen.getByRole("combobox", { name: "Supplier" })).toHaveFocus();
  expect(screen.queryByRole("button", { name: "New Supplier" })).not.toBeInTheDocument();
});

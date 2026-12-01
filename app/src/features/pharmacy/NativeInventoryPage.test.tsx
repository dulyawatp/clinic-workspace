import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { SURFACE_ROUTES } from "../../app/surface-routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { installDialogMethods } from "../../test/dialog";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";

const batchRecords = [
  { name: "PCM-P6L042", batch_id: "P6L042", item: "PARACETAMOL-500MG-TAB", expiry_date: "2027-02-28", disabled: 0 },
  { name: "AMX-A7P193", batch_id: "A7P193", item: "AMOXICILLIN-500MG-CAP", expiry_date: "2027-09-30", disabled: 1 },
  { name: "NS-S8H071", batch_id: "S8H071", item: "SODIUM-CHLORIDE-09-100ML", expiry_date: "2028-06-30", disabled: 0 },
];
const balance = { name: "BIN-88", item_code: "PARACETAMOL-500MG-TAB", warehouse: "Main Pharmacy - CL", stock_uom: "Tablet", actual_qty: 125.5 };
const movement = {
  name: "SLE-204", item_code: "PARACETAMOL-500MG-TAB", warehouse: "Main Pharmacy - CL",
  posting_date: "2026-11-20", posting_time: "09:42:11", actual_qty: -2.5,
  qty_after_transaction: 125.5, voucher_type: "Stock Entry", voucher_no: "MAT-STE-2026-00061", is_cancelled: 0,
};

function rows(doctype: string, data: unknown[]) {
  server.use(http.get(`/api/resource/${encodeURIComponent(doctype)}`, () => HttpResponse.json({ data })));
}

function open(path: string, withSessionChange = false) {
  const route = SURFACE_ROUTES.find((candidate) => candidate.path === path)!;
  return renderWithDataRouter([{
    path,
    element: <>{withSessionChange && <SessionChange />}{route.element}</>,
  }], { initialEntries: [path], role: "PHA" });
}

function SessionChange() {
  const { refresh } = useSession();
  return <button type="button" onClick={() => { void refresh(); }}>Change session</button>;
}

beforeEach(() => {
  localStorage.setItem(LOCALE_KEY, "en");
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("PHA")),
    http.post("/api/method/clinic_ui.api.inventory.stock_item_setup_options", () => HttpResponse.json({
      message: { item_groups: [], uoms: [], can_create: false },
    })));
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

it.each([
  [ROUTES.pharmacyItems, "Medicines, supplies & services"],
  [ROUTES.pharmacyBatches, "Positive physical stock batches"],
  [ROUTES.pharmacyBalances, "Item–location stock & thresholds"],
  [ROUTES.pharmacyMovements, "Immutable ledger"],
])("keeps fixture content and makes no native read at %s in fixture mode", async (path, caption) => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "0");
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  server.use(http.get("/api/resource/:doctype", () => HttpResponse.json({ data: [] })));
  open(path);
  expect(await screen.findByRole("table", { name: caption })).toBeVisible();
  expect(screen.getByText("Demo data", { exact: true })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Set up product" })).not.toBeInTheDocument();
  expect(fetchSpy.mock.calls.map(([url, options]) => [String(url), options?.method ?? "GET"]))
    .toEqual([["/api/session", "GET"]]);
});

const productAPI = "/api/method/clinic_ui.api.inventory.";
function enrolledPharmacy() {
  server.use(http.get(NATIVE_BOOTSTRAP, async () => {
    const { message } = await nativeSession("PHA").json();
    return HttpResponse.json({ message: { ...message, eligibleWorkspaces: ["PHA"] } });
  }));
}

it("opens stock setup only after authorized options and restores focus when closed", async () => {
  const restore = installDialogMethods();
  try {
    enrolledPharmacy();
    rows("Item", []);
    server.use(http.post(`${productAPI}stock_item_setup_options`, () => HttpResponse.json({
      message: { item_groups: ["Supplies"], uoms: ["Box"], can_create: true },
    })));
    open(ROUTES.pharmacyItems);
    const trigger = await screen.findByRole("button", { name: "New stock item" });
    const user = userEvent.setup();
    await user.click(trigger);
    const dialog = within(screen.getByRole("dialog", { name: "New stock item" }));
    expect(dialog.getByLabelText("Ordinary")).toBeChecked();
    expect(dialog.queryByLabelText(/selling price/i)).not.toBeInTheDocument();
    await user.click(dialog.getByRole("button", { name: "Close" }));
    expect(trigger).toHaveFocus();
  } finally { restore(); }
});

it("does not expose stock setup when native create is denied", async () => {
  enrolledPharmacy();
  rows("Item", []);
  const checked = vi.fn();
  server.use(http.post(`${productAPI}stock_item_setup_options`, () => {
    checked();
    return HttpResponse.json({ message: { item_groups: ["Supplies"], uoms: ["Box"], can_create: false } });
  }));
  open(ROUTES.pharmacyItems);
  await waitFor(() => expect(checked).toHaveBeenCalledOnce());
  expect(screen.queryByRole("button", { name: "New stock item" })).not.toBeInTheDocument();
});

const productOptions = {
  price_list: "Clinic selling", currency: "THB", item_groups: ["Supplies"], uoms: ["Box", "mg"],
  medication_classes: ["Pain relief"], dosage_forms: ["Tablet"],
};
const product = { code: "TEST-SUPPLY", name: "Fictional supply", group: "Supplies", uom: "Box",
  price_list: "Clinic selling", rate: 19.125 };
const persistedItem = {
  code: product.code, name: "Saved fictional supply", group: "Supplies", uom: "Box",
  version: "saved-v1", can_edit_item: true, item_groups: ["Supplies", "Dressings"],
  prices_available: true, prices_has_more: false, next_price_cursor: null as string | null,
  prices: [{ id: "PRICE-SELL", version: "price-v1", price_list: "Clinic selling", currency: "THB", uom: "Box",
    rate: 20, can_edit: true, selling: true, buying: false, valid_from: "2026-11-01", valid_upto: "2026-11-30" }],
};
async function productForm(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: "Set up product" }));
  const dialog = within(screen.getByRole("dialog", { name: "Set up product" }));
  await user.type(await dialog.findByLabelText("Product code"), product.code);
  await user.type(dialog.getByLabelText("Product name"), product.name);
  await user.selectOptions(dialog.getByLabelText("Product group"), product.group);
  await user.selectOptions(dialog.getByLabelText("Stock unit"), product.uom);
  await user.type(dialog.getByLabelText("Selling price per stock unit"), String(product.rate));
  expect(dialog.getByText("THB per Box")).toBeVisible();
  return dialog;
}

it.each([false, true])("creates a product without sending stock (%s medication)", async (isMedication) => {
  const restore = installDialogMethods();
  const reads = vi.fn();
  const post = vi.fn();
  try {
    server.use(
      http.get("/api/resource/Item", () => { reads(); return HttpResponse.json({ data: [] }); }),
      http.get(`${productAPI}product_setup_options`, ({ request }) => {
        expect(new URL(request.url).search).toBe("");
        return HttpResponse.json({ message: isMedication ? productOptions :
          { ...productOptions, medication_classes: [], dosage_forms: [] } });
      }),
      http.post(`${productAPI}create_product`, async ({ request }) => {
        expect(request.headers.get("X-Frappe-CSRF-Token")).toBe("native-csrf");
        post(await request.json());
        return HttpResponse.json({ message: {
          item_code: product.code, medication: isMedication ? "MED-1" : null, item_price: "PRICE-1",
        } });
      }),
      http.post(`${productAPI}product_detail`, async ({ request }) => {
        expect(await request.json()).toEqual({ code: product.code });
        return HttpResponse.json({ message: persistedItem });
      }),
    );
    open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    const dialog = await productForm(user);
    const toggle = dialog.getByRole("checkbox", { name: /orderable as a medication/ });
    if (isMedication) {
      await user.click(toggle);
      await user.selectOptions(dialog.getByLabelText("Medication class"), "Pain relief");
      await user.type(dialog.getByLabelText("Strength"), "250");
      await user.selectOptions(dialog.getByLabelText("Strength unit"), "mg");
      await user.selectOptions(dialog.getByLabelText("Dosage form"), "Tablet");
    } else expect(toggle).toBeDisabled();
    expect(dialog.queryByLabelText(/opening stock|quantity|warehouse/i)).not.toBeInTheDocument();
    await user.click(dialog.getByRole("button", { name: "Create product" }));
    expect(await dialog.findByText("Product TEST-SUPPLY created.")).toBeVisible();
    expect(dialog.getByRole("button", { name: "Edit item" })).toBeVisible();
    expect(post).toHaveBeenCalledExactlyOnceWith({
      ...product, is_medication: isMedication,
      ...(isMedication && { medication_class: "Pain relief", strength: 250, strength_uom: "mg", dosage_form: "Tablet" }),
    });
    await waitFor(() => expect(reads).toHaveBeenCalledTimes(2));
    await user.click(dialog.getByRole("button", { name: "Edit item" }));
    const editor = within(await screen.findByRole("dialog", { name: "Edit item" }));
    expect(await editor.findByLabelText("Product name")).toHaveValue(persistedItem.name);
    expect(editor.getByText(product.code)).toBeVisible();
    expect(editor.getByRole("button", { name: "Open price PRICE-SELL" })).toBeVisible();
  } finally { restore(); }
});

it.each(["saved", "stale", "unknown", "rejected"] as const)("edits the same existing SKU without a price projection (%s)", async (outcome) => {
  const restore = installDialogMethods();
  const read = vi.fn();
  const write = vi.fn();
  const create = vi.fn();
  const saved = { ...persistedItem, prices_available: false, prices: [] };
  const next = { ...saved, name: "New item name", version: "saved-v2" };
  let current = saved;
  rows("Item", [{ name: "NATIVE-ID", item_code: product.code, item_name: saved.name, stock_uom: "Box",
    is_stock_item: 1, disabled: 0, has_batch_no: 0 }]);
  server.use(
    http.post(`${productAPI}product_detail`, async ({ request }) => {
      read(await request.json());
      return HttpResponse.json({ message: current });
    }),
    http.post(`${productAPI}create_product`, create),
    http.post(`${productAPI}update_product`, async ({ request }) => {
      write(await request.json());
      if (outcome === "unknown") { current = { ...saved, name: next.name }; return HttpResponse.error(); }
      if (outcome === "stale") { current = next; return new HttpResponse(null, { status: 409 }); }
      if (outcome === "rejected") return new HttpResponse(null, { status: 417 });
      current = next;
      return HttpResponse.json({ message: next });
    }),
  );
  try {
    open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    const edit = await screen.findByRole("button", { name: "Edit item TEST-SUPPLY" });
    await user.click(edit);
    const editor = within(screen.getByRole("dialog", { name: "Edit item" }));
    const name = await editor.findByLabelText("Product name");
    expect(name).toHaveValue(saved.name);
    expect(editor.getByText("Linked prices couldn’t be loaded.")).toBeVisible();
    expect(editor.queryByLabelText("Rate")).not.toBeInTheDocument();
    expect(editor.queryByLabelText(/stock unit|quantity/i)).not.toBeInTheDocument();
    await user.clear(name);
    await user.type(name, next.name);
    await user.click(editor.getByRole("button", { name: "Save item details" }));
    if (outcome === "saved") {
      expect(await editor.findByText("Item changes saved.")).toBeVisible();
      await user.click(editor.getByRole("button", { name: "Close" }));
      expect(edit).toHaveFocus();
      await user.click(edit);
      expect(await within(screen.getByRole("dialog", { name: "Edit item" })).findByLabelText("Product name")).toHaveValue(next.name);
    } else {
      const message = outcome === "stale" ? /changed since you opened it/i : outcome === "unknown"
        ? /save couldn’t be confirmed/i : /changes weren’t saved/i;
      expect(await editor.findByText(message)).toBeVisible();
      expect(name).toHaveValue(next.name);
      expect(editor.queryByText("Item changes saved.")).not.toBeInTheDocument();
      if (outcome !== "rejected") {
        expect(editor.getByRole("button", { name: "Save item details" })).toBeDisabled();
        await user.click(editor.getByRole("button", { name: "Check saved item" }));
        expect(await editor.findByText(outcome === "stale" ? /newer saved version/i : message)).toBeVisible();
        expect(name).toHaveValue(next.name);
        expect(editor.queryByText("Item changes saved.")).not.toBeInTheDocument();
      }
    }
    expect(write).toHaveBeenCalledExactlyOnceWith({ code: product.code, version: saved.version, changes: { name: next.name } });
    expect(read).toHaveBeenCalledWith({ code: product.code });
    expect(create).not.toHaveBeenCalled();
  } finally {
    restore();
    for (const key of Object.keys(localStorage).filter((key) => key.startsWith("clinic.product-edit.pending."))) localStorage.removeItem(key);
  }
});

it.each(["saved", "stale", "unknown"] as const)("saves only the selected linked price on a later page (%s)", async (mode) => {
  const restore = installDialogMethods();
  const selected = { ...persistedItem.prices[0]!, id: "PRICE-SPECIAL", customer: "Example Customer", uom: null };
  const other = { ...selected, id: "PRICE-READONLY", can_edit: false };
  const initial = { ...persistedItem, prices_has_more: true, next_price_cursor: "page-2" };
  let prices = [selected, other];
  const update = vi.fn();
  rows("Item", [{ name: "NATIVE-ID", item_code: product.code, item_name: initial.name, stock_uom: "Box",
    is_stock_item: 1, disabled: 0, has_batch_no: 0 }]);
  server.use(
    http.post(`${productAPI}product_detail`, async ({ request }) => {
      const body: unknown = await request.json();
      if (typeof body === "object" && body !== null && "price_cursor" in body) {
        expect(body).toEqual({ code: product.code, price_cursor: "page-2" });
        return HttpResponse.json({ message: { ...persistedItem, prices } });
      }
      expect(body).toEqual({ code: product.code });
      return HttpResponse.json({ message: initial });
    }),
    http.post(`${productAPI}update_product`, async ({ request }) => {
      update(await request.json());
      if (mode === "unknown") { prices = [other]; return HttpResponse.error(); }
      prices = [other, { ...selected, rate: 24.125, version: "price-v2" }];
      return mode === "stale" ? new HttpResponse(null, { status: 409 }) : HttpResponse.json({ message: initial });
    }),
  );
  try {
    open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Edit item TEST-SUPPLY" }));
    const editor = within(screen.getByRole("dialog", { name: "Edit item" }));
    const name = await editor.findByLabelText("Product name");
    await user.clear(name);
    await user.type(name, "Unsaved item name");
    expect(editor.queryByLabelText("Rate")).not.toBeInTheDocument();
    await user.click(editor.getByRole("button", { name: "Load more selling prices" }));
    await user.click(await editor.findByRole("button", { name: "Open price PRICE-READONLY" }));
    expect(editor.queryByRole("button", { name: "Save price" })).not.toBeInTheDocument();
    await user.click(editor.getByRole("button", { name: "Back to item" }));
    await user.click(editor.getByRole("button", { name: "Open price PRICE-SPECIAL" }));
    const rate = editor.getByLabelText("Rate");
    expect(editor.getByText("Example Customer")).toBeVisible();
    expect(rate).toHaveValue(20);
    await user.clear(rate);
    await user.type(rate, "24.125");
    await user.click(editor.getByRole("button", { name: "Save price" }));
    if (mode === "saved") {
      expect(await editor.findByText("Price saved.")).toBeVisible();
      await user.click(editor.getByRole("button", { name: "Back to item" }));
      expect(editor.getByLabelText("Product name")).toHaveValue("Unsaved item name");
    } else {
      await user.click(await editor.findByRole("button", { name: "Check saved price" }));
      if (mode === "stale") expect(await editor.findByText(/newer saved version/)).toBeVisible();
      else {
        expect(await editor.findByText(/This price is not in the linked list/)).toBeVisible();
        prices = [other, { ...selected, rate: 24.125 }];
        await user.click(editor.getByRole("button", { name: "Check saved price" }));
        expect(await editor.findByText(/No newer version of this price/)).toBeVisible();
        prices = [other, { ...selected, rate: 24.125, version: "price-v2" }];
        await user.click(editor.getByRole("button", { name: "Check saved price" }));
        expect(await editor.findByText(/newer saved version/)).toBeVisible();
      }
      expect(rate).toHaveValue(24.125);
      expect(editor.getByRole("button", { name: "Save price" })).toBeDisabled();
      expect(editor.queryByText("Price saved.")).not.toBeInTheDocument();
    }
    expect(update).toHaveBeenCalledExactlyOnceWith({ code: product.code, price_id: selected.id, version: selected.version, changes: { rate: 24.125 } });
  } finally {
    restore();
    for (const key of Object.keys(localStorage).filter((key) => key.startsWith("clinic.product-edit.pending."))) localStorage.removeItem(key);
  }
});

it.each(["conflict", "unknown", "wrong receipt"] as const)("does not overwrite or replay after %s", async (outcome) => {
  const restore = installDialogMethods();
  const post = vi.fn(() => outcome === "conflict" ? new HttpResponse(null, { status: 409 }) :
    outcome === "unknown" ? HttpResponse.error() :
      HttpResponse.json({ message: { item_code: "OTHER", medication: null, item_price: "PRICE-1" } }));
  try {
    server.use(
      http.get("/api/resource/Item", ({ request }) => HttpResponse.json({ data:
        new URL(request.url).searchParams.get("filters") === JSON.stringify({ item_code: product.code })
          ? [{ item_code: product.code, item_name: "Existing product", stock_uom: "Box" }] : [],
      })),
      http.get(`${productAPI}product_setup_options`, () => HttpResponse.json({ message: productOptions })),
      http.post(`${productAPI}create_product`, post),
    );
    const page = open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    const dialog = await productForm(user);
    await user.click(dialog.getByRole("button", { name: "Create product" }));
    const message = outcome === "conflict" ? /already exists/ : /couldn’t be confirmed/;
    expect(await dialog.findByText(message)).toBeVisible();
    await user.click(dialog.getByRole("button", { name: "Check catalog" }));
    expect(await dialog.findByText("Catalog match: TEST-SUPPLY · Existing product (Box).")).toBeVisible();
    expect(dialog.getByRole("button", { name: "Create product" })).toBeDisabled();
    expect(dialog.queryByText("Product TEST-SUPPLY created.")).not.toBeInTheDocument();
    if (outcome !== "conflict") {
      page.unmount();
      open(ROUTES.pharmacyItems);
      const again = await productForm(user);
      await user.click(again.getByRole("button", { name: "Create product" }));
      expect(await again.findByText(message)).toBeVisible();
    }
    expect(post).toHaveBeenCalledTimes(1);
  } finally {
    restore();
    for (const key of Object.keys(localStorage).filter((key) => key.startsWith("clinic.product-setup.pending."))) {
      localStorage.removeItem(key);
    }
  }
});

it("never enables the form when live setup options deny access", async () => {
  const restore = installDialogMethods();
  const post = vi.fn();
  try {
    rows("Item", []);
    server.use(
      http.get(`${productAPI}product_setup_options`, () => new HttpResponse(null, { status: 403 })),
      http.post(`${productAPI}create_product`, post),
    );
    open(ROUTES.pharmacyItems);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Set up product" }));
    expect(await screen.findByText("You don’t have access to set up products here.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Create product" })).not.toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();
  } finally { restore(); }
});

it("blocks a zero price and retains the form when native create denies access", async () => {
  const restore = installDialogMethods();
  const post = vi.fn(() => new HttpResponse(null, { status: 403 }));
  try {
    rows("Item", []);
    server.use(
      http.get(`${productAPI}product_setup_options`, () => HttpResponse.json({ message: productOptions })),
      http.post(`${productAPI}create_product`, post),
    );
    open(ROUTES.pharmacyItems);
    const user = userEvent.setup();
    const dialog = await productForm(user);
    const rate = dialog.getByLabelText("Selling price per stock unit");
    const create = dialog.getByRole("button", { name: "Create product" });
    await user.clear(rate);
    await user.type(rate, "0");
    await user.click(create);
    expect(dialog.getByRole("alert")).toHaveTextContent(/price and strength greater than zero/);
    expect(post).not.toHaveBeenCalled();
    await user.clear(rate);
    await user.type(rate, String(product.rate));
    await user.click(create);
    expect(await dialog.findByText("You don’t have access to set up products here.")).toBeVisible();
    expect(dialog.getByLabelText("Product code")).toHaveValue(product.code);
    expect(create).toBeDisabled();
    expect(post).toHaveBeenCalledTimes(1);
  } finally { restore(); }
});

it.each([
  [ROUTES.pharmacyItems, "Item", "Stock items"],
  [ROUTES.pharmacyBatches, "Batch", "Batch records"],
  [ROUTES.pharmacyBalances, "Bin", "Balances by warehouse"],
  [ROUTES.pharmacyMovements, "Stock Ledger Entry", "Stock ledger"],
])("makes only the expected read requests at %s in native mode", async (path, doctype, caption) => {
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  rows(doctype, []);
  open(path);
  expect(await screen.findByRole("table", { name: caption })).toBeVisible();
  expect(fetchSpy.mock.calls.map(([url, options]) => [String(url).split("?")[0], options?.method ?? "GET"]))
    .toEqual([
      [NATIVE_BOOTSTRAP, "GET"],
      [`/api/resource/${encodeURIComponent(doctype)}`, "GET"],
    ]);
});

it("shows stock item master fields and never a fixture balance", async () => {
  rows("Item", [{ name: "IV-SALINE", item_code: "NS-100ML", item_name: "Normal saline 100 mL", stock_uom: "Bag", disabled: 0, is_stock_item: 1, has_batch_no: 1 }]);
  open(ROUTES.pharmacyItems);
  const row = within(await screen.findByRole("row", { name: /NS-100ML/ }));
  for (const value of ["Normal saline 100 mL", "Bag", "Yes", "Enabled"]) {
    expect(row.getByText(value)).toBeVisible();
  }
  expect(row.getByRole("button", { name: "Edit item NS-100ML" })).toBeVisible();
  expect(screen.queryByRole("columnheader", { name: "On hand" })).not.toBeInTheDocument();
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
});

it("shows each batch's item, expiry and record status without implying stock", async () => {
  rows("Batch", batchRecords);
  open(ROUTES.pharmacyBatches);
  for (const batch of batchRecords) {
    const row = within(await screen.findByRole("row", { name: new RegExp(batch.batch_id) }));
    expect(row.getByRole("cell", { name: batch.item })).toBeVisible();
    expect(row.getByRole("cell", { name: batch.expiry_date })).toBeVisible();
    expect(row.getByRole("cell", { name: batch.disabled ? "Disabled" : "Enabled" })).toBeVisible();
  }
  expect(screen.getByText(/does not show warehouse stock/i)).toBeVisible();
  expect(screen.queryByRole("columnheader", { name: /warehouse|quantity/i })).not.toBeInTheDocument();
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
});

it("shows an empty live batch list without substituting demo lots", async () => {
  rows("Batch", []);
  open(ROUTES.pharmacyBatches);
  expect(await screen.findByText("No batch records found.")).toBeVisible();
  expect(screen.getAllByRole("row")).toHaveLength(2);
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
});

it("shows the recorded actual balance and unit, not available stock", async () => {
  rows("Bin", [balance]);
  open(ROUTES.pharmacyBalances);
  const row = within(await screen.findByRole("row", { name: /PARACETAMOL-500MG-TAB/ }));
  for (const value of ["Main Pharmacy - CL", "Tablet", "125.5"]) {
    expect(row.getByRole("cell", { name: value })).toBeVisible();
  }
  expect(screen.getByRole("columnheader", { name: "Actual quantity" })).toBeVisible();
  expect(screen.getByText(/not available or usable stock/i)).toBeVisible();
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
});

it("keeps ledger quantities signed and separate from post-movement balances and sample operations", async () => {
  rows("Stock Ledger Entry", [movement, { ...movement, name: "SLE-205", actual_qty: 4, qty_after_transaction: 129.5, voucher_no: "MAT-STE-2026-00062" }]);
  open(ROUTES.pharmacyMovements);
  const outgoing = within(await screen.findByRole("row", { name: /MAT-STE-2026-00061/ }));
  expect(outgoing.getByRole("cell", { name: "-2.5" })).toBeVisible();
  expect(outgoing.getByRole("cell", { name: "125.5" })).toBeVisible();
  expect(outgoing.getByText("2026-11-20 09:42:11")).toBeVisible();
  expect(outgoing.getByText("Stock Entry")).toBeVisible();
  expect(within(screen.getByRole("row", { name: /MAT-STE-2026-00062/ })).getByRole("cell", { name: "+4" })).toBeVisible();
  expect(screen.getByText(/item’s stock unit/i)).toBeVisible();
  expect(screen.queryByTestId("stock-write-form")).not.toBeInTheDocument();
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
});

it("keeps independently enabled movement write forms when the ledger is denied", async () => {
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("PHA", { "write.stock.transfer": "enabled", "write.stock.adjust": "enabled" })),
    http.get("/api/resource/Stock%20Ledger%20Entry", () => new HttpResponse(null, { status: 403 })),
  );
  open(ROUTES.pharmacyMovements);
  expect(await screen.findByRole("alert")).toHaveTextContent("You don’t have permission to view these inventory records.");
  expect(screen.getAllByTestId("stock-write-form")).toHaveLength(2);
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
});

it("treats a malformed actual quantity as unavailable and offers a read retry", async () => {
  rows("Bin", [{ ...balance, actual_qty: "0" }]);
  open(ROUTES.pharmacyBalances);
  expect(await screen.findByRole("alert")).toHaveTextContent("Inventory records are unavailable.");
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByText("Demo data", { exact: true })).not.toBeInTheDocument();
  rows("Bin", [balance]);
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("cell", { name: "125.5" })).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("pages 25 rows, hides the sentinel and reads the previous page again", async () => {
  const offsets: string[] = [];
  const pageOne = Array.from({ length: 26 }, (_, i) => ({ ...batchRecords[0], name: `batch-${i}`, batch_id: `BATCH-${i}` }));
  server.use(http.get("/api/resource/Batch", ({ request }) => {
    const offset = new URL(request.url).searchParams.get("limit_start");
    offsets.push(offset!);
    return HttpResponse.json({ data: offset === "0" ? pageOne : [pageOne[25]] });
  }));
  open(ROUTES.pharmacyBatches);
  expect(await screen.findByRole("cell", { name: "BATCH-24" })).toBeVisible();
  expect(screen.getAllByRole("row")).toHaveLength(26);
  expect(screen.queryByRole("cell", { name: "BATCH-25" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Next" }));
  expect(await screen.findByRole("cell", { name: "BATCH-25" })).toBeVisible();
  expect(screen.queryByRole("cell", { name: "BATCH-24" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Previous" }));
  expect(await screen.findByRole("cell", { name: "BATCH-24" })).toBeVisible();
  expect(offsets).toEqual(["0", "25", "0"]);
});

it("clears old rows and ignores a pending page when the session changes", async () => {
  let release!: () => void;
  const slow = new Promise<void>((resolve) => { release = resolve; });
  let pending: AbortSignal | undefined;
  let replacement = false;
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession(replacement ? "ADM" : "PHA")),
    http.get("/api/resource/Batch", async ({ request }) => {
      if (new URL(request.url).searchParams.get("limit_start") === "25") {
        pending = request.signal;
        await slow;
        return HttpResponse.json({ data: [batchRecords[1]] });
      }
      return HttpResponse.json({ data: replacement ? [batchRecords[2]] :
        Array.from({ length: 26 }, (_, i) => ({ ...batchRecords[0], name: `batch-${i}`, batch_id: `OLD-${i}` })) });
    }),
  );
  open(ROUTES.pharmacyBatches, true);
  expect(await screen.findByRole("cell", { name: "OLD-0" })).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Next" }));
  await waitFor(() => expect(pending).toBeDefined());
  expect(screen.getByText("Loading…")).toBeVisible();
  expect(screen.queryByText("OLD-0")).not.toBeInTheDocument();
  replacement = true;
  await userEvent.click(screen.getByRole("button", { name: "Change session" }));
  expect(await screen.findByRole("cell", { name: "S8H071" })).toBeVisible();
  expect(pending?.aborted).toBe(true);
  await act(async () => { release(); });
  expect(screen.queryByText("A7P193")).not.toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "S8H071" })).toBeVisible();
});

import { expect, test, type BrowserContext, type Page } from "@playwright/test";
import { createRequire } from "node:module";
import { ROUTES } from "../src/app/routes";
const require = createRequire(import.meta.url);
const en: Record<string, string> = require("../src/i18n/catalog/en.json");
const th: Record<string, string> = require("../src/i18n/catalog/th.json");

test.skip(process.env.VITE_CLINIC_NATIVE !== "1" || process.env.CLINIC_E2E_NO_BACKEND !== "1",
  "Requires native transport and local-only mocked backend.");

const key = { company: "Clinic Co", supplier: "Long-tail Supply", supplier_delivery_note: "DN-7" };
const lines = [
  { line_id: "ROW-A", item_code: "PLAIN", stock_uom: "Box", qty: 5, rate: 2, allocation_state: "not_required", lots: [] },
  { line_id: "ROW-B", item_code: "TRACKED", stock_uom: "Box", qty: 10, rate: 3, allocation_state: "unallocated", lots: [] },
];
const review = { ...key, name: "PR-7", warehouse: "Main stores", currency: "THB",
  posting_date: "2026-12-01", net_total: 40, grand_total: 40, items: lines,
  docstatus: 0, can_save: false, can_submit: false, version: "a".repeat(64) };

async function mock(context: BrowserContext, baseURL: string | undefined, gate: boolean, locale: string, pending?: Promise<void>) {
  const writes: { path: string; body: unknown }[] = [];
  const exactReads: unknown[] = [];
  const unexpected: string[] = [];
  await context.addInitScript((language) => localStorage.setItem("clinic.locale", language), locale);
  await context.route((url) => /^https?:/.test(url.protocol) && url.origin !== baseURL, (route) => route.abort());
  await context.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const message = (value: unknown) => route.fulfill({ json: { message: value } });
    if (path.endsWith("session.bootstrap")) return message({
      mode: "live", sessionEpoch: "delivery-epoch", csrfToken: "native-csrf",
      user: { id: "delivery-pharmacy", displayName: "Pharmacy", roles: ["PHA"] },
      eligibleWorkspaces: ["PHA"], capabilities: { "write.stock.receive": "enabled" },
    });
    if (path === "/api/resource/Item" && request.method() === "GET") return route.fulfill({ json: { data: [
      { name: "PLAIN", item_code: "PLAIN", item_name: "Plain gauze", stock_uom: "Box", disabled: 0, is_stock_item: 1, has_batch_no: 0 },
      { name: "TRACKED", item_code: "TRACKED", item_name: "Tracked gauze", stock_uom: "Box", disabled: 0, is_stock_item: 1, has_batch_no: 1 },
    ] } });
    if (path.endsWith("purchase_receipts.options")) return message({
      companies: [{ name: key.company, currency: "THB" }], suppliers: [{ name: "First page supply" }],
      suppliers_has_more: true, items: [], can_create: true, can_record_delivery: gate,
      warehouses: [{ name: "Main stores", company: key.company }],
    });
    if (path.endsWith("purchase_receipts.list_receipts")) return message({ rows: [], next_offset: null });
    if (path.endsWith("inventory.stock_item_setup_options")) {
      return message({ can_create: false, item_groups: [], uoms: [], item_defaults: null, batch_tracking_available: false });
    }
    if (path.endsWith("purchase_receipts.search_suppliers")) {
      expect(request.postDataJSON()).toEqual({ query: "Long-tail", exact: false });
      return message({ suppliers: [{ name: key.supplier }], has_more: false });
    }
    if (path.endsWith("purchase_receipts.save_delivery_draft")) {
      writes.push({ path, body: request.postDataJSON() });
      expect(request.headers()["x-clinic-workspace"]).toBe("PHA");
      expect(request.headers()["x-clinic-session-epoch"]).toBe("delivery-epoch");
      await pending;
      return message(review);
    }
    if (path.endsWith("purchase_receipts.delivery_status")) {
      exactReads.push(request.postDataJSON());
      return message(review);
    }
    unexpected.push(`${request.method()} ${path}`);
    return route.fulfill({ status: 404 });
  });
  return { writes, exactReads, unexpected };
}

async function fillMixed(page: Page, locale: "en" | "th", setup?: () => Promise<void>) {
  const t = locale === "en" ? en : th;
  const reference = page.getByLabel(t["deliveryEntry.reference"]);
  await expect(reference).toBeVisible();
  for (let i = 0; i < 30 && !await reference.evaluate((el) => el === document.activeElement); i++) {
    await page.keyboard.press("Tab");
  }
  await expect(reference).toBeFocused();
  await reference.fill(key.supplier_delivery_note);
  const details = page.getByRole("group", { name: t["deliveryEntry.deliveryDetails"] });
  const supplier = details.getByLabel(t["receiptDraft.supplier"], { exact: true });
  await details.getByRole("button", { name: t["receiptSupplier.find"] }).click();
  const supplierSearch = details.getByRole("searchbox", { name: t["receiptSupplier.id"] });
  await expect(supplierSearch).toBeFocused();
  await supplierSearch.fill("Long-tail");
  await page.getByRole("button", { name: t["receiptSupplier.search"] }).click();
  await page.getByRole("button", { name: key.supplier, exact: true }).click();
  await expect(supplier).toHaveValue(key.supplier);
  await expect(supplier).toBeFocused();
  await expect(supplierSearch).toHaveCount(0);
  await page.getByLabel(t["receiptDraft.company"], { exact: true }).selectOption(key.company);
  await page.getByLabel(t["deliveryEntry.warehouse"], { exact: true }).selectOption("Main stores");
  if (setup) {
    await setup();
    await expect(reference).toHaveValue(key.supplier_delivery_note);
    await expect(page.getByLabel(t["receiptDraft.supplier"], { exact: true })).toHaveValue(key.supplier);
    await expect(page.getByLabel(t["deliveryEntry.warehouse"], { exact: true })).toHaveValue("Main stores");
  } else {
    await page.getByRole("button", { name: t["deliveryEntry.addItem"] }).click();
    const search = page.getByRole("searchbox", { name: locale === "en" ? "Item code or name" : "รหัสหรือชื่อสินค้า" });
    await search.fill("box");
    await search.press("Enter");
    await page.getByRole("button", { name: /Plain gauze/ }).click();
    if (!await page.getByRole("button", { name: /Tracked gauze/ }).isVisible()) {
      await page.getByRole("button", { name: t["deliveryEntry.addItem"] }).click();
    }
    await page.getByRole("button", { name: /Tracked gauze/ }).click();
    await page.getByRole("button", { name: t["deliveryEntry.doneAdding"] }).click();
    await expect(page.getByRole("button", { name: t["deliveryEntry.addItem"] })).toBeFocused();
    await expect(search).toHaveCount(0);
  }
  const qty = page.getByRole("spinbutton", { name: t["deliveryItems.received"].replace("{{unit}}", "Box") });
  const rate = page.getByRole("spinbutton", { name: new RegExp(t["deliveryItems.cost"]) });
  await qty.nth(0).fill("5");
  await qty.nth(1).fill("10");
  await rate.nth(0).fill("2");
  await rate.nth(1).fill("3");
}

for (const [width, locale] of [[1440, "en"], [390, "th"]] as const) {
  test(`records mixed delivery on ${locale} ${width}px with mocked native API`, async ({ context, page, baseURL }, info) => {
    const observed = await mock(context, baseURL, true, locale);
    const t = locale === "en" ? en : th;
    await page.setViewportSize({ width, height: 900 });
    await page.goto(`${ROUTES.pharmacyReceive}?view=new`);
    await fillMixed(page, locale);
    if (locale === "en") {
      const dialog = page.waitForEvent("dialog");
      const back = page.getByRole("link", { name: "Back to receipts" }).click();
      const warning = await dialog;
      expect(warning.type()).toBe("confirm");
      await warning.dismiss();
      await back;
      await expect(page.getByLabel("Supplier’s delivery reference")).toHaveValue(key.supplier_delivery_note);
      await expect(page.getByRole("spinbutton", { name: "Received quantity (Box)" }).first()).toHaveValue("5");
    }
    expect(observed.writes).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: info.outputPath("delivery-entry.png"), fullPage: true, animations: "disabled" });
    if (locale === "th" && process.env.TASK3_EVIDENCE) await page.screenshot({ path: `${process.env.TASK3_EVIDENCE}/th-mobile-draft.png`, fullPage: true, animations: "disabled" });
    await page.getByRole("button", { name: t["deliveryEntry.record"] }).click();
    await expect(page.getByRole("heading", { name: /PR-7/ })).toBeFocused();
    await expect(page.getByText("TRACKED", { exact: true }).first()).toBeVisible();
    const confirmation = page.locator("section.delivery-entry");
    await expect(confirmation.getByText(t["deliveryEntry.recordedNoStock"])).toBeVisible();
    await expect(confirmation.locator("input, select, textarea")).toHaveCount(0);
    await expect(confirmation.getByRole("button", { name: t["deliveryEntry.record"] })).toHaveCount(0);
    expect(observed.writes).toHaveLength(1);
    await expect.poll(() => observed.exactReads).toEqual([{ name: "PR-7" }]);
    expect(observed.writes[0]?.body).toEqual({ ...key, warehouse: "Main stores", items: [
      { line_id: null, item_code: "PLAIN", qty: 5, rate: 2, lots: [] },
      { line_id: null, item_code: "TRACKED", qty: 10, rate: 3, lots: [] },
    ] });
    expect(observed.unexpected).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: info.outputPath("delivery-review.png"), fullPage: true, animations: "disabled" });
  });
}

test("two same-origin tabs cannot create the same pending delivery twice", async ({ context, page, baseURL }, info) => {
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const observed = await mock(context, baseURL, true, "en", pending);
  const second = await context.newPage();
  try {
    await page.goto(`${ROUTES.pharmacyReceive}?view=new`);
    await second.goto(`${ROUTES.pharmacyReceive}?view=new`);
    expect(await page.evaluate(() => typeof navigator.locks?.request)).toBe("function");
    await page.bringToFront();
    await fillMixed(page, "en");
    await second.bringToFront();
    await fillMixed(second, "en");
    await expect(page.getByRole("button", { name: "Record delivery" })).toBeEnabled();
    await expect(second.getByRole("button", { name: "Record delivery" })).toBeEnabled();
    await page.getByRole("button", { name: "Record delivery" }).click();
    await expect.poll(() => observed.writes.length).toBe(1);
    await second.getByRole("button", { name: "Record delivery" }).click();
    await expect(second.getByText(/The result is unknown/)).toBeVisible();
    await expect(second.getByLabel("Supplier’s delivery reference")).toBeDisabled();
    await expect(second.getByRole("spinbutton", { name: "Received quantity (Box)" }).first()).toBeDisabled();
    await expect(second.getByRole("button", { name: "Record delivery" })).toBeDisabled();
    expect(observed.writes).toHaveLength(1);
    await second.screenshot({ path: info.outputPath("second-tab-frozen.png"), fullPage: true, animations: "disabled" });
    release();
    await expect(page.getByRole("heading", { name: "Receipt PR-7" })).toBeVisible();
    await expect.poll(() => observed.exactReads).toEqual([{ name: "PR-7" }]);
    await page.screenshot({ path: info.outputPath("first-tab-confirmation.png"), fullPage: true, animations: "disabled" });
    expect(observed.writes).toHaveLength(1);
    expect(observed.unexpected).toEqual([]);
  } finally {
    release();
  }
});

test("legacy draft cannot race a pending delivery draft in another tab", async ({ context, page, baseURL }, info) => {
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const observed = await mock(context, baseURL, true, "en", pending);
  const legacy = await context.newPage();
  await legacy.route("**/api/method/clinic_ui.api.purchase_receipts.options", (route) => route.fulfill({ json: { message: {
    companies: [{ name: key.company, currency: "THB" }], suppliers: [{ name: key.supplier }],
    suppliers_has_more: false, items: [{ name: "PLAIN", stock_uom: "Box" }], can_create: true, can_record_delivery: false,
    warehouses: [{ name: "Main stores", company: key.company }],
  } } }));
  try {
    await page.goto(`${ROUTES.pharmacyReceive}?view=new`);
    await legacy.goto(`${ROUTES.pharmacyReceive}?view=new`);
    expect(await page.evaluate(() => typeof navigator.locks?.request)).toBe("function");
    await page.bringToFront();
    await fillMixed(page, "en");
    await legacy.bringToFront();
    const search = legacy.getByRole("searchbox", { name: "Item code or name" });
    await search.fill("PLAIN");
    await search.press("Enter");
    await legacy.getByRole("button", { name: /Plain gauze/ }).click();
    await legacy.getByLabel("Delivery reference", { exact: true }).fill(key.supplier_delivery_note);
    await legacy.getByLabel("Supplier", { exact: true }).selectOption(key.supplier);
    await expect(legacy.getByLabel("Company", { exact: true })).toHaveValue(key.company);
    await legacy.getByLabel("Warehouse", { exact: true }).selectOption("Main stores");
    await legacy.getByLabel("Quantity (Box)", { exact: true }).fill("5");
    await legacy.getByLabel("Purchase cost per Box (THB)", { exact: true }).fill("2");
    const save = legacy.getByRole("button", { name: "Save draft for review" });
    await expect(save).toBeEnabled();
    await page.getByRole("button", { name: "Record delivery" }).click();
    await expect.poll(() => observed.writes.length).toBe(1);
    await save.click();
    await expect(legacy.getByText(en["receiptDraft.draftUnknown"])).toBeVisible();
    expect(observed.writes).toHaveLength(1);
    expect(observed.unexpected).toEqual([]);
    await legacy.screenshot({ path: info.outputPath("legacy-conflict.png"), fullPage: true, animations: "disabled" });
    release();
    await expect(page.getByRole("heading", { name: "Receipt PR-7" })).toBeVisible();
    expect(observed.writes).toHaveLength(1);
    expect(observed.unexpected).toEqual([]);
  } finally {
    release();
    await legacy.close();
  }
});

test("default-off retains legacy entry without writes", async ({ context, page, baseURL }) => {
  const observed = await mock(context, baseURL, false, "en");
  await page.goto(`${ROUTES.pharmacyReceive}?view=new`);
  await expect(page.getByRole("searchbox", { name: "Item code or name" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Record delivery" })).toHaveCount(0);
  expect(observed.writes).toEqual([]);
  expect(observed.unexpected).toEqual([]);
});

const stockDefaults = { is_stock_item: true, is_purchase_item: true, is_sales_item: true, has_batch_no: false,
  has_expiry_date: false, shelf_life_in_days: 0 };
const stockItems = [
  { code: "PLAIN", name: "Plain gauze", group: "Supplies", uom: "Box", ...stockDefaults, is_sales_item: false },
  { code: "TRACKED", name: "Tracked gauze", group: "Supplies", uom: "Box", ...stockDefaults, has_batch_no: true, has_expiry_date: true },
] as const;
const newBatches = [
  { item: "TRACKED", batch_id: "LOT-A", expiry_date: "2027-01-01" },
  { item: "TRACKED", batch_id: "LOT-B", expiry_date: "2027-02-01" },
] as const;

async function mockStockSetup(page: Page) {
  const items: (typeof stockItems)[number][] = [];
  const batches: (typeof newBatches)[number][] = [];
  const itemReads: string[] = [];
  await page.route("**/api/resource/Item?**", (route) => {
    const query = new URL(route.request().url()).searchParams;
    const filters = JSON.parse(query.get("filters") ?? "{}");
    expect(filters).toEqual({ item_code: stockItems[itemReads.length].code, is_stock_item: 1, disabled: 0 });
    expect(query.has("or_filters")).toBe(false);
    itemReads.push(filters.item_code);
    return route.fulfill({ json: { data: items.filter(({ code }) => code === filters.item_code).map((item) => ({
      name: item.code, item_code: item.code, item_name: item.name, stock_uom: item.uom,
      disabled: 0, is_stock_item: 1, has_batch_no: Number(item.has_batch_no),
    })) } });
  });
  await page.route("**/api/method/clinic_ui.api.{inventory.*,receipt_batch_master.*}", async (route) => {
    const request = route.request();
    const operation = new URL(request.url()).pathname.split(".").pop();
    const body = request.postDataJSON();
    const message = (value: unknown) => route.fulfill({ json: { message: value } });
    expect(request.method()).toBe("POST");
    expect(request.headers()["x-clinic-workspace"]).toBe("PHA");
    expect(request.headers()["x-clinic-session-epoch"]).toBe("delivery-epoch");
    if (operation === "stock_item_setup_options") {
      expect(body).toEqual({ unified: true });
      return message({ can_create: true, item_groups: ["Supplies"], uoms: ["Box"], batch_tracking_available: true,
        item_defaults: stockDefaults });
    }
    if (operation === "create_stock_item") {
      const item = stockItems[items.length];
      expect(body).toEqual(item);
      items.push(item);
      return message(item);
    }
    if (operation === "stock_item_price_options") {
      expect(items.some(({ code }) => code === body.item_code)).toBe(true);
      return message({ price_lists: [{ name: "Clinic selling", currency: "THB" }], default_price_list: "Clinic selling" });
    }
    if (operation === "lots") {
      expect(body).toEqual({ item: "TRACKED" });
      expect(items).toEqual(stockItems);
      return message({
        item: { name: "TRACKED", has_batch_no: true, has_expiry_date: true, shelf_life_in_days: 0,
          naming: "manual", can_create: true },
        rows: [], next_offset: null,
      });
    }
    expect(operation).toBe("create_lot");
    const batch = newBatches[1];
    expect(body).toEqual(batch);
    batches.push(batch);
    const version = "1".repeat(64);
    return message({ batch: { ...batch, name: batch.batch_id, disabled: 0, manufacturing_date: null, version },
      version, can_delete: false });
  });
  return { items, batches, itemReads };
}

async function createStockItems(page: Page) {
  const open = page.getByRole("button", { name: "Set up product" });
  const form = page.getByRole("dialog", { name: "Set up product" });
  for (const item of stockItems) {
    await expect(open).toHaveCount(1);
    await open.click();
    await form.getByLabel("Item code", { exact: true }).fill(item.code);
    await form.getByLabel("Item name", { exact: true }).fill(item.name);
    await form.getByRole("combobox", { name: "Item group", exact: true }).selectOption(item.group);
    await form.getByRole("combobox", { name: "Stock unit", exact: true }).selectOption(item.uom);
    await form.getByRole("checkbox", { name: "Allow Sales" }).setChecked(item.is_sales_item);
    if (item.has_batch_no) {
      await form.getByRole("checkbox", { name: "Has Batch No" }).check();
      await form.getByRole("checkbox", { name: "Has Expiry Date" }).check();
    }
    await form.getByRole("button", { name: "Save Item" }).click();
    await expect(form.getByText(`Stock item ${item.code} verified.`)).toBeVisible();
    await expect(form.getByRole("button", { name: "Add batch", exact: true })).toHaveCount(0);
    await form.getByRole("button", { name: "Find item in receipt" }).click();
    await expect(form).toHaveCount(0);
    await page.getByRole("button", { name: `${item.name} · ${item.code}` }).click();
    await expect(page.getByRole("group", { name: /Plain gauze/ })).toHaveCount(1);
  }
}

for (const setup of [false, true]) test(
  `mixed delivery lifecycle ${setup ? "from unified product setup" : "uses exact authority before edit and post"}`,
  async ({ context, page, baseURL }, info) => {
  const observed = await mock(context, baseURL, true, "en");
  const stock = setup ? await mockStockSetup(page) : undefined;
  if (!stock) {
    await page.route("**/api/resource/Item?**", (route) => route.fulfill({ json: { data: [
      { name: "PLAIN", item_code: "PLAIN", item_name: "Plain gauze", stock_uom: "Box", disabled: 0, is_stock_item: 1, has_batch_no: 0 },
      { name: "TRACKED", item_code: "TRACKED", item_name: "Tracked gauze", stock_uom: "Box", disabled: 0, is_stock_item: 1, has_batch_no: 1 },
      { name: "OTHER", item_code: "OTHER", item_name: "Other sterile", stock_uom: "Box", disabled: 0, is_stock_item: 1, has_batch_no: 1 },
    ] } }));
    await page.route("**/api/method/clinic_ui.api.receipt_batch_master.lots", (route) =>
      route.fulfill({ json: { message: { item: { name: route.request().postDataJSON().item, has_batch_no: true, has_expiry_date: true,
        shelf_life_in_days: 0, naming: "manual", can_create: false }, rows: [], next_offset: null } } }));
  }
  const traffic: { method: string; operation: string; body: unknown }[] = [];
  const split = (a: number, b: number) => [
    { batch_no: "LOT-A", qty: a, expiry_date: "2027-01-01" },
    { batch_no: "LOT-B", qty: b, expiry_date: "2027-02-01" },
  ];
  const allocated = (a: number, b: number) => [
    lines[0], { ...lines[1], allocation_state: "allocated", lots: split(a, b) },
    ...(!stock ? [{ line_id: "ROW-C", item_code: "OTHER", stock_uom: "Box", qty: 5, rate: 4,
      allocation_state: "allocated", lots: [{ batch_no: "LOT-C", qty: 5, expiry_date: "2027-03-01" }] }] : []),
  ];
  const created = { ...review, items: allocated(6, 4) };
  const exact = { ...created, can_save: true, can_submit: true, submit_version: "b".repeat(64) };
  const saved = { ...review, version: "c".repeat(64), items: allocated(7, 3) };
  const refreshed = { ...saved, can_save: true, can_submit: true, submit_version: "d".repeat(64) };
  const posted = { ...saved, version: "e".repeat(64), docstatus: 1 };
  let status = exact;
  await page.route("**/api/method/clinic_ui.api.purchase_receipts.{save_delivery_draft,delivery_status,submit_delivery_draft,lot_options}", async (route) => {
    const request = route.request();
    const operation = new URL(request.url()).pathname.split(".").pop()!;
    const body = request.postDataJSON();
    traffic.push({ method: request.method(), operation, body });
    expect(request.method()).toBe("POST");
    expect(request.headers()["x-clinic-workspace"]).toBe("PHA");
    expect(request.headers()["x-clinic-session-epoch"]).toBe("delivery-epoch");
    if (operation === "lot_options") {
      expect(["TRACKED", ...(!stock ? ["OTHER"] : [])]).toContain(body.item_code);
      expect(body).toEqual({ item_code: body.item_code, query: body.query, exact: true });
      const candidates = body.item_code === "OTHER"
        ? [{ batch_id: "LOT-C", expiry_date: "2027-03-01" }]
        : (stock ? [newBatches[0], ...stock.batches] : newBatches);
      const requestedLots = candidates
        .filter((batch) => batch.batch_id === body.query)
        .map((batch) => ({ name: batch.batch_id, expiry_date: batch.expiry_date }));
      return route.fulfill({ json: { message: {
        item_code: body.item_code, stock_uom: "Box", has_more: false, lots: requestedLots,
      } } });
    }
    if (operation === "delivery_status") return route.fulfill({ json: { message: status } });
    if (operation === "save_delivery_draft") {
      const isEdit = traffic.filter((entry) => entry.operation === operation).length === 2;
      if (isEdit) status = refreshed;
      return route.fulfill({ json: { message: isEdit ? saved : created } });
    }
    status = posted as typeof status;
    return route.fulfill({ json: { message: posted } });
  });
  await page.goto(`${ROUTES.pharmacyReceive}?view=new`);
  await fillMixed(page, "en", stock ? async () => {
    await createStockItems(page);
    expect(stock.items).toEqual(stockItems);
    expect(stock.batches).toEqual([]);
    expect(stock.itemReads).toEqual(stockItems.map(({ code }) => code));
    expect(traffic.filter(({ operation }) => operation !== "lot_options")).toEqual([]);
    expect(observed.writes).toEqual([]);
  } : undefined);
  if (!stock) {
    await page.getByRole("button", { name: "Add item" }).click();
    const search = page.getByRole("searchbox", { name: "Item code or name" });
    await search.fill("other");
    await search.press("Enter");
    await page.getByRole("button", { name: /Other sterile/ }).click();
    const sibling = page.getByRole("group", { name: /Other sterile/ });
    await sibling.getByRole("spinbutton", { name: "Received quantity (Box)" }).fill("5");
    await sibling.getByRole("spinbutton", { name: /Unit purchase cost/ }).fill("4");
    await sibling.getByRole("button", { name: "Assign lots" }).click();
    await sibling.getByRole("button", { name: "Add lot" }).click();
    await sibling.getByLabel("Printed lot ID").fill("LOT-C");
    await sibling.getByRole("button", { name: "Search lots" }).click();
    await sibling.getByRole("button", { name: /LOT-C/ }).click();
    await sibling.getByRole("spinbutton", { name: "Assigned quantity (Box)" }).fill("5");
  }
  const tracked = page.getByRole("group", { name: /Tracked gauze/ });
  await tracked.getByRole("button", { name: "Assign lots" }).click();
  await tracked.getByRole("button", { name: "Add lot" }).click();
  await expect(tracked.getByLabel("Printed lot ID")).toBeFocused();
  await expect(tracked.getByRole("button", { name: "Create lot", exact: true })).toHaveCount(0);
  await tracked.getByLabel("Printed lot ID").fill("LOT-A");
  await tracked.getByRole("button", { name: "Search lots" }).click();
  await tracked.getByRole("button", { name: /LOT-A/ }).click();
  await tracked.getByRole("spinbutton", { name: "Assigned quantity (Box)" }).fill("6");
  await expect(tracked.getByText("6 of 10 Box assigned")).toBeVisible();
  await expect(tracked.getByText("4 Box still to assign")).toBeVisible();
  await expect(tracked.getByText("Lot assignments not saved.")).toBeVisible();
  if (process.env.TASK3_EVIDENCE && setup) await page.screenshot({
    path: `${process.env.TASK3_EVIDENCE}/en-desktop-partial.png`, fullPage: true, animations: "disabled",
  });
  await expect(page.getByRole("button", { name: "Record delivery" })).toBeDisabled();
  await page.getByRole("link", { name: /Tracked gauze.*4 remaining/i }).click();
  await expect(tracked).toBeFocused();
  expect(traffic.filter((entry) => entry.operation === "save_delivery_draft")).toHaveLength(0);
  await tracked.getByRole("button", { name: "Add another lot" }).click();
  await expect(tracked.getByRole("spinbutton", { name: "Received quantity (Box)" })).toHaveValue("10");
  await tracked.getByLabel("Printed lot ID").fill("LOT-B");
  await tracked.getByRole("button", { name: "Search lots" }).click();
  if (stock) {
    await tracked.getByRole("button", { name: "Create lot", exact: true }).click();
    await expect(tracked.getByLabel("Lot ID", { exact: true })).toHaveValue("LOT-B");
    if (process.env.TASK3_EVIDENCE) await page.screenshot({
      path: `${process.env.TASK3_EVIDENCE}/en-desktop-create.png`, fullPage: true, animations: "disabled",
    });
    await tracked.getByLabel(/expiry/i).fill("2027-02-01");
    await tracked.getByRole("button", { name: "Create and use lot", exact: true }).click();
  } else {
  await tracked.getByRole("button", { name: /LOT-B/ }).click();
  }
  await tracked.getByRole("spinbutton", { name: "Assigned quantity (Box)" }).nth(1).fill("4");
  await expect(tracked.getByRole("spinbutton", { name: "Received quantity (Box)" })).toHaveValue("10");
  await expect(tracked.getByText("Lot assignments not saved.")).toBeVisible();
  await page.getByRole("button", { name: "Record delivery" }).click();
  await expect(page.getByRole("heading", { name: "Receipt PR-7" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Set up product" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Post receipt" })).toHaveCount(0);
  await page.getByRole("button", { name: "Edit draft lots" }).click();
  await expect(page.getByRole("button", { name: "Set up product" })).toHaveCount(0);
  await page.getByText("Edit lot quantities").first().click();
  const quantities = page.getByRole("spinbutton", { name: "Assigned quantity (Box)" });
  await quantities.nth(0).fill("7");
  await quantities.nth(1).fill("3");
  await page.getByRole("button", { name: "Save draft", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Receipt PR-7" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Post receipt" })).toHaveCount(0);
  await page.getByRole("button", { name: "Review for posting" }).click();
  const stockSummary = page.getByRole("region", { name: "Stock to receive" });
  await expect(stockSummary.getByText("Main stores", { exact: true })).toBeVisible();
  const trackedStock = stockSummary.getByRole("listitem").filter({ has: page.getByRole("heading", { name: "TRACKED", exact: true }) });
  await expect(trackedStock.getByText("10 Box", { exact: true })).toBeVisible();
  for (const [id, qty] of [["LOT-A", "7 Box"], ["LOT-B", "3 Box"]] as const) {
    const lot = trackedStock.getByRole("listitem").filter({ hasText: id });
    await expect(lot.getByText(id, { exact: true })).toBeVisible();
    await expect(lot.getByText(qty, { exact: true })).toBeVisible();
  }
  const details = page.getByText("Receipt details and costs", { exact: true });
  await expect(details).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(details).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByText("40 THB", { exact: true }).first()).toBeVisible();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: "View lots" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Post receipt" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath("stock-review.png"), fullPage: true, animations: "disabled" });
  expect(traffic.filter((entry) => entry.operation === "submit_delivery_draft")).toHaveLength(0);
  await page.getByRole("button", { name: "Post receipt" }).click();
  await expect(page.getByText("Posted · Read-only")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Receipt PR-7" })).toBeVisible();
  await expect(page.getByText("Main stores", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: /Edit draft|Post receipt/ })).toHaveCount(0);
  const writes = traffic.filter((entry) => entry.operation === "save_delivery_draft");
  const payload = (a: number, b: number, ids: boolean) => [
    { line_id: ids ? "ROW-A" : null, item_code: "PLAIN", qty: 5, rate: 2, lots: [] },
    { line_id: ids ? "ROW-B" : null, item_code: "TRACKED", qty: 10, rate: 3,
      lots: [{ batch_no: "LOT-A", qty: a }, { batch_no: "LOT-B", qty: b }] },
    ...(!stock ? [{ line_id: ids ? "ROW-C" : null, item_code: "OTHER", qty: 5, rate: 4,
      lots: [{ batch_no: "LOT-C", qty: 5 }] }] : []),
  ];
  expect(writes.map((entry) => entry.body)).toEqual([
    { ...key, warehouse: "Main stores", items: payload(6, 4, false) },
    { ...key, warehouse: "Main stores", name: "PR-7", version: review.version, items: payload(7, 3, true) },
  ]);
  expect(traffic.filter((entry) => entry.operation !== "lot_options").map((entry) => entry.operation))
    .toEqual(["save_delivery_draft", "delivery_status", "save_delivery_draft", "delivery_status", "delivery_status", "submit_delivery_draft"]);
  expect(traffic.filter((entry) => entry.operation === "delivery_status").map((entry) => entry.body))
    .toEqual([{ name: "PR-7" }, { name: "PR-7" }, { name: "PR-7" }]);
  expect(traffic.filter((entry) => entry.operation === "submit_delivery_draft").map((entry) => entry.body))
    .toEqual([{ name: "PR-7", version: "d".repeat(64) }]);
  expect(traffic.filter((entry) => entry.operation === "lot_options").map((entry) => entry.body))
    .toEqual([...(!stock ? [{ item_code: "OTHER", query: "LOT-C", exact: true }] : []),
      { item_code: "TRACKED", query: "LOT-A", exact: true },
      ...Array.from({ length: stock ? 3 : 1 }, () => ({ item_code: "TRACKED", query: "LOT-B", exact: true }))]);
  expect(observed.writes).toEqual([]);
  expect(observed.unexpected).toEqual([]);
});

for (const width of [390, 834]) test.describe(`Thai posting review at ${width}px`, () => {
  test.use({ hasTouch: true });
  test("shows stock before deliberate touch posting", async ({ context, page, baseURL }) => {
    const observed = await mock(context, baseURL, true, "th");
    const allocated = { ...review, can_save: true, can_submit: true, submit_version: "b".repeat(64),
      items: [lines[0], { ...lines[1], allocation_state: "allocated", lots: [
        { batch_no: "LOT-A", qty: 6, expiry_date: "2027-01-01" },
        { batch_no: "LOT-B", qty: 4, expiry_date: "2027-02-01" },
      ] }] };
    const submits: unknown[] = [];
    await page.route("**/api/method/clinic_ui.api.purchase_receipts.save_delivery_draft", (route) =>
      route.fulfill({ json: { message: review } }));
    await page.route("**/api/method/clinic_ui.api.purchase_receipts.delivery_status", (route) => {
      observed.exactReads.push(route.request().postDataJSON());
      return route.fulfill({ json: { message: allocated } });
    });
    await page.route("**/api/method/clinic_ui.api.purchase_receipts.submit_delivery_draft", (route) => {
      submits.push(route.request().postDataJSON());
      return route.fulfill({ json: { message: { ...review, items: allocated.items, docstatus: 1, version: "e".repeat(64) } } });
    });
    await page.setViewportSize({ width, height: 900 });
    await page.goto(`${ROUTES.pharmacyReceive}?view=new`);
    await fillMixed(page, "th");
    await page.getByRole("button", { name: th["deliveryEntry.record"], exact: true }).tap();
    await page.getByRole("button", { name: th["deliveryEntry.reviewReceipt"] }).tap();
    const summary = page.getByRole("region", { name: th["deliveryEntry.stockToReceive"] });
    await expect(summary.getByText("Main stores", { exact: true })).toBeVisible();
    const plain = summary.getByRole("listitem").filter({ has: page.getByRole("heading", { name: "PLAIN", exact: true }) });
    await expect(plain.getByText("5 Box", { exact: true })).toBeVisible();
    const tracked = summary.getByRole("listitem").filter({ has: page.getByRole("heading", { name: "TRACKED", exact: true }) });
    await expect(tracked.getByText("10 Box", { exact: true })).toBeVisible();
    for (const [id, qty] of [["LOT-A", "6 Box"], ["LOT-B", "4 Box"]] as const) {
      const lot = tracked.getByRole("listitem").filter({ hasText: id });
      await expect(lot.getByText(id, { exact: true })).toBeVisible();
      await expect(lot.getByText(qty, { exact: true })).toBeVisible();
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    expect(submits).toEqual([]);
    expect(observed.exactReads).toEqual([{ name: "PR-7" }, { name: "PR-7" }]);
    await summary.scrollIntoViewIfNeeded();
    if (process.env.TASK3_EVIDENCE) await page.screenshot({
      path: `${process.env.TASK3_EVIDENCE}/th-${width}-posting-summary.png`, animations: "disabled",
    });
    const details = page.getByText(th["deliveryEntry.receiptAndCosts"], { exact: true });
    await details.focus();
    await expect(details).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.getByText("40 THB", { exact: true }).first()).toBeVisible();
    await page.keyboard.press("Enter");
    const post = page.getByRole("button", { name: th["deliveryEntry.postReceipt"] });
    await page.keyboard.press("Tab");
    await expect(page.getByRole("button", { name: th["deliveryEntry.backToDraft"] })).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(post).toBeFocused();
    await post.scrollIntoViewIfNeeded();
    if (process.env.TASK3_EVIDENCE) await page.screenshot({
      path: `${process.env.TASK3_EVIDENCE}/th-${width}-posting-action.png`, animations: "disabled",
    });
    expect(submits).toEqual([]);
    await post.tap();
    await expect(page.getByText(th["deliveryEntry.posted"])).toBeVisible();
    expect(submits).toEqual([{ name: "PR-7", version: "b".repeat(64) }]);
    expect(observed.writes).toEqual([]);
    expect(observed.unexpected).toEqual([]);
  });
});
for (const width of [390, 834]) test(`Thai inline lot creation at ${width}px`, async ({ context, page, baseURL }) => {
  const observed = await mock(context, baseURL, true, "th");
  await page.route("**/api/method/clinic_ui.api.receipt_batch_master.lots", (route) =>
    route.fulfill({ json: { message: { item: { name: "TRACKED", has_batch_no: true, has_expiry_date: true,
      shelf_life_in_days: 0, naming: "manual", can_create: true }, rows: [], next_offset: null } } }));
  await page.route("**/api/method/clinic_ui.api.purchase_receipts.lot_options", (route) => {
    expect(route.request().postDataJSON()).toEqual({ item_code: "TRACKED", query: "PRINTED-TH", exact: true });
    return route.fulfill({ json: { message: { item_code: "TRACKED", stock_uom: "Box", has_more: false, lots: [] } } });
  });
  await page.setViewportSize({ width, height: 900 });
  await page.goto(`${ROUTES.pharmacyReceive}?view=new`);
  await fillMixed(page, "th");
  const tracked = page.getByRole("group", { name: /Tracked gauze/ });
  await tracked.getByRole("button", { name: th["deliveryItems.assignLots"] }).click();
  await tracked.getByRole("button", { name: th["receiptLots.add"] }).click();
  await tracked.getByLabel(th["receiptLots.printedId"]).fill("PRINTED-TH");
  await tracked.getByRole("button", { name: th["receiptLots.search"] }).click();
  await tracked.getByRole("button", { name: th["receiptLots.newLot"], exact: true }).click();
  await expect(tracked.getByLabel(th["receiptLots.identifier"], { exact: true })).toHaveValue("PRINTED-TH");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  if (process.env.TASK3_EVIDENCE) await page.screenshot({
    path: `${process.env.TASK3_EVIDENCE}/th-${width}-create.png`, fullPage: true, animations: "disabled",
  });
  expect(observed.writes).toEqual([]);
  expect(observed.unexpected).toEqual([]);
});

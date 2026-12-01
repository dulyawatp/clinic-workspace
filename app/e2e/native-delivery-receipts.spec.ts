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
    unexpected.push(`${request.method()} ${path}`);
    return route.fulfill({ status: 404 });
  });
  return { writes, unexpected };
}

async function fillMixed(page: Page, locale: "en" | "th") {
  const t = locale === "en" ? en : th;
  const reference = page.getByLabel(t["deliveryEntry.reference"]);
  await expect(reference).toBeVisible();
  for (let i = 0; i < 30 && !await reference.evaluate((el) => el === document.activeElement); i++) {
    await page.keyboard.press("Tab");
  }
  await expect(reference).toBeFocused();
  await reference.fill(key.supplier_delivery_note);
  await page.getByRole("searchbox", { name: t["receiptSupplier.id"] }).fill("Long-tail");
  await page.getByRole("button", { name: t["receiptSupplier.search"] }).click();
  await page.getByRole("button", { name: key.supplier, exact: true }).click();
  await expect(page.getByLabel(t["receiptDraft.supplier"], { exact: true })).toHaveValue(key.supplier);
  await page.getByLabel(t["receiptDraft.company"], { exact: true }).selectOption(key.company);
  await page.getByLabel(t["deliveryEntry.warehouse"], { exact: true }).selectOption("Main stores");
  await page.getByRole("button", { name: t["deliveryEntry.addItem"] }).click();
  const search = page.getByRole("searchbox", { name: locale === "en" ? "Item code or name" : "รหัสหรือชื่อสินค้า" });
  await search.fill("box");
  await search.press("Enter");
  await page.getByRole("button", { name: /Plain gauze/ }).click();
  if (!await page.getByRole("button", { name: /Tracked gauze/ }).isVisible()) {
    await page.getByRole("button", { name: t["deliveryEntry.addItem"] }).click();
  }
  await page.getByRole("button", { name: /Tracked gauze/ }).click();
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
    await page.getByRole("button", { name: t["deliveryEntry.record"] }).click();
    await expect(page.getByRole("heading", { name: /PR-7/ })).toBeFocused();
    await expect(page.getByText("TRACKED", { exact: true }).first()).toBeVisible();
    const confirmation = page.locator("section.delivery-entry");
    await expect(confirmation.getByText(t["deliveryEntry.recordedNoStock"])).toBeVisible();
    await expect(confirmation.locator("input, select, textarea")).toHaveCount(0);
    await expect(confirmation.getByRole("button", { name: t["deliveryEntry.record"] })).toHaveCount(0);
    expect(observed.writes).toHaveLength(1);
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

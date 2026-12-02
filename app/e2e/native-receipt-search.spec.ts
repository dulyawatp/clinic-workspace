import { expect, test, type BrowserContext } from "@playwright/test";
import { readFileSync } from "node:fs";
import { ROUTES } from "../src/app/routes";
const en: Record<string, string> = JSON.parse(readFileSync(new URL("../src/i18n/catalog/en.json", import.meta.url), "utf8"));
const th: Record<string, string> = JSON.parse(readFileSync(new URL("../src/i18n/catalog/th.json", import.meta.url), "utf8"));

test.skip(process.env.VITE_CLINIC_NATIVE !== "1", "Requires native transport in Vite.");

/**
 * Read-only discovery. Two posted deliveries share one remembered item and one
 * supplier, so only the search narrows them apart; the mocked windows mirror the
 * server contract: page one can be empty with continuation, and the detail
 * carries the applied item query back as a per-line `matches_query` flag. The
 * journey never opens the entry form and asserts that no write RPC is sent.
 */
const supplier = { id: "FICTIONAL-SUP", name: "Fictional Supply Co., Ltd." };
const rememberedItem = { item_code: "PARACETAMOL-500", item_name: "Paracetamol 500 mg", qty: 60, uom: "Tablet" };
const otherItems = [
  { item_code: "GAUZE-BOX", item_name: "Sterile gauze", qty: 2, uom: "Box" },
  { item_code: "SALINE-500", item_name: "Saline 500 ml", qty: 4, uom: "Bottle" },
];
const deliveries = [
  {
    name: "PR-FICTIONAL-201", docstatus: 1, supplier: supplier.id, supplier_name: supplier.name,
    supplier_delivery_note: "DELIVERY-201", posting_date: "2026-11-24",
    currency: "THB", grand_total: 300, warehouse: { kind: "single", name: "Main stores" },
  },
  {
    name: "PR-FICTIONAL-202", docstatus: 1, supplier: supplier.id, supplier_name: supplier.name,
    supplier_delivery_note: "DELIVERY-202", posting_date: "2026-11-27",
    currency: "THB", grand_total: 120, warehouse: { kind: "single", name: "Main stores" },
  },
];
const target = deliveries[1]!;
const typedQuery = "PARACETAMOL";
const typedSupplier = "Fictional Supply";

type ListBody = { status: string; query: string; supplier?: string; offset: number };
type Journey = {
  list: ListBody[];
  detail: Array<{ name?: string; query?: string }>;
  writes: string[];
  unexpected: unknown[];
  external: string[];
};

async function mockNative(context: BrowserContext, baseURL: string | undefined, journey: Journey) {
  await context.route((url) => /^https?:/.test(url.protocol) && url.origin !== baseURL, (route) => {
    journey.external.push(route.request().url());
    return route.abort();
  });
  await context.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const message = (value: unknown) => route.fulfill({ json: { message: value } });
    if (path.endsWith("session.bootstrap")) return message({
      mode: "live", sessionEpoch: "fictional-epoch", csrfToken: "fictional-csrf",
      user: { id: "fictional-PHA", displayName: "Fictional Pharmacy", roles: ["PHA"] },
      eligibleWorkspaces: ["PHA"], capabilities: {},
    });
    if (path.endsWith("purchase_receipts.list_receipts")) {
      const body = request.postDataJSON() as ListBody;
      journey.list.push(body);
      if (body.status === "all" && body.query === "" && body.offset === 0 && body.supplier === undefined)
        return message({ rows: [], next_offset: null });
      if (body.status === "posted" && body.query === "" && body.offset === 0 && body.supplier === undefined)
        return message({ rows: [], next_offset: null });
      if (body.status === "posted" && body.query === typedQuery && body.supplier === typedSupplier && body.offset === 0)
        return message({ rows: [], next_offset: 25 });
      if (body.status === "posted" && body.query === typedQuery && body.supplier === typedSupplier && body.offset === 25)
        return message({ rows: deliveries.map((row) => ({ ...row, items: [rememberedItem] })), next_offset: null });
      journey.unexpected.push({ path, body });
      return route.fulfill({ status: 500 });
    }
    if (path.endsWith("purchase_receipts.receipt_detail")) {
      const body = request.postDataJSON() as { name?: string; query?: string };
      journey.detail.push(body);
      if (body.name !== target.name) {
        journey.unexpected.push({ path, body });
        return route.fulfill({ status: 404 });
      }
      return message({
        summary: target,
        items: [
          { ...rememberedItem, matches_query: body.query === typedQuery },
          { ...otherItems[0]!, matches_query: false },
          { ...otherItems[1]!, matches_query: false },
        ],
        review: null,
        review_state: "unsupported",
      });
    }
    if (request.method() === "POST") journey.writes.push(path);
    journey.unexpected.push({ path, method: request.method() });
    return route.fulfill({ status: 404 });
  });
}

/** React StrictMode runs effects twice in dev; identical adjacent reads collapse. */
function consecutiveUnique<T>(items: T[]): T[] {
  return items.filter((item, index) => index === 0 || JSON.stringify(item) !== JSON.stringify(items[index - 1]));
}

for (const [width, locale] of [[390, "th"], [834, "en"], [1440, "en"]] as const) {
  test(`read-only receipt discovery ${width}px (${locale})`, async ({ context, page, baseURL }, info) => {
    const labels = locale === "th" ? th : en;
    const copy = (key: string) => labels[key]!;
    const pageLabel = (pageNumber: number) => copy("inventoryRead.page").replace("{{page}}", String(pageNumber));
    const journey: Journey = { list: [], detail: [], writes: [], unexpected: [], external: [] };
    await mockNative(context, baseURL, journey);
    await context.addInitScript((language) => localStorage.setItem("clinic.locale", language), locale);
    await page.setViewportSize({ width, height: 900 });
    await page.goto(ROUTES.pharmacyReceive);
    await expect(page.getByRole("heading", { name: copy("receiptList.title") })).toBeVisible();
    await expect(page.getByText(copy("receiptList.empty"))).toBeVisible();

    const postedFilter = page.getByRole("button", { name: copy("receiptList.posted"), exact: true });
    await postedFilter.click();
    await expect(postedFilter).toHaveAttribute("aria-pressed", "true");

    const search = page.getByRole("searchbox", { name: copy("receiptList.search") });
    const supplierField = page.getByLabel(copy("receiptDraft.supplier"), { exact: true });
    await search.fill(typedQuery);
    await supplierField.fill(typedSupplier);
    await supplierField.press("Enter");

    // Sparse window: no visible match here, but the search continues.
    await expect(page.getByText(copy("receiptList.emptyPage"))).toBeVisible();
    const pagination = page.getByRole("navigation", { name: copy("receiptList.pagination") });
    await expect(pagination.getByRole("status")).toHaveText(pageLabel(1));
    const next = pagination.getByRole("button", { name: copy("action.next"), exact: true });
    await expect(next).toBeEnabled();
    expect(new URL(page.url()).search).toBe("");
    await expect(page.getByText(copy("receiptList.noMatch"))).toHaveCount(0);
    await expect(search).toHaveValue(typedQuery);
    await expect(supplierField).toHaveValue(typedSupplier);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: info.outputPath("list-window-empty.png"), animations: "disabled", fullPage: true });

    await next.click();
    await expect(pagination.getByRole("status")).toHaveText(pageLabel(2));
    await expect(page.getByText(copy("receiptList.emptyPage"))).toHaveCount(0);
    const rowA = page.getByRole("link", { name: `${supplier.name} ${deliveries[0]!.name}`, exact: true });
    const rowB = page.getByRole("link", { name: `${supplier.name} ${target.name}`, exact: true });
    await expect(rowA).toBeVisible();
    await expect(rowB).toBeVisible();
    const rowACard = page.getByRole("listitem").filter({ has: rowA });
    const rowBCard = page.getByRole("listitem").filter({ has: rowB });
    await expect(rowACard.getByText(deliveries[0]!.supplier_delivery_note)).toBeVisible();
    await expect(rowACard.getByText("24/11/2026")).toBeVisible();
    await expect(rowACard.getByText(rememberedItem.item_name)).toBeVisible();
    await expect(rowACard.getByText("60 Tablet", { exact: true })).toBeVisible();
    await expect(rowBCard.getByText(target.supplier_delivery_note)).toBeVisible();
    await expect(rowBCard.getByText("27/11/2026")).toBeVisible();
    await expect(rowBCard.getByText(rememberedItem.item_name)).toBeVisible();
    await expect(rowBCard.getByText("60 Tablet", { exact: true })).toBeVisible();
    await expect(page.getByText(copy("receiptList.noMatch"))).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: info.outputPath("list-results.png"), animations: "disabled", fullPage: true });

    await rowB.focus();
    await page.keyboard.press("Enter");
    const heading = page.getByRole("heading", { name: copy("receiptList.postedReview") });
    await expect(heading).toBeVisible();
    await expect(heading).toBeFocused();
    const detailUrl = new URL(page.url());
    expect(detailUrl.searchParams.get("receipt")).toBe(target.name);
    expect(detailUrl.searchParams.has("query")).toBe(false);
    expect(detailUrl.search).not.toContain(typedQuery);
    expect(detailUrl.search).not.toContain("Supply");
    await expect(page.getByText(target.name, { exact: true }).first()).toBeVisible();
    await expect(page.getByText(target.supplier_delivery_note, { exact: true }).first()).toBeVisible();
    await expect(page.getByText(supplier.name, { exact: true }).first()).toBeVisible();
    await expect(page.getByText(copy("receiptList.unsupportedReview"))).toBeVisible();
    await expect(page.getByRole("button", { name: copy("receiptDraft.post"), exact: true })).toHaveCount(0);

    const items = page.getByRole("list", { name: copy("receiptList.items") });
    await expect(items.getByRole("listitem")).toHaveCount(3);
    const marks = items.locator("mark");
    await expect(marks).toHaveCount(1);
    await expect(marks).toContainText(rememberedItem.item_name);
    await expect(marks).toContainText(copy("receiptList.itemMatch"));
    await expect(items).toContainText(otherItems[0]!.item_name);
    await expect(items).toContainText(otherItems[1]!.item_name);
    await expect(items).toContainText("60 Tablet");
    await expect(items).toContainText("2 Box");
    await expect(items).toContainText("4 Bottle");
    await expect(items.getByRole("listitem").filter({ hasText: otherItems[0]!.item_name }).locator("mark")).toHaveCount(0);
    await expect(items.getByRole("listitem").filter({ hasText: otherItems[1]!.item_name }).locator("mark")).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: info.outputPath("detail-posted.png"), animations: "disabled", fullPage: true });

    const readsBeforeBack = journey.list.length;
    await page.getByRole("link", { name: copy("receiptList.back") }).click();
    await expect(rowB).toBeFocused();
    await expect(search).toHaveValue(typedQuery);
    await expect(supplierField).toHaveValue(typedSupplier);
    await expect(postedFilter).toHaveAttribute("aria-pressed", "true");
    await expect(pagination.getByRole("status")).toHaveText(pageLabel(2));
    await expect(rowA).toBeVisible();
    expect(journey.list.length).toBeGreaterThan(readsBeforeBack);

    expect(consecutiveUnique(journey.list)).toEqual([
      { status: "all", query: "", offset: 0 },
      { status: "posted", query: "", offset: 0 },
      { status: "posted", query: typedQuery, supplier: typedSupplier, offset: 0 },
      { status: "posted", query: typedQuery, supplier: typedSupplier, offset: 25 },
    ]);
    expect(journey.detail.length).toBeGreaterThan(0);
    for (const body of journey.detail) expect(body).toEqual({ name: target.name, query: typedQuery });
    expect(journey.writes).toEqual([]);
    expect(journey.unexpected).toEqual([]);
    expect(journey.external).toEqual([]);
  });
}

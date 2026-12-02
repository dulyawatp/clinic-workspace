import { expect, test, type BrowserContext } from "@playwright/test";
import { readFileSync } from "node:fs";
import { ROUTES } from "../src/app/routes";
const en: Record<string, string> = JSON.parse(readFileSync(new URL("../src/i18n/catalog/en.json", import.meta.url), "utf8"));
const th: Record<string, string> = JSON.parse(readFileSync(new URL("../src/i18n/catalog/th.json", import.meta.url), "utf8"));

test.skip(process.env.VITE_CLINIC_NATIVE !== "1", "Requires native transport in Vite.");

const delivery = {
  company: "Fictional Clinic", supplier: "Fictional Supply", supplier_delivery_note: "DELIVERY-4",
  item_code: "GAUZE-BOX", stock_uom: "Box", warehouse: "Main stores", qty: 3, rate: 29.13,
};
const draft = { ...delivery, name: "PR-FICTIONAL-101", version: "draft-v1", docstatus: 0 as 0 | 1,
  currency: "THB", net_total: 87.39, grand_total: 87.39, can_submit: true };
// Readable supplier display, distinct from the native supplier ID the draft posts.
const supplierName = "Fictional Supply Co., Ltd.";
const rowItem = { item_code: delivery.item_code, item_name: "Fictional gauze", qty: delivery.qty, uom: delivery.stock_uom };

for (const [width, locale] of [[390, "th"], [834, "en"], [1440, "en"]] as const) {
  test(`persisted receipt workflow ${width}px (${locale})`, async ({ browser, page, context, baseURL }, info) => {
    let record: typeof draft | null = null;
    const writes: string[] = [];
    const labels = locale === "th" ? th : en;
    const copy = (key: keyof typeof en) => labels[key];
    async function setup(ctx: BrowserContext) {
      await ctx.addInitScript((language) => localStorage.setItem("clinic.locale", language), locale);
      await ctx.route((url) => /^https?:/.test(url.protocol) && url.origin !== baseURL, (route) => route.abort());
      await ctx.route("**/api/**", async (route) => {
        const req = route.request();
        const path = new URL(req.url()).pathname;
        const message = (value: unknown) => route.fulfill({ json: { message: value } });
        if (path.endsWith("session.bootstrap")) return message({
          mode: "live", sessionEpoch: "fictional-epoch", csrfToken: "fictional-csrf",
          user: { id: "fictional-PHA", displayName: "Fictional Pharmacy", roles: ["PHA"] },
          eligibleWorkspaces: ["PHA"], capabilities: {},
        });
        if (path === "/api/resource/Item") return route.fulfill({ json: { data: [{
          name: delivery.item_code, item_code: delivery.item_code, item_name: "Fictional gauze",
          stock_uom: "Box", disabled: 0, is_stock_item: 1, has_batch_no: 0,
        }] } });
        if (path.endsWith("purchase_receipts.options")) return message({
          companies: [{ name: delivery.company, currency: "THB" }], suppliers: [{ name: delivery.supplier }],
          items: [{ name: delivery.item_code, stock_uom: "Box" }], can_create: true,
          warehouses: [{ name: delivery.warehouse, company: delivery.company }],
        });
        const summary = () => record && ({
          name: record.name, docstatus: record.docstatus, supplier: record.supplier,
          supplier_name: supplierName,
          supplier_delivery_note: record.supplier_delivery_note, posting_date: "2026-11-30",
          currency: record.currency, grand_total: record.grand_total, warehouse: { kind: "single", name: record.warehouse },
          items: [rowItem],
        });
        if (path.endsWith("purchase_receipts.list_receipts")) {
          const { status, query } = req.postDataJSON();
          const matches = record && (status === "all" || (status === "draft" ? record.docstatus === 0 : record.docstatus === 1))
            && (!query || record.name.includes(query) || record.supplier.includes(query) || record.supplier_delivery_note.includes(query));
          return message({ rows: matches ? [summary()] : [], next_offset: null });
        }
        if (path.endsWith("purchase_receipts.receipt_detail")) {
          if (!record || req.postDataJSON().name !== record.name) return route.fulfill({ status: 404 });
          return message({
            summary: summary(), review: record, review_state: "available",
            // The applied query here is the receipt ID, so no line is an item match.
            items: [{ ...rowItem, matches_query: false }],
          });
        }
        if (path.endsWith("purchase_receipts.status")) return message(record);
        if (path.endsWith("purchase_receipts.create_draft")) {
          writes.push("create_draft");
          expect(req.postDataJSON()).toEqual(delivery);
          record = { ...draft };
          return message(record);
        }
        if (path.endsWith("purchase_receipts.submit")) {
          writes.push("submit");
          expect(req.postDataJSON()).toEqual({ name: draft.name, version: draft.version });
          record = { ...draft, docstatus: 1, version: "posted-v2", can_submit: false };
          return message(record);
        }
        if (req.method() !== "GET") writes.push(`unexpected:${path}`);
        return route.fulfill({ status: 404 });
      });
    }
    await setup(context);
    await page.setViewportSize({ width, height: 900 });
    await page.goto(ROUTES.pharmacyReceive);
    await expect(page.getByRole("heading", { name: copy("receiptList.title") })).toBeVisible();
    expect(writes).toEqual([]);
    await page.screenshot({ path: info.outputPath("list-empty.png"), animations: "disabled", fullPage: true });
    await page.getByRole("link", { name: copy("receiptList.new") }).click();
    const itemSearch = page.getByRole("searchbox", { name: copy("receiptItems.search") });
    await itemSearch.fill("GAUZE");
    await itemSearch.press("Enter");
    await page.getByRole("button", { name: /Fictional gauze.*GAUZE-BOX/ }).click();
    await page.getByLabel(copy("receiptDraft.supplier"), { exact: true }).selectOption(delivery.supplier);
    await page.getByLabel(copy("receiptDraft.reference"), { exact: true }).fill(delivery.supplier_delivery_note);
    await page.getByLabel(copy("receiptDraft.warehouse"), { exact: true }).selectOption(delivery.warehouse);
    await page.getByLabel(locale === "th" ? "จำนวน (Box)" : "Quantity (Box)").fill("3");
    await page.getByLabel(locale === "th" ? "ต้นทุนซื้อต่อ Box (THB)" : "Purchase cost per Box (THB)").fill("29.13");
    expect(writes).toEqual([]);
    await page.getByRole("button", { name: copy("receiptDraft.save") }).click();
    await expect(page.getByRole("heading", { name: copy("receiptList.draftReview") })).toBeFocused();
    expect(writes).toEqual(["create_draft"]);
    await page.getByRole("link", { name: copy("receiptList.back") }).click();
    await page.getByRole("button", { name: copy("receiptList.draft"), exact: true }).click();
    const listSearch = page.getByRole("searchbox", { name: copy("receiptList.search") });
    await listSearch.fill(draft.name);
    await listSearch.press("Enter");
    const row = page.getByRole("link", { name: `${supplierName} ${draft.name}`, exact: true });
    await expect(row).toBeVisible();
    await page.screenshot({ path: info.outputPath("list-draft.png"), animations: "disabled", fullPage: true });
    await row.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("heading", { name: copy("receiptList.draftReview") })).toBeFocused();
    expect(writes).toEqual(["create_draft"]);
    await page.getByRole("link", { name: copy("receiptList.back") }).click();
    await expect(row).toBeFocused();
    await expect(listSearch).toHaveValue(draft.name);
    await expect(page.getByRole("button", { name: copy("receiptList.draft"), exact: true })).toHaveAttribute("aria-pressed", "true");
    await row.press("Enter");
    await page.getByRole("button", { name: copy("receiptDraft.post") }).click();
    await expect(page.getByText(draft.name).first()).toBeVisible();
    expect(writes).toEqual(["create_draft", "submit"]);
    await page.getByRole("link", { name: copy("receiptList.back") }).click();
    await page.getByRole("button", { name: copy("receiptList.posted"), exact: true }).click();
    await expect(row).toBeVisible();
    await page.screenshot({ path: info.outputPath("list-posted.png"), animations: "disabled", fullPage: true });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    const independent = await browser.newContext({ viewport: { width, height: 900 }, baseURL });
    try {
      await setup(independent);
      const other = await independent.newPage();
      await other.goto(ROUTES.pharmacyReceive);
      const search = other.getByRole("searchbox", { name: copy("receiptList.search") });
      await search.fill(draft.name);
      await search.press("Enter");
      await other.getByRole("link", { name: `${supplierName} ${draft.name}`, exact: true }).click();
      await expect(other.getByRole("heading", { name: copy("receiptList.postedReview") })).toBeVisible();
      await other.reload();
      await expect(other.getByRole("heading", { name: copy("receiptList.postedReview") })).toBeVisible();
      await expect(other.getByText(delivery.item_code)).toBeVisible();
      await expect(other.getByRole("button", { name: copy("receiptDraft.post") })).toHaveCount(0);
      expect(await other.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      await other.screenshot({ path: info.outputPath("detail-posted.png"), animations: "disabled", fullPage: true });
      expect(writes).toEqual(["create_draft", "submit"]);
    } finally {
      await independent.close();
    }
  });
}

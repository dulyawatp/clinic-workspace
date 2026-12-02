import { expect, test, type BrowserContext } from "@playwright/test";
import { ROUTES } from "../src/app/routes";

test.skip(process.env.VITE_CLINIC_NATIVE !== "1" || process.env.CLINIC_E2E_NO_BACKEND !== "1",
  "Requires VITE_CLINIC_NATIVE=1 and CLINIC_E2E_NO_BACKEND=1.");

const purchaseReceipts = "/api/method/clinic_ui.api.purchase_receipts.";
const batchMaster = "/api/method/clinic_ui.api.receipt_batch_master.";
const draft = {
  name: "PR-FICTIONAL-LOT", version: "draft-v1", docstatus: 0,
  posting_date: "2026-12-01",
  company: "Fictional Clinic", supplier: "Fictional Supplies", supplier_delivery_note: "FICTIONAL-DELIVERY",
  item_code: "GAUZE-FICTIONAL", stock_uom: "Box", warehouse: "Fictional Main Stores",
  qty: 10, rate: 20, currency: "THB", net_total: 200, grand_total: 200,
  purchase_order: null, purchase_order_item: null, can_save: true, can_submit: true,
  lots: [{ batch_no: "LOT-MAR-30", qty: 6, expiry_date: "2030-03-01" },
    { batch_no: "LOT-APR-30", qty: 4, expiry_date: "2030-04-01" }],
};
const item = {
  name: draft.item_code, item_code: draft.item_code, item_name: "Fictional gauze",
  stock_uom: draft.stock_uom, disabled: 0, is_stock_item: 1, has_batch_no: 1,
};
const entry = `${ROUTES.pharmacyReceive}?view=new`;
const detail = `${ROUTES.pharmacyReceive}?receipt=${draft.name}`;

async function mockReceiptLots(context: BrowserContext, baseURL: string | undefined, {
  gate, locale = "en",
}: { gate?: boolean; locale?: "en" | "th" } = {}) {
  if (!baseURL) throw new Error("Missing local test origin");
  let record = structuredClone(draft);
  const writes: Array<{ path: string; input: unknown }> = [];
  const statusReads: unknown[] = [];
  let lotReads = 0;
  await context.addInitScript((value) => localStorage.setItem("clinic.locale", value), locale);
  await context.route((url) => /^https?:/.test(url.protocol) && url.origin !== new URL(baseURL).origin, (route) => route.abort());
  await context.route("**/api/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const message = (value: unknown) => route.fulfill({ json: { message: value } });
    if (path.endsWith("session.bootstrap")) return message({
      mode: "live", sessionEpoch: "fictional-lot-epoch", csrfToken: "fictional-csrf",
      user: { id: "fictional-pharmacy", displayName: "Fictional Pharmacy", roles: ["PHA"] },
      eligibleWorkspaces: ["PHA"], capabilities: {},
    });
    if (path === "/api/resource/Item") return route.fulfill({ json: { data: [item] } });
    if (path === `${purchaseReceipts}options`) return message({
      companies: [{ name: draft.company, currency: draft.currency }], suppliers: [{ name: draft.supplier }],
      items: [], warehouses: [{ name: draft.warehouse, company: draft.company }], can_create: true,
      ...(gate !== undefined && { can_assign_receipt_lots: gate }),
    });
    const line = { item_code: item.item_code, item_name: item.item_name, qty: record.qty, uom: item.stock_uom };
    const summary = {
      name: record.name, docstatus: 0, supplier: record.supplier, supplier_name: record.supplier,
      supplier_delivery_note: record.supplier_delivery_note, currency: record.currency, grand_total: record.grand_total,
      posting_date: "2026-12-01", warehouse: { kind: "single", name: record.warehouse },
    };
    if (path === `${purchaseReceipts}list_receipts`) return message({ rows: [{ ...summary, items: [line] }], next_offset: null });
    if (path === `${purchaseReceipts}receipt_detail`) {
      expect(request.postDataJSON()).toEqual({ name: draft.name });
      return message({ summary, items: [{ ...line, matches_query: false }],
        review: null, review_state: "unsupported", lot_review_available: true });
    }
    if (path === `${purchaseReceipts}lot_status`) {
      const input = request.postDataJSON();
      statusReads.push(input);
      expect(input).toEqual({ name: draft.name });
      return message(record);
    }
    if (path === `${purchaseReceipts}lot_options`) {
      lotReads += 1;
      return message({ item_code: item.item_code, stock_uom: item.stock_uom, has_more: false,
        lots: [...draft.lots.map((lot) => ({ name: lot.batch_no, expiry_date: lot.expiry_date })),
          { name: "LOT-MAY-30", expiry_date: "2030-05-01" }] });
    }
    if (path === `${batchMaster}lots`) return message({
      item: { name: item.name, has_batch_no: true, has_expiry_date: null, shelf_life_in_days: null,
        naming: "manual", can_create: false },
      rows: [], next_offset: null,
    });
    // Any unhandled POST counts against the no-implicit-write assertion.
    const input = request.method() === "POST" ? request.postDataJSON() : undefined;
    if (request.method() === "POST") writes.push({ path, input });
    if (path === `${purchaseReceipts}save_lot_draft`) {
      expect(input).toEqual({
        name: draft.name, version: draft.version, company: draft.company, supplier: draft.supplier,
        supplier_delivery_note: draft.supplier_delivery_note, item_code: draft.item_code,
        stock_uom: draft.stock_uom, warehouse: draft.warehouse, qty: 10, rate: draft.rate,
        lots: [{ batch_no: "LOT-MAR-30", qty: 7 }, { batch_no: "LOT-APR-30", qty: 3 }],
      });
      record = { ...draft, version: "draft-v2", lots: [
        { ...draft.lots[0]!, qty: 7 }, { ...draft.lots[1]!, qty: 3 },
      ] };
      return message(record);
    }
    return route.fulfill({ status: 404 });
  });
  return { writes, statusReads, lotReads: () => lotReads };
}

test("edits 6 + 4 to 7 + 3 on the same native draft, without an implicit write", async ({ context, page, baseURL }) => {
  const observed = await mockReceiptLots(context, baseURL);
  await page.goto(detail);
  await page.getByRole("button", { name: "Edit lots" }).click();
  const save = page.getByRole("button", { name: "Save draft", exact: true });
  await page.getByRole("button", { name: "Remove from receipt" }).last().click();
  await expect(page.getByText("6 of 10 Box assigned")).toBeVisible();
  await expect(page.getByText("4 Box still to assign")).toBeVisible();
  await expect(save).toBeDisabled();
  expect(observed.writes).toEqual([]);
  await page.getByRole("button", { name: "Undo" }).click();
  const quantities = page.getByRole("spinbutton", { name: "Assigned quantity (Box)" });
  await quantities.first().fill("7");
  await expect(save).toBeDisabled();
  await quantities.last().fill("3");
  expect(observed.writes).toEqual([]);
  await save.click();
  await expect(page.getByText("7 Box", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Back to receipts" }).click();
  await page.getByRole("link", { name: new RegExp(draft.name) }).click();
  await expect(page).toHaveURL(new RegExp(`\\?receipt=${draft.name}$`));
  await expect(page.getByText("7 Box", { exact: true })).toBeVisible();
  await expect(page.getByText("3 Box", { exact: true })).toBeVisible();
  expect(observed.statusReads.length).toBeGreaterThanOrEqual(2);
  expect(observed.writes.map(({ path }) => path)).toEqual([`${purchaseReceipts}save_lot_draft`]);
});

for (const gate of [true, false, undefined]) {
  test(`new lot editor requires explicit receipt authority (${String(gate)})`, async ({ context, page, baseURL }) => {
    const observed = await mockReceiptLots(context, baseURL, { gate });
    await page.goto(entry);
    await page.getByRole("searchbox", { name: "Item code or name" }).fill("GAUZE");
    await page.getByRole("button", { name: "Search", exact: true }).click();
    await page.getByRole("button", { name: /Fictional gauze/ }).click();
    await expect(page.getByLabel("Supplier", { exact: true })).toBeVisible();
    const editor = page.getByRole("heading", { name: "Lot assignments" });
    if (gate) {
      await expect(editor).toBeVisible();
      expect(observed.lotReads()).toBeGreaterThan(0);
      await expect(page.getByRole("button", { name: "Save draft for review" })).toBeDisabled();
    } else {
      await expect(page.getByText(/batch-tracked items aren’t supported/i)).toBeVisible();
      await expect(editor).toHaveCount(0);
      expect(observed.lotReads()).toBe(0);
    }
    expect(observed.writes).toEqual([]);
  });
}

test("opens Thai lot search with keyboard focus at phone width", async ({ context, page, baseURL }) => {
  const observed = await mockReceiptLots(context, baseURL, { locale: "th" });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(detail);
  await page.getByRole("button", { name: "แก้ไขล็อต" }).click();
  await page.getByRole("button", { name: "เพิ่มล็อต", exact: true }).press("Enter");
  await expect(page.getByRole("searchbox", { name: "ค้นหาด้วยรหัสล็อต" })).toBeFocused();
  await expect(page.getByRole("button", { name: /^LOT-MAY-30/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "สร้างล็อต", exact: true })).toHaveCount(0);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  expect(observed.writes).toEqual([]);
});

import { expect, test } from "@playwright/test";
import { ROUTES } from "../src/app/routes";

test.skip(process.env.VITE_CLINIC_NATIVE !== "1", "Requires native transport in Vite.");
const delivery = {
  company: "Fictional Clinic", supplier: "Fictional Supply", supplier_delivery_note: "DELIVERY-4",
  item_code: "GAUZE-BOX", stock_uom: "Box", warehouse: "Main stores", qty: 3, rate: 29.13,
};
const receipt = { ...delivery, name: "PR-FICTIONAL", version: "draft-v1", docstatus: 0, currency: "THB",
  rate: 29.13, net_total: 87.39, grand_total: 87.39, can_submit: true };

for (const [width, locale] of [[390, "th"], [834, "en"], [1440, "en"]] as const) {
  test(`review and post a direct receipt at ${width}px (${locale})`, async ({ page, context, baseURL }, info) => {
    const writes: string[] = [];
    const copy = (en: string, th: string) => locale === "en" ? en : th;
    await context.addInitScript((language) => localStorage.setItem("clinic.locale", language), locale);
    await context.route((url) => /^https?:/.test(url.protocol) && url.origin !== baseURL, (route) => route.abort());
    await context.route("**/api/**", async (route) => {
      const message = (value: unknown) => route.fulfill({ json: { message: value } });
      const request = route.request();
      const path = new URL(request.url()).pathname;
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
      if (path.endsWith("purchase_receipts.list_receipts")) return message({ rows: [], next_offset: null });
      if (request.method() === "POST") writes.push(path);
      if (path.endsWith("purchase_receipts.create_draft")) {
        expect(request.postDataJSON()).toEqual(delivery);
        return message(receipt);
      }
      if (path.endsWith("purchase_receipts.submit")) {
        expect(request.postDataJSON()).toEqual({ name: receipt.name, version: receipt.version });
        return message({ ...receipt, version: "posted-v2", docstatus: 1, can_submit: false });
      }
      return route.fulfill({ status: 404 });
    });
    await page.setViewportSize({ width, height: 900 });
    await page.goto(ROUTES.pharmacyReceive);
    await page.getByRole("link", { name: copy("New receipt", "สร้างใบรับสินค้า") }).click();
    const search = page.getByRole("searchbox", { name: copy("Item code or name", "รหัสหรือชื่อสินค้า") });
    await search.fill("GAUZE");
    await search.press("Enter");
    await page.getByRole("button", { name: /Fictional gauze.*GAUZE-BOX/ }).click();
    await page.getByLabel(copy("Supplier", "ผู้จำหน่าย"), { exact: true }).selectOption(delivery.supplier);
    await page.getByLabel(copy("Delivery reference", "เลขอ้างอิงการส่งสินค้า"), { exact: true }).fill(delivery.supplier_delivery_note);
    await page.getByLabel(copy("Warehouse", "คลัง"), { exact: true }).selectOption(delivery.warehouse);
    await page.getByLabel(copy("Quantity (Box)", "จำนวน (Box)"), { exact: true }).fill("3");
    const rate = page.getByLabel(copy("Purchase cost per Box (THB)", "ต้นทุนซื้อต่อ Box (THB)"), { exact: true });
    await expect(rate).toHaveValue("");
    await rate.fill("29.13");
    expect(writes).toEqual([]);
    await page.screenshot({ path: info.outputPath("receipt-entry.png"), animations: "disabled" });
    await page.getByRole("button", { name: copy("Save draft for review", "บันทึกฉบับร่างเพื่อตรวจทาน") }).click();
    const review = copy("Draft · Stock unchanged", "ร่าง · สต็อกยังไม่เปลี่ยน");
    await expect(page.getByRole("heading", { name: review })).toBeFocused();
    await expect(page.getByText("THB 29.13")).toBeVisible();
    await expect(page.getByText(copy("This draft hasn’t added stock.", "ฉบับร่างนี้ยังไม่ได้เพิ่มสินค้าเข้าคลัง"))).toBeVisible();
    expect(writes).toHaveLength(1);
    await page.screenshot({ path: info.outputPath("receipt-review.png"), animations: "disabled" });
    await page.getByRole("button", { name: copy("Post receipt", "ยืนยันรับสินค้าเข้าคลัง") }).click();
    const posted = page.getByRole("region", { name: copy("Receipt posted", "บันทึกรับสินค้าเข้าคลังแล้ว") });
    await expect(posted.getByText("PR-FICTIONAL")).toBeVisible();
    await expect(posted.getByText(delivery.warehouse)).toBeVisible();
    await expect(posted.getByText("3 Box")).toBeVisible();
    expect(writes).toHaveLength(2);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: info.outputPath("receipt-posted.png"), animations: "disabled" });
  });
}

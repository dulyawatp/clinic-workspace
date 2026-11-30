import { expect, test } from "@playwright/test";
import { ROUTES } from "../src/app/routes";

const en = ["Set up product", "Close", "Product code", "Product name", "Product group", "Stock unit",
  "Selling price per stock unit", "Make this product orderable as a medication", "Medication class",
  "Strength", "Strength unit", "Dosage form", "Create product", "THB per Box", "Product setup does not add stock.",
  "This product code already exists.", "Check catalog", "Catalog match:"];
const th = ["ตั้งค่าสินค้า", "ปิด", "รหัสสินค้า", "ชื่อสินค้า", "กลุ่มสินค้า", "หน่วยนับในคลัง",
  "ราคาขายต่อหน่วยนับในคลัง", "ให้สั่งสินค้านี้เป็นยาได้", "กลุ่มยา", "ความแรงของยา", "หน่วยความแรง",
  "รูปแบบยา", "สร้างสินค้า", "THB ต่อ Box", "การตั้งค่าสินค้าไม่เพิ่มยอดในคลัง", "มีรหัสสินค้านี้แล้ว",
  "ตรวจสอบรายการสินค้า", "รายการที่พบ:"];
test.skip(process.env.VITE_CLINIC_NATIVE !== "1", "Requires native transport in Vite.");

for (const [width, height] of [[390, 844], [834, 900], [1440, 900]]) {
  for (const locale of ["en", "th"] as const) {
    test(`product setup at ${width}px (${locale})`, async ({ page, context, baseURL }, info) => {
      const [action, close, code, name, group, unit, rate, toggle, medClass, strength, strengthUnit,
        form, create, perUnit, noStock, conflict, check, found] = locale === "en" ? en : th;
      let writes = 0;
      await context.addInitScript((language) => localStorage.setItem("clinic.locale", language), locale);
      await context.route((url) => /^https?:/.test(url.protocol) && url.origin !== baseURL, (route) => route.abort());
      await context.route("**/api/**", (route) => {
        const url = new URL(route.request().url());
        switch (url.pathname) {
          case "/api/method/clinic_ui.api.session.bootstrap":
            return route.fulfill({ json: { message: {
              mode: "live", sessionEpoch: "fictional-pha-epoch", csrfToken: "fictional-csrf",
              user: { id: "fictional-pha", displayName: "Fictional Pharmacy", roles: ["PHA"] },
              eligibleWorkspaces: ["PHA"], capabilities: {},
            } } });
          case "/api/method/clinic_ui.api.inventory.product_setup_options":
            return route.fulfill({ json: { message: {
              price_list: "Clinic Selling", currency: "THB", item_groups: ["Supplies"], uoms: ["Box", "mg"],
              medication_classes: ["Pain relief"], dosage_forms: ["Tablet"],
            } } });
          case "/api/method/clinic_ui.api.inventory.create_product":
            writes++;
            expect(route.request().postDataJSON()).toMatchObject({ rate: 85.125, uom: "Box", strength: 250, strength_uom: "mg" });
            return route.fulfill({ status: 409 });
          case "/api/resource/Item":
            return route.fulfill({ json: { data: url.searchParams.get("filters")?.includes("FICTIONAL-100")
              ? [{ item_code: "FICTIONAL-100", item_name: "Existing fictional product", stock_uom: "Box" }] : [] } });
          default: return route.fulfill({ status: 404 });
        }
      });
      await page.setViewportSize({ width, height });
      await page.goto(ROUTES.pharmacyItems);
      const trigger = page.getByRole("button", { name: action });
      await trigger.click();
      const dialog = page.getByRole("dialog", { name: action });
      await expect(dialog.getByRole("button", { name: close })).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(trigger).toBeFocused();
      await trigger.click();
      await expect(dialog.getByText(noStock, { exact: false })).toBeVisible();
      const field = (label: string) => dialog.getByLabel(label, { exact: true });
      await field(code).fill("FICTIONAL-100");
      await field(name).fill("Fictional Product");
      await field(group).selectOption("Supplies");
      await field(unit).selectOption("Box");
      await field(rate).fill("85.125");
      await expect(dialog.getByText(perUnit)).toBeVisible();
      const save = dialog.getByRole("button", { name: create, exact: true });
      await expect(save).toBeInViewport({ ratio: 1 });
      await page.screenshot({ path: info.outputPath("product-and-price.png"), animations: "disabled" });
      await dialog.getByRole("checkbox", { name: toggle }).check();
      await field(medClass).selectOption("Pain relief");
      await field(strength).fill("250");
      await field(strengthUnit).selectOption("mg");
      await field(form).selectOption("Tablet");
      expect(await dialog.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true);
      await expect(save).toBeInViewport({ ratio: 1 });
      await page.screenshot({ path: info.outputPath("medication.png"), animations: "disabled" });
      await save.click();
      const error = dialog.getByRole("alert");
      await expect(error).toHaveText(new RegExp(conflict));
      await expect(error).toBeFocused();
      await expect(save).toBeDisabled();
      await dialog.getByRole("button", { name: check }).click();
      const lookup = dialog.getByText(found, { exact: false });
      await expect(lookup).toBeFocused();
      await expect(lookup).toBeInViewport({ ratio: 1 });
      await page.screenshot({ path: info.outputPath("conflict.png"), animations: "disabled" });
      await page.keyboard.press("Escape");
      await expect(trigger).toBeFocused();
      await expect(page).toHaveURL(new URL(ROUTES.pharmacyItems, baseURL).href);
      expect(writes).toBe(1);
    });
  }
}

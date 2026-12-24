import { createRequire } from "node:module";
import { expect, test } from "@playwright/test";
import { ROUTES } from "../src/app/routes";

const labels = {
  en: {
    action: "Set up medication",
    close: "Close",
    code: "Product code",
    name: "Product name",
    group: "Product group",
    uom: "Stock unit",
    rate: "Selling price per stock unit",
    medicationClass: "Medication class",
    strength: "Strength",
    strengthUom: "Strength unit",
    dosage: "Dosage form",
    lots: "Track lot numbers",
    expiry: "Track expiry dates",
    shelfLife: "Shelf life (days)",
    submit: "Create medication",
  },
  th: {
    action: "ตั้งค่ายา",
    close: "ปิด",
    lots: "ติดตามหมายเลขล็อต",
    expiry: "ติดตามวันหมดอายุ",
    shelfLife: "อายุยา (วัน)",
    submit: "สร้างรายการยา",
  },
};
const require = createRequire(import.meta.url);
const catalogs: Record<string, Record<string, string>> = {
  en: require("../src/i18n/catalog/en.json"),
  th: require("../src/i18n/catalog/th.json"),
};

test.skip(
  process.env.VITE_CLINIC_NATIVE !== "1" ||
    process.env.CLINIC_E2E_NO_BACKEND !== "1",
  "Requires native transport and local-only mocked backend.",
);

for (const [width, height] of [
  [390, 844],
  [1440, 900],
]) {
  for (const locale of ["en", "th"] as const) {
    for (const scenario of [
      "ordinary",
      "lot",
      "expiry-zero",
      "expiry-cleared",
    ] as const) {
      test(`medication setup ${scenario} ${width}px ${locale}`, async ({
        page,
        context,
        baseURL,
      }, testInfo) => {
        const text = labels[locale];
        const copy = (key: string) => catalogs[locale][`productSetup.${key}`];
        const writes: unknown[] = [];
        const unexpected: string[] = [];
        await context.addInitScript(
          (language) => localStorage.setItem("clinic.locale", language),
          locale,
        );
        await context.route(
          (url) => /^https?:/.test(url.protocol) && url.origin !== baseURL,
          (route) => route.abort(),
        );
        await context.route("**/api/**", async (route) => {
          const request = route.request();
          const path = new URL(request.url()).pathname;
          const message = (value: unknown) =>
            route.fulfill({ json: { message: value } });
          switch (path) {
            case "/api/method/clinic_ui.api.session.bootstrap":
              return message({
                mode: "live",
                sessionEpoch: "fictional-pha-epoch",
                csrfToken: "fictional-csrf",
                user: {
                  id: "fictional-pha",
                  displayName: "Fictional Pharmacy",
                  roles: ["PHA"],
                },
                eligibleWorkspaces: ["PHA"],
                capabilities: {},
              });
            case "/api/method/clinic_ui.api.inventory.product_setup_options":
              return message({
                price_list: "Clinic selling",
                currency: "THB",
                item_groups: ["Medicines"],
                uoms: ["Tablet", "mg"],
                medication_classes: ["Synthetic class"],
                dosage_forms: ["Tablet"],
                batch_tracking_available: true,
                expiry_tracking_available: true,
              });
            case "/api/method/clinic_ui.api.inventory.stock_item_setup_options":
              return message({
                item_defaults: {
                  is_stock_item: true,
                  is_purchase_item: true,
                  is_sales_item: true,
                  has_batch_no: false,
                  has_expiry_date: false,
                  shelf_life_in_days: 0,
                },
                batch_tracking_available: true,
                can_create: true,
                item_groups: ["Medicines"],
                uoms: ["Tablet"],
              });
            case "/api/method/clinic_ui.api.inventory.create_product":
              writes.push(request.postDataJSON());
              return message({
                item_code: "RX-FICTIONAL",
                medication: "MED-FICTIONAL",
                item_price: "PRICE-FICTIONAL",
              });
            case "/api/method/clinic_ui.api.receipt_batch_master.lots":
              if (request.method() === "GET")
                return route.fulfill({ status: 403 });
              unexpected.push(`${request.method()} ${path}`);
              return route.fulfill({ status: 404 });
            case "/api/resource/Item":
              if (request.method() === "GET")
                return route.fulfill({ json: { data: [] } });
              unexpected.push(`${request.method()} ${path}`);
              return route.fulfill({ status: 404 });
            default:
              unexpected.push(`${request.method()} ${path}`);
              return route.fulfill({ status: 404 });
          }
        });
        await page.setViewportSize({ width, height });
        await page.goto(ROUTES.pharmacyItems);
        const trigger = page.getByRole("button", {
          name: text.action,
          exact: true,
        });
        await expect(trigger).toBeVisible();
        await trigger.focus();
        await page.keyboard.press("Enter");
        const dialog = page.getByRole("dialog", { name: text.action });
        await expect(
          dialog.getByRole("button", { name: text.close }),
        ).toBeFocused();
        await page.keyboard.press("Escape");
        await expect(trigger).toBeFocused();
        await page.keyboard.press("Enter");
        await expect(dialog).toBeVisible();
        const field = (name: string) =>
          dialog.getByLabel(copy(name), { exact: true });
        await field("code").fill("RX-FICTIONAL");
        await field("name").fill("Fictional medicine");
        await field("group").selectOption("Medicines");
        await field("uom").selectOption("Tablet");
        await field("rate").fill("32.5");
        await field("medication_class").selectOption("Synthetic class");
        await field("strength").fill("10");
        await field("strength_uom").selectOption("mg");
        await field("dosage_form").selectOption("Tablet");
        const lots = dialog.getByRole("checkbox", {
          name: text.lots,
          exact: true,
        });
        const expiry = dialog.getByRole("checkbox", {
          name: text.expiry,
          exact: true,
        });
        const shelfLife = dialog.getByRole("spinbutton", {
          name: text.shelfLife,
          exact: true,
        });
        await expect(lots).not.toBeChecked();
        if (await expiry.count()) await expect(expiry).toBeDisabled();
        if (await shelfLife.count()) await expect(shelfLife).toBeDisabled();
        if (scenario !== "ordinary") {
          await lots.check();
          await expect(expiry).not.toBeChecked();
        }
        if (scenario === "expiry-zero" || scenario === "expiry-cleared") {
          await expiry.check();
          await shelfLife.fill(scenario === "expiry-zero" ? "0" : "30");
        }
        if (scenario === "expiry-cleared") {
          await expiry.uncheck();
          if (await shelfLife.count()) await expect(shelfLife).toBeDisabled();
          await lots.uncheck();
          if (await expiry.count()) await expect(expiry).toBeDisabled();
          await lots.check();
          await expect(expiry).not.toBeChecked();
        }
        await dialog.locator(".pc-drawer__body").evaluate((element) => {
          element.scrollTop = element.scrollHeight;
        });
        await page.screenshot({ path: testInfo.outputPath("drawer.png") });
        expect(
          await page.evaluate(
            () =>
              document.documentElement.scrollWidth <=
              document.documentElement.clientWidth,
          ),
        ).toBe(true);
        expect(
          await dialog.evaluate(
            (element) => element.scrollWidth <= element.clientWidth,
          ),
        ).toBe(true);
        await dialog
          .getByRole("button", { name: text.submit, exact: true })
          .click();
        await expect(dialog.getByRole("status")).toBeFocused();
        const input = {
          code: "RX-FICTIONAL",
          name: "Fictional medicine",
          group: "Medicines",
          uom: "Tablet",
          price_list: "Clinic selling",
          rate: 32.5,
          is_medication: true,
          medication_class: "Synthetic class",
          strength: 10,
          strength_uom: "mg",
          dosage_form: "Tablet",
          ...(scenario !== "ordinary" ? { has_batch_no: true } : {}),
          ...(scenario === "expiry-zero"
            ? { has_expiry_date: true, shelf_life_in_days: 0 }
            : {}),
        };
        expect(writes).toEqual([input]);
        expect(unexpected).toEqual([]);
        await page.keyboard.press("Escape");
        await expect(trigger).toBeFocused();
      });
    }
  }
}

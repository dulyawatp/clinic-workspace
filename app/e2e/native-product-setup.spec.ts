import { expect, test } from "@playwright/test";
import { createRequire } from "node:module";
import { ROUTES } from "../src/app/routes";

const require = createRequire(import.meta.url);
const catalogs: Record<string, Record<string, string>> = {
  en: require("../src/i18n/catalog/en.json"),
  th: require("../src/i18n/catalog/th.json"),
};
const defaults = { is_stock_item: true, is_purchase_item: true, is_sales_item: true, has_batch_no: false,
  has_expiry_date: false, shelf_life_in_days: 0 };
test.skip(process.env.VITE_CLINIC_NATIVE !== "1" || process.env.CLINIC_E2E_NO_BACKEND !== "1",
  "Requires native transport and local-only mocked backend.");

for (const [width, height] of [[390, 844], [834, 900], [1440, 900]]) {
  for (const locale of ["en", "th"]) {
    test(`native Item setup at ${width}px (${locale})`, async ({ page, context, baseURL }) => {
      const copy = (key: string) => catalogs[locale][`stockItemSetup.${key}`];
      const price = (key: string) => catalogs[locale][`stockItemPrice.${key}`];
      const close = locale === "en" ? "Close" : "ปิด";
      let itemWrites = 0;
      const unexpected: string[] = [];
      await context.addInitScript((language) => localStorage.setItem("clinic.locale", language), locale);
      await context.route((url) => /^https?:/.test(url.protocol) && url.origin !== baseURL, (route) => route.abort());
      await context.route("**/api/**", (route) => {
        const request = route.request();
        const url = new URL(request.url());
        const message = (value: unknown) => route.fulfill({ json: { message: value } });
        switch (url.pathname) {
          case "/api/method/clinic_ui.api.session.bootstrap":
            return message({
              mode: "live", sessionEpoch: "fictional-pha-epoch", csrfToken: "fictional-csrf",
              user: { id: "fictional-pha", displayName: "Fictional Pharmacy", roles: ["PHA"] },
              eligibleWorkspaces: ["PHA"], capabilities: {},
            });
          case "/api/method/clinic_ui.api.inventory.stock_item_setup_options":
            expect(request.postDataJSON()).toEqual({ unified: true });
            return message({ item_defaults: defaults, batch_tracking_available: true,
              can_create: true, item_groups: ["Supplies"], uoms: ["Box"] });
          case "/api/method/clinic_ui.api.inventory.create_stock_item": {
            itemWrites++;
            const item = { code: "FICTIONAL-100", name: "Fictional Product", group: "Supplies", uom: "Box",
              ...defaults, is_purchase_item: false, has_batch_no: true, has_expiry_date: true, shelf_life_in_days: 30 };
            expect(request.postDataJSON()).toEqual(item);
            return message(item);
          }
          case "/api/method/clinic_ui.api.inventory.stock_item_price_options":
            expect(request.postDataJSON()).toEqual({ item_code: "FICTIONAL-100" });
            return message({ price_lists: [{ name: "Clinic Selling", currency: "THB" }], default_price_list: "Clinic Selling" });
          case "/api/method/clinic_ui.api.receipt_batch_master.lots":
            return route.fulfill({ status: 403 });
          case "/api/resource/Item":
            return route.fulfill({ json: { data: [] } });
          default:
            unexpected.push(url.pathname);
            return route.fulfill({ status: 404 });
        }
      });
      await page.setViewportSize({ width, height });
      await page.goto(ROUTES.pharmacyItems);
      const trigger = page.getByRole("button", { name: copy("action"), exact: true });
      await expect(trigger).toHaveCount(1);
      await trigger.click();
      const dialog = page.getByRole("dialog", { name: copy("action") });
      await expect(dialog.getByRole("button", { name: close })).toBeFocused();
      await page.keyboard.press("Escape");
      await expect(trigger).toBeFocused();
      await trigger.click();
      await expect(dialog.getByText(copy("scope"))).toBeVisible();
      const field = (label: string) => dialog.getByLabel(copy(label), { exact: true });
      await field("code").fill("FICTIONAL-100");
      await field("name").fill("Fictional Product");
      await dialog.getByRole("combobox", { name: copy("group"), exact: true }).selectOption("Supplies");
      await dialog.getByRole("combobox", { name: copy("uom"), exact: true }).selectOption("Box");
      await expect(field("maintainStock")).toBeChecked();
      await expect(field("sales")).toBeChecked();
      await field("purchase").uncheck();
      await expect(field("expiry")).toHaveCount(0);
      await field("batch").check();
      await field("expiry").check();
      await field("shelfLife").fill("30");
      const fits = () => dialog.evaluate((element) => element.scrollWidth <= element.clientWidth);
      expect(await fits()).toBe(true);
      await dialog.getByRole("button", { name: copy("create"), exact: true }).click();
      await expect(dialog.getByText(copy("verified").replace("{{code}}", "FICTIONAL-100"))).toBeFocused();
      await dialog.getByRole("button", { name: price("action") }).click();
      const list = dialog.getByRole("combobox", { name: price("priceList"), exact: true });
      await expect(list).toBeFocused();
      await expect(list).toHaveValue("Clinic Selling");
      expect(await fits()).toBe(true);
      await page.keyboard.press("Escape");
      await expect(trigger).toBeFocused();
      await expect(page).toHaveURL(new URL(ROUTES.pharmacyItems, baseURL).href);
      expect(itemWrites).toBe(1);
      expect(unexpected).toEqual([]);
    });
  }
}

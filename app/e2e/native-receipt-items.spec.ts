import { expect, test } from "@playwright/test";
import { ROUTES } from "../src/app/routes";

test.skip(process.env.VITE_CLINIC_NATIVE !== "1", "Requires native transport in Vite.");

for (const [width, language] of [[390, "th"], [834, "en"], [1440, "en"]] as const) {
  test(`native receipt item lookup without posting at ${width}px (${language})`, async ({ page, context, baseURL }, info) => {
    const writes: string[] = [];
    await context.addInitScript((locale) => localStorage.setItem("clinic.locale", locale), language);
    await context.route((url) => /^https?:/.test(url.protocol) && url.origin !== baseURL, (route) => route.abort());
    await context.route("**/api/**", (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path.endsWith("purchase_receipts.list_receipts"))
        return route.fulfill({ json: { message: { rows: [], next_offset: null } } });
      if (path.endsWith("purchase_receipts.options") && request.method() === "POST")
        return route.fulfill({ status: 503 });
      if (request.method() !== "GET") {
        writes.push(path);
        return route.fulfill({ status: 405 });
      }
      if (path.endsWith("session.bootstrap")) return route.fulfill({ json: { message: {
        mode: "live", sessionEpoch: "fictional-epoch", csrfToken: "fictional-csrf",
        user: { id: "fictional-PHA", displayName: "Fictional Pharmacy", roles: ["PHA"] },
        eligibleWorkspaces: ["PHA"], capabilities: {},
      } } });
      if (path === "/api/resource/Item") return route.fulfill({ json: { data: [{
        name: "FICTIONAL-ITEM", item_code: "GAUZE-10CM", item_name: "Fictional clinic gauze",
        stock_uom: "Box", disabled: 0, is_stock_item: 1, has_batch_no: 0,
      }] } });
      return route.fulfill({ status: 404 });
    });
    await page.setViewportSize({ width, height: 900 });
    await page.goto(ROUTES.pharmacyReceive);
    await page.getByRole("link", { name: language === "th" ? "สร้างใบรับสินค้า" : "New receipt" }).click();
    const search = page.getByRole("searchbox", { name: language === "th" ? "รหัสหรือชื่อสินค้า" : "Item code or name" });
    await search.fill("GAUZE-10");
    await search.press("Enter");
    const item = page.getByRole("button", { name: /Fictional clinic gauze.*GAUZE-10CM/ });
    await item.focus();
    await page.keyboard.press("Enter");
    const change = page.getByRole("button", { name: language === "th" ? "เปลี่ยนสินค้า" : "Change item" });
    const summary = page.getByRole("status", { name: language === "th" ? "สินค้าที่เลือก" : "Selected item" });
    await expect(change).toBeFocused();
    await expect(summary).toContainText(/Fictional clinic gauze.*GAUZE-10CM.*Box/);
    await expect(item).toHaveCount(0);
    await expect(search).toHaveCount(0);

    await page.keyboard.press("Enter");
    await expect(search).toBeFocused();
    await search.press("Enter");
    await expect(item).toBeVisible();
    await page.keyboard.press("Tab");
    await page.keyboard.press("Tab");
    await expect(item).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(change).toBeFocused();
    await expect(summary).toContainText("GAUZE-10CM");
    await expect(page.getByText(language === "th" ? /โหลดรายละเอียดใบรับสินค้าไม่ได้/ : /Receipt details couldn’t be loaded/)).toBeVisible();
    await expect(page.getByTestId("stock-write-form")).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    expect(writes).toEqual([]);
    await page.screenshot({ path: info.outputPath("receipt-item-selected.png"), animations: "disabled" });
  });
}

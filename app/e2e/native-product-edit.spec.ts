import { expect, test } from "@playwright/test";
import { ROUTES } from "../src/app/routes";

test.skip(process.env.VITE_CLINIC_NATIVE !== "1", "Requires native transport in Vite.");
for (const [width, locale] of [[390, "th"], [834, "en"], [1440, "en"]] as const) {
  test(`edit saved catalog item at ${width}px (${locale})`, async ({ page, context, baseURL }, info) => {
    const words = (en: string, th: string) => locale === "en" ? en : th;
    const code = "GAUZE-BOX";
    const writes: unknown[] = [];
    const priceId = "PRICE-SECOND";
    let linkedPrice = { id: priceId, version: "price-v1", price_list: "Clinic Selling", currency: "THB", uom: null,
      rate: 29.125, buying: false, selling: true, can_edit: true, valid_from: "2099-11-01", valid_upto: "2099-11-30",
      customer: "Clinic customer", supplier: null, batch_no: null, packing_unit: null };
    let item = { code, name: "Fictional gauze", version: "saved-v1", uom: "Box",
      group: "Supplies", can_edit_item: true, item_groups: ["Supplies", "Dressings"],
      prices_available: true, prices_has_more: true, next_price_cursor: "page-2",
      prices: [{ ...linkedPrice, id: "PRICE-FIRST", uom: "Box" }],
    };
    await context.addInitScript((language) => localStorage.setItem("clinic.locale", language), locale);
    await context.route((url) => /^https?:/.test(url.protocol) && url.origin !== baseURL, (route) => route.abort());
    await context.route("**/api/**", (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      const message = (value: unknown) => route.fulfill({ json: { message: value } });
      if (path.endsWith("session.bootstrap")) return message({
        mode: "live", sessionEpoch: "fictional-epoch", csrfToken: "fictional-csrf",
        user: { id: "fictional-PHA", displayName: "Fictional Pharmacy", roles: ["PHA"] },
        eligibleWorkspaces: ["PHA"], capabilities: {},
      });
      if (path === "/api/resource/Item") return route.fulfill({ json: { data: [{
        name: "native-document", item_code: code, stock_uom: item.uom, item_name: item.name,
        has_batch_no: 0, is_stock_item: 1, disabled: 0,
      }] } });
      if (path.endsWith("inventory.product_detail")) {
        const body = request.postDataJSON();
        expect(body).toEqual(body.price_cursor ? { code, price_cursor: "page-2" } : { code });
        expect(request.headers()["x-frappe-csrf-token"]).toBe("fictional-csrf");
        return message(body.price_cursor ? { ...item, prices_has_more: false, next_price_cursor: null, prices: [linkedPrice] } : item);
      }
      if (path.endsWith("inventory.update_product")) {
        const body = request.postDataJSON();
        writes.push(body);
        if (body.price_id) linkedPrice = { ...linkedPrice, version: "price-v2", rate: 31.25 };
        else item = { ...item, name: "Fictional dressing", group: "Dressings", version: "saved-v2" };
        return message(item);
      }
      return route.fulfill({ status: 405 });
    });
    await page.setViewportSize({ width, height: 900 });
    await page.goto(ROUTES.pharmacyItems);
    const action = words("Edit item", "แก้ไขสินค้า");
    const trigger = page.getByRole("button", { name: `${action} ${code}` });
    const badge = page.getByText(words("Enabled", "เปิดใช้งาน"), { exact: true });
    await expect(badge).toBeVisible();
    await badge.scrollIntoViewIfNeeded();
    await page.screenshot({ path: info.outputPath("stock-items-status.png"), animations: "disabled" });
    const extraWidth = await badge.evaluate((element) => {
      const label = document.createRange();
      label.selectNodeContents(element);
      const style = getComputedStyle(element);
      const horizontalChrome = [style.paddingLeft, style.paddingRight, style.borderLeftWidth, style.borderRightWidth]
        .reduce((total, value) => total + parseFloat(value), 0);
      return element.getBoundingClientRect().width - label.getBoundingClientRect().width - horizontalChrome;
    });
    expect(extraWidth, "Status pill width should fit its label and padding").toBeLessThanOrEqual(1);
    await trigger.focus();
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("dialog", { name: action });
    await expect(dialog.getByRole("button", { name: words("Close", "ปิด"), exact: true })).toBeFocused();
    const save = dialog.getByRole("button", { name: words("Save item details", "บันทึกรายละเอียดสินค้า") });
    const name = dialog.getByLabel(words("Product name", "ชื่อสินค้า"), { exact: true });
    await expect(name).toHaveValue("Fictional gauze");
    await expect(save).toBeDisabled();
    await name.fill("Fictional dressing");
    await dialog.getByRole("combobox", { name: words("Product group", "กลุ่มสินค้า") }).selectOption("Dressings");
    const rate = dialog.getByLabel(words("Rate", "ราคา"), { exact: true });
    await expect(rate).toHaveCount(0);
    await expect(save).toBeInViewport({ ratio: 1 });
    expect(await dialog.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true);
    await page.screenshot({ path: info.outputPath("catalog-item-edit.png"), animations: "disabled" });
    await save.click();
    const done = dialog.getByText(words("Item changes saved.", "บันทึกการเปลี่ยนแปลงสินค้าแล้ว"));
    await expect(done).toBeFocused();
    await dialog.getByRole("button", { name: words("Load more selling prices", "โหลดราคาขายเพิ่มเติม") }).click();
    const row = dialog.getByRole("button", { name: `${words("Open price", "เปิดรายการราคา")} ${priceId}` });
    await row.focus();
    await page.keyboard.press("Enter");
    await expect(dialog.getByRole("heading", { name: words("Item Price", "รายการราคาสินค้า") })).toBeFocused();
    await expect(save).toHaveCount(0);
    await expect(rate).toHaveValue("29.125");
    await expect(dialog.getByText(words("Future effective date", "วันที่เริ่มใช้ในอนาคต"))).toBeVisible();
    await expect(dialog.getByText("2099-11-01")).toBeVisible();
    await expect(dialog.getByText("2099-11-30")).toBeVisible();
    await expect(dialog.getByText("Clinic customer")).toBeVisible();
    await rate.fill("31.25");
    await page.screenshot({ path: info.outputPath("linked-item-price.png"), animations: "disabled" });
    await dialog.getByRole("button", { name: words("Save price", "บันทึกราคา"), exact: true }).click();
    await expect(dialog.getByText(words("Price saved.", "บันทึกราคาแล้ว"))).toBeFocused();
    await dialog.getByRole("button", { name: words("Back to item", "กลับไปที่สินค้า") }).click();
    await expect(row).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(trigger).toBeFocused();
    await expect(page.getByRole("row", { name: /Fictional dressing/ })).toBeVisible();
    await trigger.click();
    await expect(name).toHaveValue("Fictional dressing");
    expect(writes).toEqual([
      { code, version: "saved-v1", changes: { name: "Fictional dressing", group: "Dressings" } },
      { code, price_id: priceId, version: "price-v1", changes: { rate: 31.25 } },
    ]);
  });
}

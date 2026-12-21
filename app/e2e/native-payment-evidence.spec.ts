import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { ROUTES } from "../src/app/routes";

test.skip(process.env.VITE_CLINIC_NATIVE !== "1", "Requires native transport in Vite.");

const invoice = {
  name: "SI-SYNTHETIC", customer: "CUSTOMER-SYNTHETIC", company: "Fictional Clinic",
  posting_date: "2026-12-21", currency: "THB", total: 500, net_total: 500,
  discount_amount: 0, total_taxes_and_charges: 0, grand_total: 500, outstanding_amount: 500,
  docstatus: 1, status: "Unpaid", is_return: 0, taxes: [],
  items: [{ item_name: "Consultation", qty: 1, uom: "Nos", rate: 500, amount: 500, net_amount: 500 }],
};
const payment = "PE-SYNTHETIC";
const image = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64",
);
const photoImage = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAE0lEQVR4nGP8//8/AwMDEwMYAAAkBgMBXaJOiAAAAABJRU5ErkJggg==", "base64",
);

for (const [width, locale] of [[390, "th"], [1440, "en"]] as const) {
  test(`optional payment images ${locale} ${width}px`, async ({ page, context, baseURL }, info) => {
    const copy: Record<string, string> = JSON.parse(readFileSync(
      new URL(`../src/i18n/catalog/${locale}.json`, import.meta.url), "utf8",
    ));
    const writes: string[] = [];
    await context.addInitScript((language) => localStorage.setItem("clinic.locale", language), locale);
    await context.route((url) => /^https?:/.test(url.protocol) && url.origin !== baseURL, (route) => route.abort());
    await context.route("**/api/**", async (route) => {
      const req = route.request();
      const path = decodeURIComponent(new URL(req.url()).pathname);
      const message = (value: unknown) => route.fulfill({ json: { message: value } });
      if (req.method() !== "GET") writes.push(path.split(".").at(-1)!);
      if (path.endsWith("session.bootstrap")) return message({
        mode: "live", sessionEpoch: "fictional-epoch", csrfToken: "fictional-token",
        user: { id: "staff@example.test", displayName: "Fictional Cashier", roles: ["CAS"] },
        eligibleWorkspaces: ["CAS", "PHA"], capabilities: { "write.payment.receive": "enabled" },
        paymentSettlement: "full_balance_v1",
      });
      if (path === "/api/resource/Sales Invoice") return route.fulfill({ json: { data: [invoice] } });
      if (path === `/api/resource/Sales Invoice/${invoice.name}`) return route.fulfill({ json: { data: invoice } });
      if (path.endsWith("finance_write.receive_payment")) {
        expect(req.postDataJSON()).toEqual({
          invoice: invoice.name, mode_of_payment: "Cash", amount: 500,
          allocations: [{ invoice: invoice.name, amount: 500 }], operation_key: expect.any(String),
        });
        return message({ payment, invoice: invoice.name, outstanding: 0, status: "received" });
      }
      if (path === `/api/resource/Payment Entry/${payment}`) return route.fulfill({ json: { data: {
        name: payment, docstatus: 1, payment_type: "Receive", mode_of_payment: "Cash",
        party_type: "Customer", party: invoice.customer, company: invoice.company,
        paid_from_account_currency: "THB", paid_to_account_currency: "THB", paid_amount: 500,
        received_amount: 500, references: [{
          reference_doctype: "Sales Invoice", reference_name: invoice.name, allocated_amount: 500,
        }],
      } } });
      if (path.endsWith("payment_receipt.print_receipt")) {
        expect(req.headers()["x-clinic-workspace"]).toBe("CAS");
        expect(req.headers()["x-clinic-session-epoch"]).toBe("fictional-epoch");
        expect(new URL(req.url()).searchParams.get("payment")).toBe(payment);
        return route.fulfill({
          contentType: "text/html; charset=utf-8",
          body: `<h1>Payment receipt</h1><p>Payment: ${payment}</p><p>Invoice: ${invoice.name}</p>` +
            "<p>Date: 2026-12-21</p><p>Mode: Cash</p><p>Amount: 500 THB</p>",
        });
      }
      if (path.endsWith("payment_evidence.attach")) {
        expect(req.method()).toBe("POST");
        expect(req.headers()["x-clinic-workspace"]).toBe("CAS");
        expect(req.headers()["x-frappe-csrf-token"]).toBe("fictional-token");
        const body = req.postDataBuffer()!.toString("latin1");
        expect(body).toContain(payment);
        expect(body).toContain(invoice.name);
        const kind = writes.length === 2 ? "slip" : "photo";
        expect(body).toContain(`name="kind"\r\n\r\n${kind}`);
        expect(body).toContain((kind === "slip" ? image : photoImage).toString("latin1"));
        if (locale === "th" && kind === "slip") return route.abort();
        return message({ state: "attached", kind });
      }
      return message({ items: [] });
    });
    await page.setViewportSize({ width, height: 844 });
    await page.goto(ROUTES.payments);
    await page.getByRole("button", { name: copy["nativePayment.selectInvoice"].replace("{{id}}", invoice.name) }).click();
    const confirm = page.getByRole("button", { name: copy["nativePayment.confirm"] });
    await confirm.click();
    const receipt = page.getByRole("button", { name: copy["nativePayment.openReceipt"] });
    await expect(receipt).toBeVisible();
    expect(writes).toEqual(["receive_payment"]);
    const opened = context.waitForEvent("page");
    await receipt.click();
    const popup = await opened;
    await expect(popup.getByText(`Payment: ${payment}`, { exact: true })).toBeVisible();
    await popup.close();
    const choosing = page.waitForEvent("filechooser");
    await page.getByRole("button", { name: copy["paymentEvidence.slip.choose"] }).click();
    await (await choosing).setFiles({ name: "synthetic.png", mimeType: "image/png", buffer: image });
    expect(writes).toEqual(["receive_payment"]);
    const attach = page.getByRole("button", { name: copy["paymentEvidence.slip.attach"] });
    await attach.click();
    const result = locale === "th" ? "unconfirmed" : "attached";
    await expect(page.getByText(copy[`paymentEvidence.${result}`], { exact: true })).toBeVisible();
    expect(writes).toEqual(["receive_payment", "attach"]);
    await expect(attach).toBeDisabled();
    const photo = page.getByRole("button", { name: copy["paymentEvidence.photo.choose"] });
    await expect(photo).toBeEnabled();
    await page.screenshot({ path: info.outputPath("evidence.png"), animations: "disabled" });
    const photoDialog = page.waitForEvent("filechooser");
    await photo.click();
    await (await photoDialog).setFiles({ name: "payment.png", mimeType: "image/png", buffer: photoImage });
    expect(writes).toEqual(["receive_payment", "attach"]);
    await page.getByRole("button", { name: copy["paymentEvidence.photo.attach"] }).click();
    await expect(page.getByText(copy["paymentEvidence.attached"], { exact: true })).toHaveCount(locale === "th" ? 1 : 2);
    expect(writes).toEqual(["receive_payment", "attach", "attach"]);
    await expect(confirm).toBeDisabled();
    await expect(receipt).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  });
}

import { expect, test } from "@playwright/test";

test.skip(process.env.VITE_CLINIC_NATIVE !== "1", "Requires native transport.");
const today = "2026-12-22";
const revision = "a".repeat(64);
const finance = "/api/method/clinic_ui.api.manager_finance.";
const scope = { state: "ready", today, start: today, end: today, revision };
const totals = {
  invoiced: "2880.00", received: "2880.00", outstanding: "0.00",
  invoiced_count: 4, received_count: 4, outstanding_count: 0,
  channels: [{ mode: "Cash", count: 3, amount: "1560.00" }, { mode: "Credit Card", count: 1, amount: "1320.00" }],
  categories: [{ category: "consultation", count: 1, amount: "1080.00" }, { category: "medication", count: 3, amount: "1800.00" }],
};

for (const locale of ["en", "th"]) {
  for (const width of [390, 834, 1440]) {
    test(`${locale} ${width}px finance views through offline fixtures`, async ({ page, baseURL }, info) => {
      await page.setViewportSize({ width, height: 920 });
      await page.addInitScript((language) => localStorage.setItem("clinic.locale", language), locale);
      const text = (en: string, th: string) => locale === "th" ? th : en;
      let role = "MGR";
      let published = false;
      const unexpected: string[] = [];
      const posts: unknown[] = [];
      await page.route("**/*", async (route) => {
        const request = route.request();
        const url = new URL(request.url());
        const path = url.pathname;
        if (url.origin !== new URL(baseURL!).origin) return route.abort();
        if (!path.startsWith("/api/") && request.method() === "GET") return route.continue();
        if (path === "/api/method/clinic_ui.api.session.bootstrap" && request.method() === "GET") {
          return route.fulfill({ json: { message: {
            mode: "live", sessionEpoch: "fixture-epoch", user: { id: `fixture-${role}`, displayName: "Synthetic staff", roles: [role] },
            capabilities: {}, eligibleWorkspaces: [role], csrfToken: "fixture-csrf",
          } } });
        }
        if (path === `${finance}report` && request.method() === "GET" && role === "MGR") {
          return route.fulfill({ json: { message: {
            ...scope, currency: "THB", published_at: `${today}T16:38:00+07:00`, totals, days: [{ date: today, ...totals }],
          } } });
        }
        if (path === `${finance}preview` && request.method() === "GET" && role === "CAS") {
          return route.fulfill({ json: { message: { ...scope, state: published ? "ready" : "unpublished" } } });
        }
        if (path === `${finance}publish` && request.method() === "POST" && role === "CAS") {
          posts.push(request.postDataJSON());
          published = true;
          return route.fulfill({ json: { message: scope } });
        }
        if (path === "/api/method/clinic_ui.api.manager_appointments.report" && request.method() === "GET") {
          return route.fulfill({ json: { message: {
            start: "2026-12-21", end: "2026-12-27", total: 0, rows: [], offset: 0, limit: 25,
            filtered_total: 0, status_counts: [],
          } } });
        }
        if (path === "/api/method/clinic_ui.api.cashier_appointment_billing.queue" && request.method() === "GET") {
          return route.fulfill({ json: { message: { rows: [], next_offset: null } } });
        }
        unexpected.push(`${request.method()} ${path}`);
        return route.abort();
      });

      await page.goto("/clinic/management");
      const region = page.getByRole("region", { name: text("Clinic finances", "การเงินคลินิก") });
      const received = region.getByRole("link", { name: new RegExp(`^${text("Received", "ยอดรับเงิน")}.*2,880.00`) });
      await expect(received).toBeVisible();
      await expect(region.getByRole("link", { name: new RegExp(`^${text("Invoiced", "ยอดตามใบแจ้งหนี้")}.*2,880.00`) })).toBeVisible();
      await expect(region.getByRole("link", { name: new RegExp(`^${text("Credit card", "บัตรเครดิต")}.*1,320.00`) })).toBeVisible();
      await expect(region.getByRole("link", { name: new RegExp(`^${text("Outstanding", "ยอดค้างชำระ")}.*0.00`) })).toBeVisible();
      const plotted = await region.locator(".pc-finance__bar > span").evaluateAll((marks) =>
        marks.map((mark) => mark.getBoundingClientRect().width));
      expect(plotted).toHaveLength(2);
      expect(plotted[0]).toBeGreaterThan(0);
      expect(Math.abs(plotted[0] - plotted[1])).toBeLessThan(0.5);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: info.outputPath("overview.png"), fullPage: true, animations: "disabled" });
      await received.focus();
      await page.keyboard.press("Enter");
      await expect(region.getByRole("heading", { name: text("Received", "ยอดรับเงิน"), exact: true })).toBeFocused();
      await region.getByRole("link", { name: new RegExp(`^${text("Cash", "เงินสด")}.*1,560.00`) }).click();
      await expect(region.getByRole("heading", { name: text("Cash", "เงินสด"), exact: true })).toBeFocused();
      await region.getByRole("link", { name: "22/12/2026" }).click();
      await expect(region.getByRole("heading", { name: "22/12/2026" })).toBeFocused();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: info.outputPath("payment-detail.png"), fullPage: true, animations: "disabled" });
      await page.evaluate(() => history.go(-3));
      await expect(received).toBeFocused();

      role = "CAS";
      await page.goto("/clinic/cashier");
      const publish = page.getByRole("button", { name: text("Refresh published totals", "อัปเดตยอดที่เผยแพร่") });
      await expect(publish).toBeVisible();
      expect(posts).toEqual([]);
      await publish.click();
      await expect(page.getByText(text("This period is published.", "เผยแพร่ยอดสำหรับช่วงนี้แล้ว"))).toBeVisible();
      expect(posts).toEqual([{ start: today, end: today, revision }]);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: info.outputPath("cashier.png"), fullPage: true, animations: "disabled" });
      expect(unexpected).toEqual([]);
    });
  }
}

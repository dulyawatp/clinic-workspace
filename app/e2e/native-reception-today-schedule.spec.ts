import { expect, test } from "@playwright/test";

test.skip(process.env.VITE_CLINIC_NATIVE !== "1", "Requires native transport.");

const day = "2026-12-04";
const entries = [
  { appointment_id: "SYN-D", appointment_time: "09:15:30", patient_display_name: "Delta Synthetic" },
  { appointment_id: "SYN-C", appointment_time: "09:15:00", patient_display_name: "Charlie Synthetic" },
  { appointment_id: "SYN-B", appointment_time: "09:15", patient_display_name: "Bravo Synthetic" },
  { appointment_id: "SYN-A", appointment_time: "09:05", patient_display_name: "Alpha Synthetic" },
].map((entry, index) => ({
  ...entry,
  appointment_date: day,
  status: "Scheduled",
  patient_number: `TEST-2026-00${index + 1}`,
}));
const session = {
  mode: "live",
  sessionEpoch: "synthetic-epoch",
  user: { id: "synthetic-rec", displayName: "Synthetic Reception", roles: ["REC"] },
  capabilities: { "read.appointment": "read_only", "write.patient.create": "disabled" },
  csrfToken: "synthetic-csrf",
};

for (const { locale, width, height } of [
  { locale: "en", width: 1280, height: 800 },
  { locale: "th", width: 390, height: 844 },
] as const) {
  test.describe(`${locale} ${width}px`, () => {
    test.use({ viewport: { width, height }, timezoneId: "Pacific/Honolulu" });

    test("renders the authorized day and opens same-time entries by keyboard", async ({ page, baseURL }) => {
      const unexpected: string[] = [];
      let detailReads = 0;
      await page.addInitScript((language) => {
        localStorage.setItem("clinic.locale", language);
      }, locale);
      // The browser's local day is December 3; the projection is December 4.
      await page.clock.setFixedTime(new Date("2026-12-04T01:00:00Z"));
      await page.route("**/*", async (route) => {
        const request = route.request();
        const url = new URL(request.url());
        if (url.origin !== new URL(baseURL!).origin || request.method() !== "GET") {
          unexpected.push(`${request.method()} ${url.origin}${url.pathname}`);
          await route.abort();
          return;
        }
        if (!url.pathname.startsWith("/api/")) {
          await route.continue();
          return;
        }
        if (url.pathname === "/api/method/clinic_ui.api.session.bootstrap" && !url.search) {
          await route.fulfill({ json: { message: session } });
        } else if (url.pathname === "/api/method/clinic_ui.api.appointments.synthetic_appointments" && url.search === "?projection=reception_queue") {
          await route.fulfill({ json: { message: { projection: "reception_queue", clinic_date: day, items: entries } } });
        } else if (
          url.pathname === "/api/method/clinic_ui.api.appointments.view" &&
          url.searchParams.get("workspace_appointment_id") === "SYN-B" &&
          url.searchParams.get("include_encounter_policy") === "1" &&
          [...url.searchParams.keys()].length === 2 &&
          request.headers()["x-clinic-workspace"] === "REC" &&
          request.headers()["x-clinic-session-epoch"] === session.sessionEpoch
        ) {
          detailReads += 1;
          await route.fulfill({ json: { message: {
            appointment_id: "SYN-B", patient_number: "TEST-2026-003",
            patient_display_name: "Bravo Synthetic",
            appointment_date: day, appointment_time: "09:15", status: "Scheduled",
            modified: "2026-12-04 09:00:00",
            can_checkin: false, can_reschedule: false,
          } } });
        } else if (
          url.pathname === "/api/method/clinic_ui.api.reception_checkin.eligibility" &&
          url.searchParams.get("appointment_id") === "SYN-B" &&
          url.searchParams.get("base_modified") === "2026-12-04 09:00:00" &&
          [...url.searchParams.keys()].length === 2 &&
          request.headers()["x-clinic-workspace"] === "REC" &&
          request.headers()["x-clinic-session-epoch"] === session.sessionEpoch
        ) {
          await route.fulfill({ json: { message: { eligible: false } } });
        } else {
          unexpected.push(`${request.method()} ${url.pathname}${url.search}`);
          await route.abort();
        }
      });
      await page.goto("/clinic/reception");
      const arrivals = page.getByRole("heading", { name: locale === "en" ? "Today’s arrivals" : "คิววันนี้", exact: true });
      const schedule = page.getByRole("heading", { name: locale === "en" ? "Today’s schedule" : "ตารางนัดวันนี้", exact: true });
      await expect(arrivals).toBeVisible();
      await expect(schedule).toBeVisible();
      await expect(page.getByRole("link", { name: locale === "en" ? "Open full queue" : "เปิดคิวทั้งหมด" })).toHaveAttribute("href", "/clinic/reception/queue");
      await expect(page.getByRole("link", { name: locale === "en" ? "All appointments" : "นัดหมายทั้งหมด" })).toBeVisible();
      await expect(page.getByText(day)).toBeVisible();
      const region = page.getByRole("region", { name: locale === "en" ? "Today’s schedule" : "ตารางนัดวันนี้" });
      const items = ["Alpha Synthetic", "Bravo Synthetic", "Charlie Synthetic", "Delta Synthetic"];
      for (const item of items) await expect(region.getByText(item)).toBeVisible();
      const links = items.map((item) => region.getByRole("link", { name: new RegExp(item) }));
      const positions = await Promise.all(links.map((link) => link.evaluate((element) => {
        const rect = element.getBoundingClientRect();
        return { top: rect.top, left: rect.left, right: rect.right };
      })));
      expect(positions.map((position) => position.top)).toEqual([...positions.map((position) => position.top)].sort((a, b) => a - b));
      expect(positions.every((position) => position.left >= 0 && position.right <= width)).toBe(true);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
      const headingBoxes = await Promise.all([arrivals.boundingBox(), schedule.boundingBox()]);
      expect(headingBoxes[0]!.y + headingBoxes[0]!.height).toBeLessThan(headingBoxes[1]!.y);
      if (locale === "en") {
        await expect(page.locator(".reception-schedule-hour-tick").first()).toBeInViewport();
        await expect(arrivals).toBeInViewport();
      }
      await expect(region.getByText("09:05", { exact: false }).first()).toBeVisible();
      await expect(region.getByText("09:15:30", { exact: false }).first()).toBeVisible();
      await expect(region.locator("time").filter({ hasText: /^09:15$/ })).toHaveCount(1);
      await expect(page.getByRole("button", { name: /add patient|เพิ่มผู้ป่วย/i })).toHaveCount(0);
      await expect(page.getByRole("link", { name: /add patient|เพิ่มผู้ป่วย/i })).toHaveCount(0);
      await expect(region.getByText(/duration|provider|ระยะเวลา|ผู้ให้บริการ/i)).toHaveCount(0);

      await links[0].focus();
      await page.keyboard.press("Tab");
      await expect(links[1]).toBeFocused();
      await page.keyboard.press("Tab");
      await expect(links[2]).toBeFocused();
      await page.keyboard.press("Shift+Tab");
      await expect(links[1]).toBeFocused();
      await page.keyboard.press("Enter");
      await expect(page).toHaveURL(/\/clinic\/appointments\/SYN-B$/);
      const detail = page.locator("main section.appointment-card");
      await expect(detail.getByRole("heading", { name: locale === "en" ? "Appointment detail" : "รายละเอียดนัดหมาย" })).toBeVisible();
      const fields = detail.locator("dl");
      await expect(fields.getByText("Bravo Synthetic", { exact: true })).toBeVisible();
      await expect(fields.getByText("SYN-B", { exact: true })).toBeVisible();
      await expect(fields.getByText("09:15", { exact: true })).toBeVisible();
      await expect(fields.getByText(day, { exact: true })).toBeVisible();
      expect(detailReads).toBeGreaterThan(0);
      await expect(page.getByRole("button", { name: /check.in|reschedule|รับเข้าตรวจ|เลื่อนนัด/i })).toHaveCount(0);
      expect(unexpected).toEqual([]);
    });
  });
}

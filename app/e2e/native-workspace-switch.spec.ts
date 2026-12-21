import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { ROUTES } from "../src/app/routes";

test.skip(process.env.VITE_CLINIC_NATIVE !== "1", "Requires native transport in Vite.");

test("doctor opens only the freshly authorized prescription in Pharmacy", async ({ context, page, baseURL }, info) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const appointment = "FICTIONAL-VISIT";
  const encounter = "FICTIONAL-ENCOUNTER";
  const patient = "FICTIONAL-PATIENT";
  const changedAt = "2026-12-21 09:30:00.000001";
  const identity = { appointment_number: appointment, request: "FICTIONAL-MR", version: changedAt };
  const medication = "Fictional medication";
  const item = "FICTIONAL-ITEM";
  const empty = { state: "available", complete: true, items: [] };
  const reviews: unknown[] = [];
  const unexpected: string[] = [];
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await context.addInitScript(() => localStorage.setItem("clinic.locale", "en"));
  await context.route((url) => /^https?:/.test(url.protocol) && url.origin !== baseURL, (route) => route.abort());
  await context.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const method = url.pathname.split(".").at(-1);
    const message = (value: unknown) => route.fulfill({ json: { message: value } });
    switch (method) {
      case "bootstrap":
        return message({
          mode: "live", sessionEpoch: "fictional-session", csrfToken: "fictional-token",
          user: { id: "staff@example.test", displayName: "Fictional Staff", roles: [url.searchParams.get("workspace") ?? "DOC"] },
          eligibleWorkspaces: ["DOC", "PHA"], capabilities: { "read.patient": "enabled", "read.appointment": "read_only" },
        });
      case "view":
        return message({
          workspace_patient_id: patient, appointment_id: appointment, native_appointment_id: appointment,
          appointment_date: "2026-12-21", appointment_time: "09:30:00", status: "Closed", modified: changedAt,
          can_reschedule: false, can_checkin: false, is_fixture: false,
        });
      case "open_for_appointment":
        return message({
          context: { appointment, patient, practitioner: "FICTIONAL-DOCTOR", status: "Closed" },
          encounter: { id: encounter, modified: changedAt, docstatus: 1, symptoms: [], diagnoses: [] },
          notes: { state: "available", items: [], next_offset: null }, procedures: empty, can_issue: false,
          medications: { ...empty, items: [{
            id: "FICTIONAL-ROW", medication, drug_code: item, medication_request: identity.request,
            supported: false, dosage: "Daily", period: "1 Day", dosage_form: "Tablet",
            details: { comment: null, interval: null, interval_uom: null, strength: null, strength_uom: null,
              dosage_by_interval: false, number_of_repeats_allowed: null, intent: null, priority: null, update_schedule: 1 },
          }] },
        });
      case "review_release":
        return message({ ...identity, state: "ready", medication, item_code: item, recipients: ["staff@example.test"] });
      case "release_status":
        return message({ ...identity, state: "access_present" });
      case "review_authorization":
        return message({ ...identity, state: "recorded" });
      case "review_order":
        reviews.push([request.headers()["x-clinic-workspace"], request.postDataJSON()]);
        return message({
          request: identity.request, version: identity.version, company: "Fictional Clinic", medication, item_code: item,
          patient, patient_name: "Fictional Recipient", quantity: 1, stock_uom: "Nos", dosage: "Daily",
          dosage_form: "Tablet", period: "1 Day", comment: null,
        });
      default:
        if (request.method() !== "GET" && !["read_pair", "capture_options"].includes(method ?? ""))
          unexpected.push(url.pathname);
        return route.fulfill({ status: 404 });
    }
  });
  await page.goto(ROUTES.linkedVisit(appointment, encounter));
  await page.getByRole("button", { name: `Review pharmacy access: ${identity.request}` }).click();
  await page.getByRole("button", { name: "Check current access" }).click();
  await page.getByRole("button", { name: "Review dispensing authorization" }).click();
  await page.getByRole("button", { name: `Open in Pharmacy: ${identity.request}`, exact: true }).click();
  await expect(page).toHaveURL(`${baseURL}${ROUTES.pharmacy}`);
  await expect(page.getByText("Fictional Recipient", { exact: true })).toBeVisible();
  await page.screenshot({ path: info.outputPath("target-order.png"), animations: "disabled" });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  expect(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage, history.state]))).not.toContain(identity.request);
  expect(reviews).toEqual([["PHA", { request: identity.request, version: identity.version }]]);
  expect(unexpected).toEqual([]);
  await page.reload();
  await expect(page.getByRole("button", { name: "Account" })).toBeVisible();
  await expect(page.getByText("Fictional Recipient", { exact: true })).toHaveCount(0);
  expect(reviews).toHaveLength(1);
  expect(errors).toEqual([]);
});

for (const [width, height, locale] of [[390, 660, "th"], [390, 320, "en"], [1440, 900, "en"]] as const) {
  test(`direct pharmacy and cashier navigation ${width}x${height} (${locale})`, async ({ context, page, baseURL }, info) => {
    const labels: Record<string, string> = JSON.parse(readFileSync(
      new URL(`../src/i18n/catalog/${locale}.json`, import.meta.url), "utf8",
    ));
    const switches: string[] = [];
    const writes: string[] = [];
    await context.addInitScript((language) => localStorage.setItem("clinic.locale", language), locale);
    await context.route((url) => /^https?:/.test(url.protocol) && url.origin !== baseURL, (route) => route.abort());
    await context.route("**/api/**", async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (request.method() !== "GET") writes.push(url.pathname);
      if (url.pathname.endsWith("session.bootstrap")) {
        const role = url.searchParams.get("workspace");
        if (role) switches.push(role);
        return route.fulfill({ json: { message: {
          mode: "live", sessionEpoch: "fictional-session", csrfToken: "fictional-token",
          user: { id: "fictional-staff", displayName: "Fictional Staff", roles: [role ?? "PHA"] },
          eligibleWorkspaces: ["PHA", "CAS", "DOC", "REC", "ADM"], capabilities: {},
        } } });
      }
      return route.fulfill({ json: { message: { items: [] } } });
    });
    await page.setViewportSize({ width, height });
    await page.goto(ROUTES.pharmacy);
    if (height === 320) {
      const account = page.getByRole("button", { name: labels["shell.profileMenu"] });
      await account.click();
      const profile = page.locator(".workspace-profile").getByRole("link", { name: labels["nav.profile"] });
      await profile.focus();
      await profile.click({ trial: true });
      await page.keyboard.press("Escape");
      await expect(account).toBeFocused();
    }
    for (const [role, path] of [["cas", ROUTES.cashier], ["pha", ROUTES.pharmacy]]) {
      await page.getByRole("button", { name: labels["shell.profileMenu"] }).click();
      const choice = page.getByRole("button", { name: labels[`role.${role}.short`] });
      await expect(choice).toBeVisible();
      await expect(page.getByRole("button", { name: labels["role.mgr.short"] })).toHaveCount(0);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: info.outputPath(`to-${role}.png`), animations: "disabled" });
      await choice.click();
      await expect(page).toHaveURL(`${baseURL}${path}`);
    }
    expect(switches).toEqual(["CAS", "PHA"]);
    expect(writes).toEqual([]);
  });
}

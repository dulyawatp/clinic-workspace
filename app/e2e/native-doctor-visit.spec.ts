import { expect, test } from "@playwright/test";
import { ROUTES } from "../src/app/routes";

const appointment = "FICTIONAL-SKIN-VISIT";
const encounter = "FICTIONAL-SKIN-ENCOUNTER";
const visit = ROUTES.linkedVisit(appointment, encounter);
const empty = { state: "available", complete: true, items: [] };
const changedAt = "2026-11-20 09:30:00.000001";
const consultation = "Fictional Skin Consultation";
const comparisonImage = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64",
);
const photoReads = [
  "/api/method/clinic_photos.api.visit_photos.read_pair",
  "/api/method/clinic_photos.api.visit_photos.read_image",
  "/api/method/clinic_photos.api.visit_options.capture_options",
];

test.skip(process.env.VITE_CLINIC_NATIVE !== "1", "Requires native transport in Vite.");

for (const [width, height] of [[1440, 900], [1024, 900], [390, 844]] as const) {
  test(`fictional Doctor encounter and charges at ${width}px`, async ({ page, context, baseURL }, info) => {
    const calls: string[] = [];
    await context.addInitScript(() => localStorage.setItem("clinic.locale", "en"));
    await context.route((url) => /^https?:/.test(url.protocol) && url.origin !== baseURL, (route) => route.abort());
    await context.route("**/api/**", (route) => {
      const request = route.request();
      const url = new URL(request.url());
      calls.push(`${request.method()} ${url.pathname}`);
      if (request.method() === "POST" && photoReads.includes(url.pathname)) {
        if (url.pathname === photoReads[0]) {
          return route.fulfill({ json: { message: { appointment, drawings_enabled: true,
            before: { photo: "FICTIONAL-PEARL-BEFORE", body_area: "Cheek", viewpoint: "Front" }, after: null,
          } } });
        }
        if (url.pathname === photoReads[1]) return route.fulfill({ contentType: "image/png", body: comparisonImage });
        return route.fulfill({ json: { message: { has_active_consent: true,
          can_grant: false, can_revoke: true, can_capture_before: false, can_capture_after: true,
        } } });
      }
      if (request.method() !== "GET") return route.fulfill({ status: 405 });
      const method = url.pathname.replace("/api/method/clinic_ui.api.", "");
      switch (method) {
        case "session.bootstrap":
          return route.fulfill({ json: { message: {
            mode: "live", sessionEpoch: "fictional-skin-epoch",
            user: { id: "fictional-doctor", displayName: "Fictional Doctor", roles: ["DOC"] },
            eligibleWorkspaces: ["DOC"], capabilities: { "read.patient": "enabled", "read.appointment": "read_only" },
            csrfToken: "fictional-token",
          } } });
        case "appointments.view":
          return route.fulfill({ json: { message: {
            workspace_patient_id: "FICTIONAL-SKIN-PATIENT", appointment_id: appointment, native_appointment_id: appointment,
            appointment_date: "2026-11-20", appointment_time: "09:30:00", status: "Checked In", modified: changedAt,
            can_reschedule: false, can_checkin: false, is_fixture: false,
          } } });
        case "encounters.open_for_appointment":
          return route.fulfill({ json: { message: {
            context: { appointment, patient: "FICTIONAL-SKIN-PATIENT", practitioner: "FICTIONAL-DOCTOR", status: "Closed" },
            encounter: { id: encounter, modified: changedAt, docstatus: 0, symptoms: [], diagnoses: [] },
            notes: { state: "available", items: [], next_offset: null },
            medications: empty,
            procedures: { ...empty, items: [{ id: "FICTIONAL-PEARL-ROW", procedure: "Fictional Pearl Facial", issued: false }] },
            can_issue: true,
          } } });
        case "lab_reports.list_for_encounter":
          return route.fulfill({ json: { message: { items: [{
            id: "FICTIONAL-SKIN-LAB", name: "Fictional skin screening.pdf", sizeBytes: 1200,
            uploadedBy: "fictional-doctor", uploadedAt: changedAt,
            downloadUrl: "/private/files/Fictional%20skin%20screening.pdf?fid=FICTIONAL-SKIN-LAB",
          }], nextOffset: null } } });
        case "encounters.open_billing_for_appointment":
          return route.fulfill({ json: { message: { appointment } } });
        case "encounters.billing_preview_for_appointment":
          return route.fulfill({ json: { message: {
            appointment, date: "2026-11-20", status: "Checked In", state: "billable",
            service: consultation, amount: 1800, currency: "THB",
          } } });
        case "encounters.charge_detail_for_appointment":
          return route.fulfill({ json: { message: {
            appointment, encounter,
            medications: empty,
            procedures: { ...empty, items: [{ id: "FICTIONAL-PEARL-ROW", procedure: "Fictional Pearl Facial", state: "unpriced" }] },
            posted_details: { state: "unavailable" },
          } } });
        default:
          return route.fulfill({ status: 404 });
      }
    });

    await page.setViewportSize({ width, height });
    await page.goto(visit);
    await expect(page.getByRole("heading", { name: "Assessment" })).toBeVisible();
    const actionbar = page.locator(".linked-visit-actionbar");
    await expect(actionbar).toBeInViewport({ ratio: 1 });
    if (width < 768) {
      const bottomNav = await page.locator(".shell-nav--bottom").boundingBox();
      const bar = await actionbar.boundingBox();
      expect(bar!.y + bar!.height).toBeLessThanOrEqual(bottomNav!.y);
    }
    const photos = page.getByRole("region", { name: "Same-visit photos" });
    const labs = page.getByRole("region", { name: "Lab Results" });
    const labReport = labs.getByText("Fictional skin screening.pdf", { exact: true });
    await expect(labReport).toBeVisible();
    const photoDisclosure = photos.getByText("View visit photos", { exact: true });
    await expect(photoDisclosure).toBeVisible();
    await page.evaluate(() => document.fonts.ready);
    const documentTop = (name: string) => page.getByRole("heading", { name, exact: true })
      .evaluate((heading) => heading.getBoundingClientRect().top + window.scrollY);
    const clinicalPositions = async () => ({
      assessment: await documentTop("Assessment"),
      note: await documentTop("Clinical Note"),
      plan: await documentTop("Treatment Plan"),
      medications: await documentTop("Medications"),
      procedures: await documentTop("Procedures"),
    });
    const closedPositions = await clinicalPositions();
    expect(calls.filter((call) => photoReads.some((path) => call.endsWith(path)))).toEqual([]);
    await photoDisclosure.click();
    await expect(page.getByRole("button", { name: "View Before photo" })).toBeVisible();
    await expect(page.getByLabel("After photo file")).toBeVisible();
    await expect(labReport).toBeVisible();
    const openPositions = await clinicalPositions();
    if (width === 1440) console.log(`Clinical document tops at ${width}px: ${JSON.stringify({ closedPositions, openPositions })}`);
    expect(openPositions).toEqual(closedPositions);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    const photosBox = (await photos.boundingBox())!;
    const labsBox = (await labs.boundingBox())!;
    const planBox = (await page.getByRole("region", { name: "Treatment Plan" }).boundingBox())!;
    expect(labsBox.x).toBe(photosBox.x);
    expect(labsBox.y).toBeGreaterThan(photosBox.y + photosBox.height);
    if (width === 1440) expect(photosBox.x).toBeGreaterThan(planBox.x + planBox.width);
    else {
      expect(photosBox.x).toBe(planBox.x);
      expect(photosBox.y).toBeGreaterThan(planBox.y + planBox.height);
    }
    await page.screenshot({ path: info.outputPath("expanded-photos.png"), fullPage: true });
    await photoDisclosure.click();
    await expect(page.getByRole("img", { name: "Before photo" })).toHaveCount(0);
    const review = page.getByRole("button", { name: "Review & submit" });
    await review.click();
    const confirmation = page.getByRole("group", { name: "Review & submit" });
    await expect(confirmation).toBeFocused();
    await expect(confirmation.getByText("Fictional Pearl Facial")).toBeVisible();
    await expect(confirmation.getByRole("button", { name: "Confirm submission" })).toBeVisible();
    await confirmation.getByRole("button", { name: "Back" }).click();
    await expect(review).toBeFocused();

    await page.getByRole("link", { name: "Assessment" }).click();
    const note = page.getByRole("textbox", { name: "Visit narrative" });
    await note.fill("Fictional note: reviewed gentle aftercare after the skin consultation.");
    await page.getByRole("link", { name: "Treatment Plan" }).click();
    await expect(page.getByRole("heading", { name: "Treatment Plan" })).toBeFocused();
    await page.getByRole("link", { name: "Assessment" }).click();
    await expect(note).toHaveValue(/reviewed gentle aftercare/);
    await expect(review).toBeDisabled();
    expect(calls.filter((call) => /billing|charge_detail/.test(call))).toEqual([]);
    await page.evaluate(() => scrollTo(0, 0));
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.screenshot({ path: info.outputPath("encounter.png"), fullPage: true });

    const openCharges = context.waitForEvent("page");
    await page.getByRole("link", { name: "Visit Charges (opens in a new tab)" }).click();
    const charges = await openCharges;
    await charges.setViewportSize({ width, height });
    await expect(charges.getByRole("heading", { name: "Visit Charges" })).toBeVisible();
    await expect(charges.getByText(consultation)).toBeVisible();
    await expect(charges.getByText(/THB\s+1,800\.00/)).toBeVisible();
    await expect(charges.getByText("Not priced")).toBeVisible();
    await expect(charges.getByText("Posted invoice details are unavailable from this page.")).toBeVisible();
    expect(await charges.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await charges.screenshot({ path: info.outputPath("visit-charges.png"), fullPage: true });
    await expect(note).toHaveValue(/reviewed gentle aftercare/);
    expect(calls.filter((call) => !call.startsWith("GET ")).every((call) =>
      photoReads.some((path) => call === `POST ${path}`))).toBe(true);
  });
}

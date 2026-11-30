import { expect, test } from "@playwright/test";
import { ROUTES } from "../src/app/routes";

const appointment = "FICTIONAL-SKIN-VISIT";
const encounter = "FICTIONAL-SKIN-ENCOUNTER";
const visit = ROUTES.linkedVisit(appointment, encounter);
const empty = { state: "available", complete: true, items: [] };
const changedAt = "2026-11-20 09:30:00.000001";
const consultation = "Fictional Skin Consultation";
const savedMedication = "Fictional Pearl Barrier Repair Aftercare Gel for Sensitive Skin";
const savedStock = "FICTIONALPEARLBARRIERREPAIRAFTERCAREGELSTOCKPACK";
const selectedMedication = { id: "FICTIONALGLASSCALMINGRECOVERYMEDICATION", label: "Fictional Glass Skin Calming Recovery Gel for Sensitive Skin" };
const selectedStock = { id: "FICTIONALGLASSCALMINGRECOVERYSTOCKTREATMENTPACK", label: "Fictional Glass Skin Calming Recovery Gel · Clinic Stock Pack" };
const selectedProcedure = { id: "FICTIONALVELVETBARRIERREPAIRFACIALTREATMENTTEMPLATE", label: "Fictional Velvet Barrier Repair Facial for Sensitive Skin" };
const rows = [{
  id: "FICTIONAL-PEARL-RX", medication: savedMedication, drug_code: savedStock,
  dosage: "Daily", period: "5 Days", dosage_form: "Gel", medication_request: null, supported: true,
  details: { comment: null, interval: null, interval_uom: null, strength: null, strength_uom: null,
    dosage_by_interval: false, number_of_repeats_allowed: null, intent: null, priority: null, update_schedule: 1 },
}];
const comparisonImage = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64",
);
const photoReads = [
  "/api/method/clinic_photos.api.visit_photos.read_pair",
  "/api/method/clinic_photos.api.visit_photos.read_image",
  "/api/method/clinic_photos.api.visit_options.capture_options",
];

test.skip(process.env.VITE_CLINIC_NATIVE !== "1", "Requires native transport in Vite.");

for (const [width, height, restricted] of [[1440, 900, false], [1024, 900, false], [390, 844, false], [390, 844, true]] as const) {
  test(`fictional Doctor ${restricted ? "restricted Treatment Plan" : "encounter and charges"} at ${width}px`, async ({ page, context, baseURL }, info) => {
    const calls: string[] = [];
    const noteText = "Fictional note: reviewed gentle aftercare after the skin consultation.";
    const noteRequest = "/api/method/clinic_ui.api.encounters.save_linked";
    const projection = {
      context: { appointment, patient: "FICTIONAL-SKIN-PATIENT", practitioner: "FICTIONAL-DOCTOR", status: "Closed" },
      encounter: { id: encounter, modified: changedAt, docstatus: 0, symptoms: [], diagnoses: [] },
      notes: { state: "available", items: [], next_offset: null },
      medications: restricted ? { state: "unavailable", complete: false, items: [], display_items: [
        { id: "FICTIONAL-PEARL-RX", medication: savedMedication, drug_code: savedStock },
      ] } : { ...empty, items: rows },
      procedures: { ...empty, items: [{ id: "FICTIONAL-PEARL-ROW", procedure: "Fictional Pearl Facial", issued: false }] },
      can_issue: true,
    };
    await context.addInitScript(() => localStorage.setItem("clinic.locale", "en"));
    await context.route((url) => /^https?:/.test(url.protocol) && url.origin !== baseURL, (route) => route.abort());
    await context.route("**/api/**", (route) => {
      const request = route.request();
      const url = new URL(request.url());
      calls.push(`${request.method()} ${url.pathname}`);
      if (!restricted && request.method() === "POST" && url.pathname === noteRequest) {
        expect(request.postDataJSON()).toEqual({ appointment_ref: appointment, expected_version: changedAt,
          clinical: { note: { id: null, modified: null, text: noteText } } });
        return route.fulfill({ json: { message: { ...projection, notes: { ...projection.notes,
          items: [{ id: "FICTIONAL-NOTE", modified: changedAt, text: noteText }],
        } } } });
      }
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
          return route.fulfill({ json: { message: projection } });
        case "encounters.prescription_choices":
          return route.fulfill({ json: { message: { complete: true,
            items: url.searchParams.has("medication") ? [selectedStock] : [selectedMedication],
          } } });
        case "encounters.procedure_choices":
          return route.fulfill({ json: { message: { complete: true, items: [selectedProcedure] } } });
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
    if (restricted) {
      await page.getByRole("link", { name: "Treatment Plan" }).click();
      const submit = page.getByRole("button", { name: "Review & submit" });
      await expect(submit).toBeEnabled();
      await expect(page.getByRole("region", { name: "Saved medications" }).getByText(savedMedication)).toBeVisible();
      await expect(page.getByRole("button", { name: "Add prescription" })).toHaveCount(0);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: info.outputPath("restricted-treatment.png"), fullPage: true });
      await submit.click();
      const review = page.getByRole("group", { name: "Review & submit" });
      await expect(review).toBeFocused();
      await expect(review.getByText("Some saved orders or details are not shown here. This list is not a complete review.")).toBeVisible();
      await expect(review.getByRole("button", { name: "Confirm submission" })).toBeEnabled();
      await page.screenshot({ path: info.outputPath("restricted-submit-review.png") });
      expect(calls.every((call) => call.startsWith("GET "))).toBe(true);
      return;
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
    const addNote = page.getByRole("button", { name: "Add clinical note" });
    await addNote.click();
    const dialog = page.getByRole("dialog", { name: "Add clinical note" });
    await expect(dialog.getByRole("button", { name: "Close" })).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(addNote).toBeFocused();
    await addNote.click();
    await dialog.getByRole("textbox", { name: "Visit narrative" }).fill(noteText);
    await expect(dialog.getByText(encounter, { exact: true })).toBeVisible();
    const saveNote = dialog.getByRole("button", { name: "Save note" });
    await expect(saveNote).toBeInViewport();
    await expect(saveNote).toBeEnabled();
    await page.screenshot({ path: info.outputPath("note-dialog.png"), animations: "disabled" });
    await saveNote.click();
    await expect(dialog).toHaveCount(0);
    await expect(addNote).toBeFocused();
    await expect(page.getByText("Note saved.", { exact: true })).toBeVisible();
    await expect(page.getByText(noteText, { exact: true })).toBeVisible();
    await expect(page).toHaveURL(new URL(visit, baseURL).href);
    await expect(review).toBeEnabled();
    expect(calls.filter((call) => /billing|charge_detail/.test(call))).toEqual([]);
    await page.evaluate(() => scrollTo(0, 0));
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.screenshot({ path: info.outputPath("encounter.png"), fullPage: true });

    await page.getByRole("link", { name: "Treatment Plan" }).click();
    const treatment = page.getByRole("region", { name: "Treatment Plan", exact: true });
    await expect(treatment.getByRole("region", { name: "Saved medications" }).getByText(savedMedication)).toBeVisible();
    await expect(treatment.getByRole("region", { name: "Saved procedures" }).getByText("Fictional Pearl Facial")).toBeVisible();
    await treatment.getByRole("button", { name: "Add prescription" }).click();
    const medication = treatment.getByRole("searchbox", { name: "Medication", exact: true });
    await medication.click();
    await treatment.getByRole("button", { name: `${selectedMedication.label} · ${selectedMedication.id}` }).click();
    await expect(medication).toHaveAccessibleDescription(`Selected ${selectedMedication.label} · ${selectedMedication.id}`);
    await expect(treatment.getByRole("searchbox", { name: "Stock item" }))
      .toHaveAccessibleDescription(`Selected ${selectedStock.label} · ${selectedStock.id}`);
    await treatment.getByRole("button", { name: "Add procedure" }).click();
    await treatment.getByRole("button", { name: `${selectedProcedure.label} · ${selectedProcedure.id}` }).click();
    await expect(treatment.getByRole("searchbox", { name: "Procedure template" }))
      .toHaveAccessibleDescription(`Selected ${selectedProcedure.label} · ${selectedProcedure.id}`);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.screenshot({ path: info.outputPath("treatment-plan.png"), fullPage: true });

    const openCharges = context.waitForEvent("page");
    await page.getByRole("link", { name: "Visit Charges (opens in a new tab)" }).click();
    const charges = await openCharges;
    await charges.setViewportSize({ width, height });
    await expect(charges.getByRole("heading", { name: "Visit Charges" })).toBeVisible();
    await expect(charges.getByText(consultation)).toBeVisible();
    await expect(charges.getByText(/THB\s+1,800\.00/)).toBeVisible();
    await expect(charges.getByText("Not priced", { exact: true })).toBeVisible();
    await expect(charges.getByText("Posted invoice details are unavailable from this page.")).toBeVisible();
    expect(await charges.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await charges.screenshot({ path: info.outputPath("visit-charges.png"), fullPage: true });
    await expect(page.getByText(noteText, { exact: true })).toBeVisible();
    expect(calls.filter((call) => call === `POST ${noteRequest}`)).toHaveLength(1);
    expect(calls.filter((call) => !call.startsWith("GET ")).every((call) =>
      [...photoReads, noteRequest].some((path) => call === `POST ${path}`))).toBe(true);
  });
}

import { useQueryClient } from "@tanstack/react-query";
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { appRoutes } from "../../app/router";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { installDialogMethods } from "../../test/dialog";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession, postSpy } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import type { LinkedMedication } from "../../transport/native/linked-encounter";
import { LinkedVisitWorkspace } from "./LinkedVisitWorkspace";
import { VisitChargesPage } from "./VisitChargesPage";

const METHOD = "/api/method/clinic_ui.api.encounters.";
const BILLING_PREVIEW = `${METHOD}billing_preview_for_appointment`;
const CHARGE_DETAIL = `${METHOD}charge_detail_for_appointment`;
const CHARGE_TITLE = "Consultation fee estimate";
const RX_REVIEW_REQUIRED = "All saved prescriptions must be available for review before this encounter can be submitted in Clinic.";
const PROCEDURE_REVIEW_REQUIRED = "All procedure records must be available for review before submitting in Clinic.";
const SUBMIT_UNAVAILABLE = "This encounter can’t be submitted in Clinic right now.";
function expectNoDeskLink() {
  expect(screen.getAllByRole("link").some((link) => /(?:^|\/)desk(?:\/|$)/i.test(link.getAttribute("href") ?? ""))).toBe(false);
}
const APPOINTMENT_VIEW = "/api/method/clinic_ui.api.appointments.view";
const NOTES_LIST = "/api/method/frappe.client.get_list";
const NOTE_READ = "/api/method/frappe.client.get";
const REF = "wsa1_0123456789abcdef0123456789abcdef_0123456789abcdef_abcdefghijklmnop";
const APT = "APT-REAL";
const PAT = "PAT-REAL";
const ENC = "ENC-REAL";
const VERSION = "2026-11-20 09:00:00.000001";
const canonical = `${ROUTES.visit(ENC)}?appointment_ref=${REF}`;
const reply = (message: unknown) => HttpResponse.json({ message });
const charge = {
  appointment: APT, date: "2026-11-20", status: "Checked In", state: "billable",
  service: "UAT-1129-CONSULT", amount: 100, currency: "THB",
};
const enrolledSession = (role: "DOC" | "REC", sessionEpoch = "native-epoch") => HttpResponse.json({ message: {
  mode: "live", sessionEpoch,
  user: { id: `native|${role.toLowerCase()}`, displayName: `Native ${role}`, roles: [role] },
  eligibleWorkspaces: [role], capabilities: { "read.patient": "enabled", "read.appointment": "read_only" },
  csrfToken: "native-csrf",
} });
const context = { appointment: APT, patient: PAT, practitioner: "PRAC-REAL", status: "Open" };
const encounter = { id: ENC, modified: VERSION, docstatus: 0, symptoms: ["Pain"], diagnoses: ["D-1"] };
const note = { id: "NOTE-1", modified: VERSION, text: "Follow up next month." };
const notes = { state: "available", items: [note], next_offset: null };
const emptyMedications = { state: "available" as const, complete: true, items: [] };
const emptyProcedures = { state: "available" as const, complete: true, items: [] };
const draft = { context: { ...context, status: "Closed" }, encounter, notes, medications: emptyMedications, procedures: emptyProcedures };
const restrictedMedications = [
  { id: "FICTIONAL-GLOW-GEL-ROW", medication: "Fictional Glow Aftercare", drug_code: "Fictional Glow Recovery Gel" },
  { id: "FICTIONAL-PEARL-GEL-ROW", medication: "Fictional Pearl Aftercare", drug_code: "Fictional Pearl Recovery Gel" },
];
const restrictedChargeMedications = {
  state: "available", complete: false, source: "restricted_identity",
  items: restrictedMedications.map(({ id, medication, drug_code }) => ({ id, medication, item: drug_code, state: "unpriced" })),
};
const completed = { ...draft, encounter: { ...encounter, docstatus: 1 } };
const detail = {
  workspace_patient_id: "WS-PAT", appointment_id: REF, appointment_date: "2026-11-20",
  appointment_time: "09:30:00", status: "Checked In", modified: VERSION,
  can_reschedule: false, can_checkin: false, is_fixture: false,
  encounter_launch_policy: "production",
};

function setup(path: string, role: "DOC" | "REC" | "PHA" = "REC") {
  if (role === "DOC") {
    server.use(http.get(NATIVE_BOOTSTRAP, () =>
      nativeSession("DOC", { "read.patient": "enabled", "read.appointment": "read_only" })));
  }
  return renderWithDataRouter(appRoutes, { initialEntries: [path], role, sessionMode: "live" });
}

const prescription: LinkedMedication = {
  id: "RX-ROW", drug_code: "ITEM-1", dosage: "Daily", period: "5 Days", dosage_form: "Capsule",
  medication_request: null, supported: true,
  details: { comment: null, interval: 0, interval_uom: null, strength: 0, strength_uom: null,
    dosage_by_interval: 0, number_of_repeats_allowed: 0, intent: null, priority: null, update_schedule: 1 },
};
const withPrescriptions = (...items: LinkedMedication[]) => ({
  ...draft, medications: { ...emptyMedications, items },
});

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  sessionStorage.clear();
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("REC", { "read.patient": "enabled", "read.appointment": "read_only" })),
    http.get(APPOINTMENT_VIEW, () => reply(detail)),
    http.get(CHARGE_DETAIL, () => new HttpResponse(null, { status: 403 })),
  );
  return installDialogMethods();
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  localStorage.removeItem(LOCALE_KEY);
  sessionStorage.clear();
});
it("keeps a dirty fictional skin consultation draft open while charges use a separate tab", async () => {
  const billingReads = vi.fn(() => reply({ appointment: APT }));
  const preview = vi.fn(() => reply(charge));
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_for_appointment`, () => reply(draft)),
    http.get(`${METHOD}open_billing_for_appointment`, billingReads),
    http.get(BILLING_PREVIEW, preview),
  );
  const { router } = renderWithDataRouter(appRoutes, {
    initialEntries: [canonical], role: "DOC", sessionMode: "live",
  });
  const user = userEvent.setup();
  const assessment = within(await screen.findByRole("region", { name: "Assessment" }));
  await user.click(assessment.getByRole("button", { name: "Remove Pain" }));
  await user.click(screen.getByRole("link", { name: "Treatment Plan" }));
  expect(screen.getByRole("heading", { name: "Treatment Plan" })).toHaveFocus();
  await user.click(screen.getByRole("link", { name: "Photos" }));
  expect(screen.getByRole("heading", { name: "Same-visit photos" })).toHaveFocus();
  await user.click(screen.getByRole("link", { name: "Labs" }));
  expect(screen.getByRole("heading", { name: "Lab Results" })).toHaveFocus();
  await user.click(screen.getByRole("link", { name: "Assessment" }));
  expect(assessment.queryByRole("button", { name: "Remove Pain" })).not.toBeInTheDocument();
  const charges = screen.getByRole("link", { name: "Visit Charges (opens in a new tab)" });
  expect(charges).toHaveAttribute("href", ROUTES.visitCharges(APT));
  expect(charges).toHaveAttribute("target", "_blank");
  expect(charges).toHaveAttribute("rel", "noopener noreferrer");
  await user.click(charges);
  expect(router.state.location.pathname).toBe(ROUTES.visit(ENC));
  expect(assessment.queryByRole("button", { name: "Remove Pain" })).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: CHARGE_TITLE })).not.toBeInTheDocument();
  expect(billingReads).not.toHaveBeenCalled();
  expect(preview).not.toHaveBeenCalled();
  const history = screen.getByRole("link", { name: "Patient History" });
  await user.click(history);
  expect(screen.getByRole("group", { name: "Leave encounter?" })).toHaveFocus();
  await user.click(screen.getByRole("button", { name: "Stay on encounter" }));
  expect(history).toHaveFocus();
  expect(assessment.queryByRole("button", { name: "Remove Pain" })).not.toBeInTheDocument();
});

it("links to distinct photo and lab headings in Thai", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  server.use(http.get(`${METHOD}open_for_appointment`, () => reply(draft)));
  setup(canonical, "DOC");
  const user = userEvent.setup();
  const photos = await screen.findByRole("link", { name: "รูปถ่าย" });
  const labs = screen.getByRole("link", { name: "ผลแล็บ" });
  expect(photos).toHaveAttribute("href", "#visit-photos");
  expect(labs).toHaveAttribute("href", "#visit-labs");
  await user.click(photos);
  expect(screen.getByRole("heading", { name: "ภาพถ่ายในการตรวจครั้งนี้" })).toHaveFocus();
  await user.click(labs);
  expect(screen.getByRole("heading", { name: "ผลแล็บ" })).toHaveFocus();
});

it("opens the read-only Visit Charges route for an exact authorized consultation", async () => {
  const clinicalRead = vi.fn(() => reply(draft));
  const fictionalFee = { ...charge, service: "Fictional Skin Consultation" };
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_for_appointment`, clinicalRead),
    http.get(`${METHOD}open_billing_for_appointment`, () => reply({ appointment: APT })),
    http.get(BILLING_PREVIEW, () => reply(fictionalFee)),
  );
  renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.visitCharges(APT)], role: "DOC", sessionMode: "live" });
  expect(await screen.findByRole("heading", { name: "Visit Charges" })).toBeVisible();
  expect(await screen.findByText(fictionalFee.service)).toBeVisible();
  const consultation = within(screen.getByRole("region", { name: CHARGE_TITLE }));
  expect(consultation.getByText(/THB\s+100\.00/)).toBeVisible();
  expect(consultation.getByText("This is not the visit total. Medication and procedure charges are not included.")).toBeVisible();
  expect(screen.getByText("Posted invoice details are unavailable from this page.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Visit invoice" })).not.toBeInTheDocument();
  expect(clinicalRead).not.toHaveBeenCalled();
});

it("shows restricted prescription identities without controls, dosage or issuance", async () => {
  const writes = vi.fn();
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_for_appointment`, () => reply({
      ...draft, can_issue: false, medications: {
        state: "unavailable", complete: false, items: [], display_items: restrictedMedications,
      },
    })),
    http.post(`${METHOD}complete_linked`, writes),
  );
  renderWithDataRouter(appRoutes, { initialEntries: [canonical], role: "DOC", sessionMode: "live" });
  const medications = within(await screen.findByRole("region", { name: "Medications" }));
  expect(medications.getByRole("region", { name: "Saved medications" })).toBeVisible();
  expect(medications.getByText("Some prescription details are restricted. Only medication and stock item names are shown.")).toBeVisible();
  for (const { id, medication, drug_code } of restrictedMedications) {
    expect(medications.getByText(medication)).toBeVisible();
    expect(medications.getByText(drug_code)).toBeVisible();
    expect(medications.queryByText(id)).not.toBeInTheDocument();
  }
  expect(medications.queryByRole("button")).not.toBeInTheDocument();
  expect(medications.queryByText(/dosage|quantity|issued/i)).not.toBeInTheDocument();
  const submit = screen.getByRole("button", { name: "Review & submit" });
  expect(submit).toBeDisabled();
  expect(submit).toHaveAccessibleDescription(
    "This encounter can’t be submitted here because some saved prescription details are restricted. A clinician with access must review them first.");
  await userEvent.setup().click(submit);
  expect(screen.queryByRole("button", { name: "Confirm submission" })).not.toBeInTheDocument();
  expectNoDeskLink();
  expect(writes).not.toHaveBeenCalled();
});

it("denies submit when the server explicitly refuses in a legacy Doctor session", async () => {
  const write = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply({ ...draft, can_issue: false })),
    http.post(`${METHOD}complete_linked`, write),
  );
  setup(canonical, "DOC");
  const submit = await screen.findByRole("button", { name: "Review & submit" });
  expect(submit).toBeDisabled();
  expect(submit).toHaveAccessibleDescription(SUBMIT_UNAVAILABLE);
  expectNoDeskLink();
  expect(write).not.toHaveBeenCalled();
});

function renderRestrictedCharge(medications: unknown, procedures: unknown = emptyProcedures) {
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_billing_for_appointment`, () => reply({ appointment: APT })),
    http.get(BILLING_PREVIEW, () => reply(charge)),
    http.get(CHARGE_DETAIL, () => reply({
      appointment: APT, encounter: ENC, posted_details: { state: "unavailable" }, medications, procedures,
    })),
  );
  renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.visitCharges(APT)], role: "DOC", sessionMode: "live" });
}

it("shows restricted saved medication identities without inferring prices, totals or posting", async () => {
  renderRestrictedCharge(restrictedChargeMedications);
  const plan = within(await screen.findByRole("region", { name: "Saved treatment plan" }));
  expect(await plan.findByText("Some prescription details are restricted. Only verified medication and stock item names are shown.")).toBeVisible();
  expect(plan.getByText("Fictional Glow Aftercare")).toBeVisible();
  expect(plan.getByText("Fictional Pearl Recovery Gel")).toBeVisible();
  expect(plan.getAllByText("Not priced")).toHaveLength(2);
  expect(plan.getByText(/“Not priced” means no charge was verified for this visit, not that the item is free/)).toBeVisible();
  expect(plan.queryByText(/THB|total|could not be loaded/i)).not.toBeInTheDocument();
  expect(await screen.findByText(/THB\s+100\.00/)).toBeVisible();
  expect(screen.getByText("Posted invoice details are unavailable from this page.")).toBeVisible();
});

const restrictedLine = restrictedChargeMedications.items[0]!;
it.each([
  { ...restrictedChargeMedications, complete: true },
  { ...restrictedChargeMedications, items: [{ ...restrictedLine, item: null }] },
  { ...restrictedChargeMedications, items: [{ ...restrictedLine, state: "unsupported" }] },
  { ...restrictedChargeMedications, items: [{ ...restrictedLine, unit_price: 80 }] },
  { ...restrictedChargeMedications, items: [] },
])("rejects unsafe restricted saved-plan data without hiding the independent consultation estimate", async (medications) => {
  renderRestrictedCharge(medications);
  expect(await screen.findByText("Saved plan details are unavailable.")).toBeVisible();
  expect(await screen.findByText(/THB\s+100\.00/)).toBeVisible();
  expect(screen.queryByText("Fictional Glow Aftercare")).not.toBeInTheDocument();
});

it("does not accept a restricted identity source on procedures", async () => {
  renderRestrictedCharge(emptyMedications, { ...emptyProcedures, complete: false, source: "restricted_identity" });
  expect(await screen.findByText("Saved plan details are unavailable.")).toBeVisible();
  expect(await screen.findByText(/THB\s+100\.00/)).toBeVisible();
});

it("shows partial saved plan detail without pricing or exposing fields outside the native projection", async () => {
  const requests: Request[] = [];
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_billing_for_appointment`, () => reply({ appointment: APT })),
    http.get(BILLING_PREVIEW, () => new HttpResponse(null, { status: 417 })),
    http.get(CHARGE_DETAIL, ({ request }) => {
      requests.push(request);
      return reply({
        appointment: APT, encounter: ENC, posted_details: { state: "unavailable" },
        medications: { state: "available", complete: false, items: [
          { id: "GEL-1", medication: "Fictional Glow Aftercare", item: "Fictional Glow Recovery Gel", state: "unpriced" },
          { id: "GEL-2", medication: null, item: "Fictional Night Recovery Gel", state: "unsupported" },
        ] },
        procedures: { state: "unavailable", complete: false, items: [] },
      });
    }),
  );
  renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.visitCharges(APT)], role: "DOC", sessionMode: "live" });
  expect(await screen.findByText("Fictional Glow Aftercare")).toBeVisible();
  expect(screen.getByText("Fictional Glow Recovery Gel")).toBeVisible();
  expect(screen.getByText("Fictional Night Recovery Gel")).toBeVisible();
  expect(screen.getByText("Not priced")).toBeVisible();
  expect(screen.getByText("Unsupported")).toBeVisible();
  expect(screen.getByText("Some saved plan items could not be loaded.")).toBeVisible();
  expect(screen.getByText("This part of the saved plan is unavailable.")).toBeVisible();
  expect(await screen.findByText("Appointment charge is unavailable.")).toBeVisible();
  expect(screen.queryByText(/THB|No saved items/)).not.toBeInTheDocument();
  expect(requests).toHaveLength(1);
  const request = requests[0]!;
  expect(request.method).toBe("GET");
  expect([...new URL(request.url).searchParams]).toEqual([["appointment_ref", APT]]);
  expect(request.headers.get("X-Clinic-Workspace")).toBe("DOC");
  expect(request.headers.get("X-Clinic-Session-Epoch")).toBe("native-epoch");
});

it.each(["denied", "wrong appointment", "unexpected price"] as const)(
  "keeps authorized consultation independent when saved plan detail is %s",
  async (scenario) => {
    server.use(
      http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
      http.get(`${METHOD}open_billing_for_appointment`, () => reply({ appointment: APT })),
      http.get(BILLING_PREVIEW, () => reply(charge)),
      http.get(CHARGE_DETAIL, () => {
        if (scenario === "denied") return new HttpResponse(null, { status: 403 });
        return reply({
          appointment: scenario === "wrong appointment" ? "OTHER-APT" : APT, encounter: ENC,
          medications: emptyMedications, posted_details: { state: "unavailable" },
          procedures: { ...emptyProcedures, items: [{
            id: "PROC-1", procedure: "Fictional Pearl Facial", state: "unpriced",
            ...(scenario === "unexpected price" ? { amount: 999 } : {}),
          }] },
        });
      }),
    );
    renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.visitCharges(APT)], role: "DOC", sessionMode: "live" });
    expect(await screen.findByText(/THB\s+100\.00/)).toBeVisible();
    expect(await screen.findByText(scenario === "denied" ?
      "You do not have access to saved plan details for this visit." : "Saved plan details are unavailable.")).toBeVisible();
    expect(screen.queryByText(/Fictional Pearl Facial|999/)).not.toBeInTheDocument();
  },
);

it("opens independently authorized billing when enrolled doctor clinical access is refused", async () => {
  const refs: string[] = [];
  const calls: Request[] = [];
  const observe = ({ request }: { request: Request }) => calls.push(request);
  server.events.on("request:start", observe);
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_for_appointment`, () => new HttpResponse(null, { status: 417 })),
    http.get(`${METHOD}open_billing_for_appointment`, ({ request }) => {
      refs.push(new URL(request.url).searchParams.get("appointment_ref") ?? "");
      return reply({ appointment: APT });
    }),
    http.get(BILLING_PREVIEW, () => reply(charge)),
  );
  try {
    // Avoid setup's legacy DOC bootstrap override.
    renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.visitCharges(APT)], role: "DOC", sessionMode: "live" });
    const review = within(await screen.findByRole("region", { name: CHARGE_TITLE }));
    expect(await review.findByText(/THB\s+100\.00/)).toBeVisible();
    expect(review.getByText("Configured consultation fee")).toBeVisible();
    for (const value of [APT, "20/11/2026", "Checked in", charge.service])
      expect(review.getByText(value)).toBeVisible();
    expect(review.queryByRole("button")).not.toBeInTheDocument();
    expect(review.queryByRole("link")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Visit invoice" })).not.toBeInTheDocument();
    expect(screen.queryByText(note.text)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save draft" })).not.toBeInTheDocument();
    expect(refs).toEqual([APT]);
    const previews = calls.filter(({ url }) => new URL(url).pathname === BILLING_PREVIEW);
    expect(previews).toHaveLength(1);
    const [preview] = previews;
    if (!preview) throw new Error("Expected an appointment charge preview request");
    expect([...new URL(preview.url).searchParams]).toEqual([["appointment_ref", APT]]);
    expect(preview.headers.get("X-Clinic-Workspace")).toBe("DOC");
    expect(preview.headers.get("X-Clinic-Session-Epoch")).toBe("native-epoch");
    expect(calls.filter(({ method }) => method !== "GET")).toEqual([]);
    expect(calls.filter(({ url }) => /healthcare_services_to_invoice|Sales(?:%20|\+)Invoice|Patient/i.test(
      decodeURIComponent(url),
    ))).toEqual([]);
  } finally {
    server.events.removeListener("request:start", observe);
  }
});

it.each([
  ["unavailable", () => new HttpResponse(null, { status: 417 }), "Appointment charge is unavailable."],
  ["denied", () => new HttpResponse(null, { status: 403 }), "You do not have access to this appointment charge."],
  ["already invoiced", () => reply({ ...charge, state: "not_billable", service: null, amount: null, currency: null }),
    "Already invoiced"],
  ["unexpected private field", () => reply({ ...charge, patient: PAT }), "Appointment charge is unavailable."],
  ["unexpected envelope field", () => HttpResponse.json({ message: charge, patient: PAT }), "Appointment charge is unavailable."],
  ["wrong reference", () => reply({ ...charge, appointment: "OTHER" }), "Appointment charge is unavailable."],
  ["invalid date", () => reply({ ...charge, date: "2026-02-30" }), "Appointment charge is unavailable."],
  ["noncanonical status", () => reply({ ...charge, status: "Open" }), "Appointment charge is unavailable."],
  ["noncanonical currency", () => reply({ ...charge, currency: "thb" }), "Appointment charge is unavailable."],
  ["empty service", () => reply({ ...charge, service: " " }), "Appointment charge is unavailable."],
  ["nonpositive amount", () => reply({ ...charge, amount: 0 }), "Appointment charge is unavailable."],
  ["non-finite amount", () => new HttpResponse(JSON.stringify({ message: charge }).replace('"amount":100', '"amount":1e999')),
    "Appointment charge is unavailable."],
  ["string amount", () => reply({ ...charge, amount: "100" }), "Appointment charge is unavailable."],
  ["non-chargeable with price", () => reply({ ...charge, state: "not_billable" }), "Appointment charge is unavailable."],
] as const)("renders appointment charge %s without disclosing charge details", async (_name, response, message) => {
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_for_appointment`, () => new HttpResponse(null, { status: 417 })),
    http.get(`${METHOD}open_billing_for_appointment`, () => reply({ appointment: APT })),
    http.get(BILLING_PREVIEW, response),
  );
  renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.visitCharges(APT)], role: "DOC", sessionMode: "live" });
  const review = within(await screen.findByRole("region", { name: CHARGE_TITLE }));
  expect(await review.findByText(message)).toBeVisible();
  expect(review.queryByText(/THB|UAT-1129-CONSULT|PAT-REAL/)).not.toBeInTheDocument();
  expect(review.queryByRole("button")).not.toBeInTheDocument();
});

it("uses the returned currency and Thai copy for a closed appointment charge", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_for_appointment`, () => new HttpResponse(null, { status: 417 })),
    http.get(`${METHOD}open_billing_for_appointment`, () => reply({ appointment: APT })),
    http.get(BILLING_PREVIEW, () => reply({ ...charge, status: "Closed", currency: "EUR", amount: 125.125 })),
  );
  renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.visitCharges(APT)], role: "DOC", sessionMode: "live" });
  const review = within(await screen.findByRole("region", { name: "ประมาณการค่าตรวจแพทย์" }));
  expect(await review.findByText(/EUR\s+125\.125/)).toBeVisible();
  expect(review.getByText("ค่าตรวจแพทย์ที่กำหนดไว้")).toBeVisible();
  expect(review.getByText("ปิดแล้ว")).toBeVisible();
  expect(review.queryByText(/THB|฿/)).not.toBeInTheDocument();
});

it("shows already invoiced without a fee in Thai", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_for_appointment`, () => new HttpResponse(null, { status: 417 })),
    http.get(`${METHOD}open_billing_for_appointment`, () => reply({ appointment: APT })),
    http.get(BILLING_PREVIEW, () => reply({ ...charge, state: "not_billable", service: null, amount: null, currency: null })),
  );
  renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.visitCharges(APT)], role: "DOC", sessionMode: "live" });
  const review = within(await screen.findByRole("region", { name: "ประมาณการค่าตรวจแพทย์" }));
  expect(await review.findByText("ออกใบแจ้งหนี้แล้ว")).toBeVisible();
  expect(review.queryByText(/ค่าตรวจแพทย์ที่กำหนดไว้|THB|฿/)).not.toBeInTheDocument();
});

it("does not show billing when an alias response names another appointment", async () => {
  const reads = vi.fn();
  const previews = vi.fn();
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_for_appointment`, () => new HttpResponse(null, { status: 417 })),
    http.get(`${METHOD}open_billing_for_appointment`, () => {
      reads();
      return reply({ appointment: APT });
    }),
    http.get(BILLING_PREVIEW, previews),
  );
  renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.visitCharges(REF)], role: "DOC", sessionMode: "live" });
  await waitFor(() => expect(reads).toHaveBeenCalledTimes(1));
  expect(await screen.findByText("Appointment charge is unavailable.")).toBeVisible();
  expect(screen.queryByRole("region", { name: CHARGE_TITLE })).not.toBeInTheDocument();
  expect(previews).not.toHaveBeenCalled();
});

function CachedClinicalWorkspace({ generation }: { generation: number }) {
  const client = useQueryClient();
  useState(() => client.setQueryData(["linked-encounter", generation, APT, ENC], draft));
  return <LinkedVisitWorkspace appointmentRef={APT} encounterId={ENC} />;
}

function WaitForEnrolledSession() {
  const { status, authGeneration } = useSession();
  return status === "authenticated" ? <CachedClinicalWorkspace generation={authGeneration} /> : null;
}

it("waits for fresh clinical identity before linking to charges", async () => {
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  const billingReads = vi.fn();
  const previews = vi.fn(() => reply(charge));
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_for_appointment`, async () => { await delayed; return reply(draft); }),
    http.get(`${METHOD}open_billing_for_appointment`, () => { billingReads(); return reply({ appointment: APT }); }),
    http.get(BILLING_PREVIEW, previews),
  );
  renderWithDataRouter([{ path: "/test", element: <WaitForEnrolledSession /> }],
    { initialEntries: ["/test"], role: "DOC", sessionMode: "live" });
  await screen.findByText("Loading…");
  expect(screen.queryByRole("link", { name: /Visit Charges/ })).not.toBeInTheDocument();
  await act(async () => { release(); await delayed; });
  expect(await screen.findByRole("link", { name: /Visit Charges/ })).toBeVisible();
  expect(billingReads).not.toHaveBeenCalled();
  expect(previews).not.toHaveBeenCalled();
});

it.each(["denied", "malformed", "mismatched encounter", "non-doctor", "legacy doctor", "duplicate ref"] as const)(
  "does not expose billing for %s", async (scenario) => {
    const reads = vi.fn();
    const previews = vi.fn();
    const role = scenario === "non-doctor" ? "REC" : "DOC";
    server.use(
      http.get(NATIVE_BOOTSTRAP, () => scenario === "legacy doctor" ? nativeSession("DOC", {}) : enrolledSession(role)),
      http.get(`${METHOD}open_for_appointment`, () => reply(draft)),
      http.get(`${METHOD}open_billing_for_appointment`, () => {
        reads();
        return scenario === "denied" ? new HttpResponse(null, { status: 403 }) :
          reply(scenario === "malformed" ? { appointment: APT, notes: [note] } : { appointment: APT });
      }),
      http.get(BILLING_PREVIEW, previews),
    );
    const route = scenario === "mismatched encounter" ? ROUTES.linkedVisit(APT, "OTHER") :
      `${ROUTES.visitCharges(APT)}${scenario === "duplicate ref" ? `&appointment_ref=${APT}` : ""}`;
    renderWithDataRouter(appRoutes, { initialEntries: [route], role, sessionMode: "live" });
    const message = scenario === "mismatched encounter" ? "Encounter could not be loaded." :
      scenario === "malformed" ? "Appointment charge is unavailable." : "You do not have access to this appointment charge.";
    expect(await screen.findByText(message)).toBeVisible();
    if (scenario === "non-doctor")
      expect(within(screen.getByRole("heading", { name: "Visit Charges" }).closest("header")!)
        .getByRole("link", { name: "Today" })).toHaveAttribute("href", ROUTES.home);
    else if (scenario !== "mismatched encounter")
      expect(screen.getByRole("link", { name: "Doctor’s day" })).toHaveAttribute("href", ROUTES.doctor);
    expect(reads).toHaveBeenCalledTimes(scenario === "denied" || scenario === "malformed" ? 1 : 0);
    expect(screen.queryByRole("region", { name: CHARGE_TITLE })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Visit Charges/ })).not.toBeInTheDocument();
    expect(previews).not.toHaveBeenCalled();
  },
);

it("aborts a delayed charge preview when navigating to another appointment", async () => {
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  const reads = vi.fn();
  let signal: AbortSignal | undefined;
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_for_appointment`, () => new HttpResponse(null, { status: 417 })),
    http.get(`${METHOD}open_billing_for_appointment`, ({ request }) => {
      return reply({ appointment: new URL(request.url).searchParams.get("appointment_ref") });
    }),
    http.get(BILLING_PREVIEW, async ({ request }) => {
      const ref = new URL(request.url).searchParams.get("appointment_ref");
      reads(ref);
      if (ref === APT) {
        signal = request.signal;
        await delayed;
        return reply(charge);
      }
      return new HttpResponse(null, { status: 417 });
    }),
  );
  const page = renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.visitCharges(APT)], role: "DOC", sessionMode: "live" });
  await waitFor(() => expect(reads).toHaveBeenCalledWith(APT));
  await act(async () => { await page.router.navigate(ROUTES.visitCharges("OTHER-APT")); });
  await waitFor(() => expect(reads).toHaveBeenCalledWith("OTHER-APT"));
  expect(signal?.aborted).toBe(true);
  await act(async () => { release(); await delayed; });
  expect(await screen.findByText("Appointment charge is unavailable.")).toBeVisible();
  expect(screen.queryByText(charge.service)).not.toBeInTheDocument();
});

function ChargeEpochWorkspace() {
  const { status, refresh } = useSession();
  if (status !== "authenticated") return null;
  return <>
    <button type="button" onClick={() => void refresh()}>Refresh session</button>
    <VisitChargesPage />
  </>;
}

it("aborts the charge preview and reads again under a new session epoch", async () => {
  let epoch = "native-epoch";
  let release!: () => void;
  const delayed = new Promise<void>((resolve) => { release = resolve; });
  let oldSignal: AbortSignal | undefined;
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC", epoch)),
    http.get(`${METHOD}open_for_appointment`, () => new HttpResponse(null, { status: 417 })),
    http.get(`${METHOD}open_billing_for_appointment`, () => reply({ appointment: APT })),
    http.get(BILLING_PREVIEW, async ({ request }) => {
      if (request.headers.get("X-Clinic-Session-Epoch") === "native-epoch") {
        oldSignal = request.signal;
        await delayed;
        return reply(charge);
      }
      return reply({ ...charge, service: "CURRENT-SERVICE", amount: 200 });
    }),
  );
  renderWithDataRouter([{ path: ROUTES.visitChargesPath, element: <ChargeEpochWorkspace /> }],
    { initialEntries: [ROUTES.visitCharges(APT)], role: "DOC", sessionMode: "live" });
  try {
    await waitFor(() => expect(oldSignal).toBeDefined());
    epoch = "new-epoch";
    fireEvent.click(screen.getByRole("button", { name: "Refresh session" }));
    expect(await screen.findByText("CURRENT-SERVICE")).toBeVisible();
    expect(oldSignal?.aborted).toBe(true);
  } finally {
    await act(async () => { release(); await delayed; });
  }
  expect(screen.queryByText(charge.service)).not.toBeInTheDocument();
});

it("preserves legacy reception encounter launch for an Open nonfixture appointment", async () => {
  server.use(http.get(APPOINTMENT_VIEW, () => reply({ ...detail, status: "Open", encounter_launch_policy: "legacy" })));
  setup(ROUTES.appointment(REF), "REC");
  expect(await screen.findByRole("link", { name: "Open encounter" })).toHaveAttribute(
    "href", ROUTES.linkedVisit(REF),
  );
});

it("fails closed when a nonfixture detail has no policy or production compatibility marker", async () => {
  const { encounter_launch_policy: _policy, ...unqualified } = detail;
  server.use(http.get(APPOINTMENT_VIEW, () => reply(unqualified)));
  setup(ROUTES.appointment(REF), "DOC");
  expect(await screen.findByTestId("appointment-reference")).toBeVisible();
  expect(screen.queryByRole("link", { name: "Open encounter" })).not.toBeInTheDocument();
});

it("browses and refines native clinical pickers only while open", async () => {
  const diagnoses = vi.fn();
  const symptoms = vi.fn();
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  let oldSearchSignal: AbortSignal | undefined;
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(draft)),
    http.get("/api/resource/Diagnosis", async ({ request }) => {
      const params = new URL(request.url).searchParams;
      const filters = params.get("filters");
      diagnoses(filters, params.get("limit_page_length"));
      if (filters?.includes("Old")) {
        oldSearchSignal = request.signal;
        await pending;
      }
      return HttpResponse.json({ data: [{ name: filters?.includes("Old") ? "Old diagnosis" :
        filters?.includes("New") ? "New diagnosis" : "Browse diagnosis" }] });
    }),
    http.get("/api/resource/Complaint", ({ request }) => {
      const params = new URL(request.url).searchParams;
      symptoms(params.get("filters"), params.get("limit_page_length"));
      return HttpResponse.json({ data: [{ name: "Browse symptom" }] });
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  const diagnosis = await screen.findByRole("searchbox", { name: "Diagnoses" });
  expect(diagnoses).not.toHaveBeenCalled();
  expect(symptoms).not.toHaveBeenCalled();
  await user.click(diagnosis);
  expect(await screen.findByRole("button", { name: "Browse diagnosis" })).toBeVisible();
  expect(diagnoses.mock.calls).toEqual([[null, "20"]]);
  await user.type(diagnosis, "Old");
  expect(screen.queryByRole("button", { name: "Browse diagnosis" })).not.toBeInTheDocument();
  await waitFor(() => expect(diagnoses).toHaveBeenCalledWith('[["name","like","%Old%"]]', "20"));
  await user.clear(diagnosis);
  await user.type(diagnosis, "New");
  const option = await screen.findByRole("button", { name: "New diagnosis" });
  expect(oldSearchSignal?.aborted).toBe(true);
  await act(async () => release());
  expect(screen.queryByRole("button", { name: "Old diagnosis" })).not.toBeInTheDocument();
  expect(diagnoses).toHaveBeenCalledWith('[["name","like","%New%"]]', "20");
  await user.keyboard("{ArrowDown}");
  expect(option).toHaveFocus();
  await user.keyboard("{ArrowUp}");
  expect(diagnosis).toHaveFocus();
  await user.keyboard("{ArrowDown}");
  await user.keyboard("{Escape}");
  expect(diagnosis).toHaveFocus();
  expect(screen.queryByRole("button", { name: "New diagnosis" })).not.toBeInTheDocument();
  const symptom = screen.getByRole("searchbox", { name: "Symptoms" });
  await user.tab({ shift: true }); // Existing selected symptom's remove button.
  await user.tab({ shift: true });
  expect(symptom).toHaveFocus();
  expect(await screen.findByRole("button", { name: "Browse symptom" })).toBeVisible();
  expect(symptoms.mock.calls).toEqual([[null, "20"]]);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("button", { name: "Browse symptom" })).not.toBeInTheDocument();
});

const glow = { id: "FICTIONAL-GLOW-MED", label: "Fictional Glow Aftercare" };
const veil = { id: "FICTIONAL-VEIL-MED", label: "Fictional Veil Aftercare" };
const mist = { id: "FICTIONAL-MIST-MED", label: "Fictional Mist Aftercare" };
const glowGel = { id: "FICTIONAL-GLOW-GEL", label: "Fictional Glow Recovery Gel" };
const veilGel = { id: "FICTIONAL-VEIL-GEL", label: "Fictional Veil Recovery Gel" };
const veilCream = { id: "FICTIONAL-VEIL-CREAM", label: "Fictional Veil Recovery Cream" };
const choiceText = ({ id, label }: { id: string; label: string }) => `${label} · ${id}`;
const choices = (items: { id: string; label: string }[], complete = true) => reply({ items, complete });

const pearlFacial = { id: "FICTIONAL-PEARL-FACIAL", label: "Fictional Pearl Facial" };
const velvetMask = { id: "FICTIONAL-VELVET-MASK", label: "Fictional Velvet Mask" };
const withProcedures = (...items: { id: string; procedure: string; issued: boolean }[]) => ({
  ...draft, procedures: { ...emptyProcedures, items },
});

it("browses procedure templates on open, stages independent rows, and saves only complete rows together", async () => {
  const lookup = vi.fn();
  const save = vi.fn();
  const issued = { id: "FICTIONAL-DEWDROP-ROW", procedure: "Fictional Dewdrop Facial", issued: true };
  let finishSave!: () => void;
  const saving = new Promise<void>((resolve) => { finishSave = resolve; });
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(withProcedures(issued))),
    http.get(`${METHOD}procedure_choices`, ({ request }) => {
      const params = new URL(request.url).searchParams;
      expect(params.get("appointment_ref")).toBe(REF);
      lookup(params.get("search"));
      return params.get("search") === "Velvet" ? choices([velvetMask]) : choices([pearlFacial], false);
    }),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      save(await request.json());
      await saving;
      return reply(withProcedures(issued,
        { id: "FICTIONAL-PEARL-ROW", procedure: pearlFacial.id, issued: false },
        { id: "FICTIONAL-VELVET-ROW", procedure: velvetMask.id, issued: false }));
    }),
  );
  setup(canonical, "DOC");
  const user = userEvent.setup();
  const procedures = within(await screen.findByRole("region", { name: "Procedures" }));
  const add = procedures.getByRole("button", { name: "Add procedure" });
  expect(within(procedures.getByRole("region", { name: "Saved procedures" })).getByText(issued.procedure)).toBeVisible();
  expect(procedures.getByText(issued.procedure)).toBeVisible();
  expect(procedures.getByText("Issued")).toBeVisible();
  expect(procedures.getByText("A linked request is an order, not a record of treatment.")).toBeVisible();
  expect(lookup).not.toHaveBeenCalled();
  await user.click(add);
  expect(procedures.getByText("One session per row. Drafts can’t be sent for billing until the doctor submits the visit. Saving a draft does not issue an invoice.")).toBeVisible();
  const first = within(procedures.getByRole("group", { name: "New procedure 1" }));
  const input = first.getByRole("searchbox", { name: "Procedure template" });
  expect(input).toHaveFocus();
  const option = await first.findByRole("button", { name: choiceText(pearlFacial) });
  expect(lookup).toHaveBeenCalledWith("");
  expect(first.getByText("Search to narrow the list.")).toBeVisible();
  await user.keyboard("{ArrowDown}");
  expect(option).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(input).toHaveFocus();
  expect(input).toHaveAccessibleDescription(/Selected.*Fictional Pearl Facial/);
  expect(procedures.getByRole("heading", { name: "Not saved yet" })).toBeVisible();
  expect(first.queryByRole("button", { name: choiceText(pearlFacial) })).not.toBeInTheDocument();
  await user.click(add);
  const second = within(procedures.getByRole("group", { name: "New procedure 2" }));
  await user.type(second.getByRole("searchbox", { name: "Procedure template" }), "Velvet");
  await user.click(await second.findByRole("button", { name: choiceText(velvetMask) }));
  expect(lookup).toHaveBeenCalledWith("Velvet");
  expect(screen.getByRole("button", { name: "Review & submit" })).toBeDisabled();
  await user.click(add);
  const third = within(procedures.getByRole("group", { name: "New procedure 3" }));
  const saveButton = screen.getByRole("button", { name: "Save draft" });
  expect(procedures.getByText("Choose a procedure for each new row or remove the empty rows before saving.")).toBeVisible();
  expect(saveButton).toBeDisabled();
  await user.click(saveButton);
  expect(save).not.toHaveBeenCalled();
  await user.click(third.getByRole("button", { name: "Remove procedure" }));
  expect(add).toHaveFocus();
  expect(first.getByText(pearlFacial.label)).toBeVisible();
  expect(second.getByText(velvetMask.label)).toBeVisible();
  await user.click(saveButton);
  expect(add).toBeDisabled();
  expect(first.getByRole("button", { name: "Remove procedure" })).toBeDisabled();
  expect(input).toBeDisabled();
  await waitFor(() => expect(save).toHaveBeenCalledWith({
    appointment_ref: REF, expected_version: VERSION, clinical: { procedures: [pearlFacial.id, velvetMask.id] },
  }));
  finishSave();
  expect(await procedures.findByText(pearlFacial.id)).toBeVisible();
  expect(procedures.getByText(velvetMask.id)).toBeVisible();
  expect(procedures.getAllByText("No linked service request.")).toHaveLength(2);
  expect(procedures.getByText(issued.procedure)).toBeVisible();
  expect(procedures.queryByRole("button", { name: "Remove procedure" })).not.toBeInTheDocument();
});

it("selects a full native procedure name by prefix and retains legacy saved text", async () => {
  const name = `Wound${"𠀀".repeat(135)}`;
  const legacy = { id: "LEGACY-ROW", procedure: "Archived <legacy> template", issued: true };
  const row = { id: "SYNTHETIC-ROW", procedure: name, issued: false };
  const save = vi.fn(async ({ request }: { request: Request }) => {
    expect(await request.json()).toMatchObject({ clinical: { procedures: [name] } });
    return reply(withProcedures(legacy, row));
  });
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(withProcedures(legacy))),
    http.get(`${METHOD}procedure_choices`, ({ request }) => new URL(request.url).searchParams.get("search") === "Wound"
      ? choices([{ id: name, label: name }]) : choices([])),
    http.post(`${METHOD}save_linked`, save),
  );
  setup(canonical, "DOC");
  const user = userEvent.setup();
  const procedures = within(await screen.findByRole("region", { name: "Procedures" }));
  expect(procedures.getByText(legacy.procedure)).toBeVisible();
  await user.click(procedures.getByRole("button", { name: "Add procedure" }));
  await user.type(procedures.getByRole("searchbox", { name: "Procedure template" }), "Wound");
  await user.click(await procedures.findByRole("button", { name }));
  expect(procedures.getByText(name)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  const saved = within(procedures.getByRole("region", { name: "Saved procedures" }));
  expect(await saved.findByText(name)).toBeVisible();
  expect(saved.getByText(legacy.procedure)).toBeVisible();
  expect(save).toHaveBeenCalledTimes(1);
});

it("retains staged procedure details without retrying an ambiguous save", async () => {
  const save = vi.fn(() => HttpResponse.error());
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(draft)),
    http.get(`${METHOD}procedure_choices`, () => choices([pearlFacial])),
    http.post(`${METHOD}save_linked`, save),
  );
  setup(canonical, "DOC");
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Add procedure" }));
  await user.click(await screen.findByRole("button", { name: choiceText(pearlFacial) }));
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  expect(await screen.findByRole("heading", { name: "Your procedure changes" })).toBeVisible();
  expect(screen.getByText(pearlFacial.label)).toBeVisible();
  expect(screen.queryByRole("button", { name: /add procedure|remove procedure|save draft|review & submit/i })).not.toBeInTheDocument();
  await user.click(await screen.findByRole("button", { name: "Check encounter status" }));
  expect(save).toHaveBeenCalledTimes(1);
});

it("fails closed when an older linked response omits procedures", async () => {
  const lookup = vi.fn(() => choices([pearlFacial]));
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply({ ...draft, procedures: undefined })),
    http.get(`${METHOD}procedure_choices`, lookup),
  );
  setup(canonical, "DOC");
  expect(await screen.findByText("Procedure records are unavailable here.")).toBeVisible();
  expect(screen.getByText(note.text)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Add procedure" })).not.toBeInTheDocument();
  const submit = screen.getByRole("button", { name: "Review & submit" });
  expect(submit).toBeDisabled();
  expect(submit).toHaveAccessibleDescription(PROCEDURE_REVIEW_REQUIRED);
  expect(lookup).not.toHaveBeenCalled();
});

it("allows an enrolled Doctor to save procedure rows but not submit", async () => {
  const save = vi.fn();
  const submit = vi.fn();
  const saved = withProcedures({ id: "FICTIONAL-PEARL-ROW", procedure: pearlFacial.id, issued: false });
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_for_appointment`, () => reply(draft)),
    http.get(`${METHOD}open_billing_for_appointment`, () => new HttpResponse(null, { status: 417 })),
    http.get(`${METHOD}procedure_choices`, () => choices([pearlFacial])),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      save(await request.json());
      return reply(saved);
    }),
    http.post(`${METHOD}complete_linked`, submit),
  );
  renderWithDataRouter(appRoutes, { initialEntries: [canonical], role: "DOC", sessionMode: "live" });
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Add procedure" }));
  await user.click(await screen.findByRole("button", { name: choiceText(pearlFacial) }));
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  expect(await screen.findByText("No linked service request.")).toBeVisible();
  const action = screen.getByRole("button", { name: "Review & submit" });
  expect(action).toBeDisabled();
  expect(action).toHaveAccessibleDescription(SUBMIT_UNAVAILABLE);
  expectNoDeskLink();
  expect(save).toHaveBeenCalledWith({
    appointment_ref: REF, expected_version: VERSION, clinical: { procedures: [pearlFacial.id] },
  });
  expect(submit).not.toHaveBeenCalled();
});

const enrolledRx = {
  ...prescription, id: "FICTIONAL-GLOW-AFTERCARE-RX", medication: glow.id, drug_code: glowGel.id,
  dosage: "Fictional nightly gel regimen", period: "Fictional aftercare course", dosage_form: "Gel",
};
const enrolledProcedure = { id: "FICTIONAL-PEARL-ORDER-ROW", procedure: pearlFacial.label, issued: false };
const addedProcedure = { id: "FICTIONAL-VELVET-ORDER-ROW", procedure: velvetMask.label, issued: false };
const enrolledDraft = {
  ...withPrescriptions(enrolledRx),
  procedures: { ...emptyProcedures, items: [enrolledProcedure] },
  can_issue: true,
};
const issuedAftercare = (record: typeof enrolledDraft) => ({
  ...record,
  encounter: { ...encounter, modified: "FICTIONAL-AFTERCARE-ISSUED", docstatus: 1 },
  medications: {
    ...emptyMedications,
    items: [{ ...enrolledRx, supported: false, medication_request: "FICTIONAL-GLOW-MEDICATION-REQUEST" }],
  },
  procedures: {
    ...emptyProcedures,
    items: record.procedures.items.map((row) => ({ ...row, issued: true })),
  },
  can_issue: false,
});

function setupEnrolledIssuance() {
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_billing_for_appointment`, () => new HttpResponse(null, { status: 417 })),
  );
  return renderWithDataRouter(appRoutes, { initialEntries: [canonical], role: "DOC", sessionMode: "live" });
}
it("offers completed linked-visit handoff only after a fresh matching native number is verified", async () => {
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  const publish = vi.fn(() => reply({ state: "published", appointment_number: APT, outcome: "created" }));
  server.use(
    http.get(APPOINTMENT_VIEW, async () => {
      await pending;
      return reply({ ...detail, status: "Closed", native_appointment_id: APT });
    }),
    http.get(`${METHOD}open_for_appointment`, () => reply(completed)),
    http.post("/api/method/clinic_ui.api.cashier_billing_handoff.publish", publish),
  );
  setupEnrolledIssuance();
  try {
    expect(await screen.findByText("Submitted", { exact: true })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Publish billing handoff" })).not.toBeInTheDocument();
  } finally {
    release();
  }
  const handoff = await screen.findByRole("region", { name: "Billing handoff" });
  const user = userEvent.setup();
  expect(within(handoff).queryByRole("textbox")).toBeNull();
  await user.click(within(handoff).getByRole("button", { name: "Publish billing handoff" }));
  expect(await within(handoff).findByText(/published to the company billing queue/i)).toBeVisible();
  expect(within(handoff).getByText(APT)).toBeVisible();
  expect(within(handoff).queryByText(REF)).not.toBeInTheDocument();
  expect(publish).toHaveBeenCalledTimes(1);
});
it("reviews the submitted order only on request, without publishing the billing handoff", async () => {
  const issued = issuedAftercare(enrolledDraft);
  const order = issued.medications.items[0]!;
  let verifyAppointment!: () => void;
  const pending = new Promise<void>((resolve) => { verifyAppointment = resolve; });
  const preview = vi.fn();
  const publish = vi.fn(() => reply({ state: "published", appointment_number: APT, outcome: "created" }));
  server.use(
    http.get(APPOINTMENT_VIEW, async () => {
      await pending;
      return reply({ ...detail, status: "Closed", native_appointment_id: APT });
    }),
    http.get(`${METHOD}open_for_appointment`, () => reply(issued)),
    http.post("/api/method/clinic_ui.api.cashier_billing_handoff.publish", publish),
    http.post("/api/method/clinic_ui.api.dispensing.review_release", async ({ request }) => {
      preview(await request.json(), request.headers.get("X-Clinic-Workspace"),
        request.headers.get("X-Clinic-Session-Epoch"), request.headers.get("X-Frappe-CSRF-Token"));
      return reply({
        state: "ready", appointment_number: APT, request: order.medication_request, version: VERSION,
        medication: order.medication, item_code: order.drug_code, recipients: ["pharmacy@example.test"],
      });
    }),
  );
  setupEnrolledIssuance();
  const reviewName = `Review pharmacy access: ${order.medication_request}`;
  try {
    expect(await screen.findByText("Submitted", { exact: true })).toBeVisible();
    expect(screen.queryByRole("button", { name: reviewName })).not.toBeInTheDocument();
  } finally {
    verifyAppointment();
  }
  await screen.findByRole("region", { name: "Billing handoff" });
  const review = await screen.findByRole("button", { name: reviewName });
  expect(preview).not.toHaveBeenCalled();
  await userEvent.setup().click(review);
  expect(await screen.findByText("pharmacy@example.test")).toBeVisible();
  expect(preview.mock.calls).toEqual([[
    { appointment_number: APT, request: order.medication_request }, "DOC", "native-epoch", "native-csrf",
  ]]);
  expect(publish).not.toHaveBeenCalled();
});

it("enrolled issuance requires saving dirty edits and explicitly confirming mixed orders", async () => {
  let current = enrolledDraft;
  const saved = vi.fn();
  const submitted = vi.fn();
  const appointmentView = vi.fn(() => reply({ ...detail, status: "Closed", native_appointment_id: APT }));
  const statusOnly = vi.fn(() => new HttpResponse(null, { status: 403 }));
  const photoPair = vi.fn(() => new HttpResponse(null, { status: 403 }));
  const savedVersion = "FICTIONAL-AFTERCARE-SAVED";
  let release!: () => void;
  const pending = new Promise<void>((resolve) => { release = resolve; });
  server.use(
    http.get(APPOINTMENT_VIEW, appointmentView),
    http.get(`${METHOD}open_for_appointment`, () => reply(current)),
    http.get(`${METHOD}linked_status`, statusOnly),
    http.get("/api/method/clinic_ui.api.lab_reports.list_for_encounter", () => new HttpResponse(null, { status: 403 })),
    http.post("/api/method/clinic_photos.api.visit_photos.read_pair", photoPair),
    http.get(`${METHOD}procedure_choices`, () => choices([velvetMask])),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      saved(await request.json());
      current = {
        ...enrolledDraft, encounter: { ...encounter, modified: savedVersion },
        procedures: { ...emptyProcedures, items: [...enrolledDraft.procedures.items, addedProcedure] },
      };
      return reply(current);
    }),
    http.post(`${METHOD}complete_linked`, async ({ request }) => {
      submitted(await request.json());
      await pending;
      current = issuedAftercare(current);
      return reply({ appointment: APT, encounter: ENC, docstatus: 1 });
    }),
  );
  const page = setupEnrolledIssuance();
  const user = userEvent.setup();
  async function expectSubmittedDetails() {
    expect(await screen.findByText("Submitted")).toBeVisible();
    expect(screen.getAllByText("Issued")).toHaveLength(3);
    expect(screen.getByText("FICTIONAL-GLOW-MEDICATION-REQUEST")).toBeVisible();
    expect(screen.getByText(note.text)).toBeVisible();
    expect(screen.queryByRole("button", { name: /save draft|review & submit|confirm submission|edit note|add clinical note|add prescription|add procedure/i })).not.toBeInTheDocument();
    expect(await screen.findByText("You don’t have access to these lab reports.")).toBeVisible();
    expect(await screen.findByText("View visit photos")).toBeVisible();
  }
  try {
    const submit = await screen.findByRole("button", { name: "Review & submit" });
    expect(submit).toBeEnabled();
    expectNoDeskLink();
    await user.click(screen.getByRole("button", { name: "Add procedure" }));
    await user.click(await screen.findByRole("button", { name: choiceText(velvetMask) }));
    expect(submit).toBeDisabled();
    await user.click(submit);
    expect(screen.queryByRole("button", { name: "Confirm submission" })).not.toBeInTheDocument();
    expect(submitted).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByText("Draft saved.")).toBeVisible();
    expect(submit).toBeEnabled();
    expect(saved.mock.calls).toEqual([[{
      appointment_ref: REF, expected_version: VERSION, clinical: { procedures: [velvetMask.id] },
    }]]);
    expect(submitted).not.toHaveBeenCalled();
    await user.click(submit);
    const review = within(screen.getByRole("group", { name: "Review & submit" }));
    expect(review.getByText(enrolledDraft.medications.items[0]!.drug_code!)).toBeVisible();
    expect(review.getByText(enrolledProcedure.procedure)).toBeVisible();
    expect(review.getByText(addedProcedure.procedure)).toBeVisible();
    expect(screen.getByText("Submitting can issue prescription orders.")).toBeVisible();
    expect(screen.getByText("Submitting can issue procedure requests. It does not mark procedures as performed.")).toBeVisible();
    expectNoDeskLink();
    expect(submitted).not.toHaveBeenCalled();

    const confirm = screen.getByRole("button", { name: "Confirm submission" });
    act(() => { fireEvent.click(confirm); fireEvent.click(confirm); });
    await waitFor(() => expect(submitted).toHaveBeenCalledTimes(1));
    expect(confirm).toBeDisabled();
    expect(screen.queryByText("Submitted")).not.toBeInTheDocument();
    expect(screen.queryByText("Issued")).not.toBeInTheDocument();
    release();
    await expectSubmittedDetails();
    page.unmount();
    appointmentView.mockClear();
    setupEnrolledIssuance();
    await expectSubmittedDetails();
    expect(appointmentView).toHaveBeenCalled();
    expect(photoPair).not.toHaveBeenCalled();
    await user.click(screen.getByText("View visit photos"));
    expect(await screen.findByText("Same-visit photo status is not available here.")).toBeVisible();
    expect(photoPair).toHaveBeenCalledTimes(1);
    expect(statusOnly).not.toHaveBeenCalled();
    expect(saved).toHaveBeenCalledTimes(1);
    expect(submitted.mock.calls).toEqual([[{
      appointment_ref: REF, encounter_id: ENC, expected_version: savedVersion,
    }]]);
  } finally {
    release();
  }
});

it.each([
  ["absent capability", { ...enrolledDraft, can_issue: undefined }, SUBMIT_UNAVAILABLE],
  ["false capability", { ...enrolledDraft, can_issue: false }, SUBMIT_UNAVAILABLE],
  ["incomplete medications", { ...enrolledDraft, can_issue: false, medications: { ...enrolledDraft.medications, complete: false } }, RX_REVIEW_REQUIRED],
  ["unsupported medications", { ...enrolledDraft, can_issue: false, medications: {
    ...enrolledDraft.medications, items: [{ ...enrolledRx, supported: false }],
  } }, "Some saved prescriptions use details Clinic cannot submit for this encounter."],
  ["incomplete procedures", { ...enrolledDraft, can_issue: false, procedures: { ...enrolledDraft.procedures, complete: false } }, PROCEDURE_REVIEW_REQUIRED],
  ["missing procedures", { ...enrolledDraft, can_issue: false, procedures: undefined }, PROCEDURE_REVIEW_REQUIRED],
] as const)("blocks enrolled issuance with %s and explains why in Clinic", async (_name, record, reason) => {
  const submit = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(record)),
    http.post(`${METHOD}complete_linked`, submit),
  );
  setupEnrolledIssuance();
  expect(await screen.findByRole("button", { name: "Save draft" })).toBeVisible();
  const blocked = screen.getByRole("button", { name: "Review & submit" });
  expect(blocked).toBeDisabled();
  expect(blocked).toHaveAccessibleDescription(reason);
  expectNoDeskLink();
  await userEvent.setup().click(blocked);
  expect(screen.queryByRole("button", { name: "Confirm submission" })).not.toBeInTheDocument();
  expect(submit).not.toHaveBeenCalled();
});

it("defers to native submit with restricted display and preserves verified success when details cannot refresh", async () => {
  const post = vi.fn();
  const status = vi.fn(() => reply({ appointment: APT, encounter: ENC, docstatus: 1, modified: VERSION, can_issue: false }));
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => post.mock.calls.length ? new HttpResponse(null, { status: 403 }) : reply({
      ...enrolledDraft, medications: { state: "unavailable", complete: false, items: [], display_items: restrictedMedications },
      procedures: { state: "unavailable", complete: false, items: [] },
    })),
    http.get(`${METHOD}linked_status`, status),
    http.post(`${METHOD}complete_linked`, () => { post(); return reply({ appointment: APT, encounter: ENC, docstatus: 1 }); }),
  );
  setupEnrolledIssuance();
  const user = userEvent.setup();
  const action = await screen.findByRole("button", { name: "Review & submit" });
  expect(action).toBeEnabled();
  await user.click(action);
  const review = within(screen.getByRole("group", { name: "Review & submit" }));
  expect(review.getByText("Some saved orders or details are not shown here. This list is not a complete review.")).toBeVisible();
  expect(review.queryByText("No saved orders are pending.")).not.toBeInTheDocument();
  await user.click(review.getByRole("button", { name: "Confirm submission" }));
  expect(await screen.findByText("Encounter submitted. Visit details couldn’t be refreshed.")).toBeVisible();
  expect(screen.queryByText(note.text)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Review & submit" })).not.toBeInTheDocument();
  expect(status).toHaveBeenCalledTimes(1);
  await user.click(screen.getByRole("button", { name: "Refresh visit details" }));
  await waitFor(() => expect(status).toHaveBeenCalledTimes(2));
  expect(post).toHaveBeenCalledTimes(1);
});

it.each(["submitted", "draft", "wrong encounter", "missing native appointment", "wrong native appointment"] as const)(
  "renders only exact, independently bound submitted status after direct detail denial (%s)", async (result) => {
    const statusRead = vi.fn(() => reply({ appointment: APT, encounter: result === "wrong encounter" ? "OTHER" : ENC,
      docstatus: result === "draft" ? 0 : 1, modified: VERSION, can_issue: false }));
    const post = vi.fn();
    server.use(
      http.get(`${METHOD}open_for_appointment`, () => new HttpResponse(null, { status: 417 })),
      http.get(APPOINTMENT_VIEW, () => reply({
        ...detail, native_appointment_id: result === "missing native appointment" ? undefined :
          result === "wrong native appointment" ? "OTHER" : APT,
      })),
      http.get(`${METHOD}linked_status`, statusRead),
      http.post(`${METHOD}complete_linked`, post),
    );
    setupEnrolledIssuance();
    expect(await screen.findByText(result === "submitted" ? "Encounter submitted. Visit details couldn’t be refreshed." :
      "This encounter is unavailable.")).toBeVisible();
    expect(statusRead).toHaveBeenCalledTimes(result === "missing native appointment" ? 0 : 1);
    expect(screen.queryByRole("button", { name: "Review & submit" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Treatment Plan" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Lab Results" })).not.toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();
  },
);

it("keeps uncertain enrolled issuance locked across remount and never replays it", async () => {
  let current = enrolledDraft;
  const read = vi.fn();
  const submit = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => {
      read();
      return reply(current);
    }),
    http.get(`${METHOD}linked_status`, () => {
      read();
      return reply({ appointment: APT, encounter: ENC, docstatus: current.encounter.docstatus,
        modified: current.encounter.modified, can_issue: current.can_issue });
    }),
    http.post(`${METHOD}complete_linked`, async ({ request }) => {
      submit(await request.json());
      return HttpResponse.error();
    }),
  );
  const page = setupEnrolledIssuance();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Review & submit" }));
  await user.click(screen.getByRole("button", { name: "Confirm submission" }));
  await user.click(await screen.findByRole("button", { name: "Check encounter status" }));
  await waitFor(() => expect(read).toHaveBeenCalledTimes(3));
  expect(await screen.findByText("The encounter still appears as a draft. Submission is not confirmed.")).toBeVisible();
  expect(screen.queryByText("Issued")).not.toBeInTheDocument();
  page.unmount();
  setupEnrolledIssuance();
  const check = await screen.findByRole("button", { name: "Check encounter status" });
  expect(screen.queryByRole("button", { name: /review & submit|confirm submission|save draft/i })).not.toBeInTheDocument();
  current = issuedAftercare(current);
  await user.click(check);
  expect(await screen.findByText("Submitted")).toBeVisible();
  expect(screen.getByText("FICTIONAL-GLOW-MEDICATION-REQUEST")).toBeVisible();
  expect(read).toHaveBeenCalledTimes(6);
  expect(submit.mock.calls).toEqual([[{ appointment_ref: REF, encounter_id: ENC, expected_version: VERSION }]]);
});

it.each([
  { appointment: "OTHER-APPOINTMENT", encounter: ENC, docstatus: 1 },
  { appointment: APT, encounter: "OTHER-ENCOUNTER", docstatus: 1 },
  { appointment: APT, encounter: ENC, docstatus: 0 },
  { appointment: APT, encounter: ENC, docstatus: 1, notes: "unexpected details" },
])("does not report success for an invalid native receipt %j", async (acknowledgement) => {
  const post = vi.fn(() => reply(acknowledgement));
  const status = vi.fn(({ request }: { request: Request }) => {
    expect([...new URL(request.url).searchParams]).toEqual([["appointment_ref", REF], ["encounter_id", ENC]]);
    return reply({ appointment: APT, encounter: ENC, docstatus: 0, modified: VERSION, can_issue: true });
  });
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(enrolledDraft)),
    http.get(`${METHOD}linked_status`, status),
    http.post(`${METHOD}complete_linked`, post),
  );
  setupEnrolledIssuance();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Review & submit" }));
  await user.click(screen.getByRole("button", { name: "Confirm submission" }));
  expect(await screen.findByText("The encounter still appears as a draft. Submission is not confirmed.")).toBeVisible();
  expect(screen.queryByText(/Encounter submitted/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Review & submit" })).not.toBeInTheDocument();
  expect(post).toHaveBeenCalledTimes(1);
  expect(status).toHaveBeenCalledTimes(1);
});

it("keeps an explicit native rejection separate and requires a fresh review before retry", async () => {
  const post = vi.fn(() => new HttpResponse(null, { status: 417 }));
  const status = vi.fn(() => reply({ appointment: APT, encounter: ENC, docstatus: 0, modified: VERSION, can_issue: true }))
    .mockImplementationOnce(() => new HttpResponse(null, { status: 503 }));
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(enrolledDraft)),
    http.get(`${METHOD}linked_status`, status),
    http.post(`${METHOD}complete_linked`, post),
  );
  setupEnrolledIssuance();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Review & submit" }));
  await user.click(screen.getByRole("button", { name: "Confirm submission" }));
  expect(await screen.findByText("Marley rejected this change. Check the current record before trying again.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Review & submit" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Check encounter status" }));
  expect(await screen.findByText("Submission was rejected. The encounter couldn’t be refreshed for another review.")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Check encounter status" }));
  expect(await screen.findByRole("button", { name: "Review & submit" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "Confirm submission" })).not.toBeInTheDocument();
  expect(status).toHaveBeenCalledTimes(2);
  expect(post).toHaveBeenCalledTimes(1);
});

it.each([
  {
    locale: "en", action: "save", code: "PROCEDURE_SESSION_COUNT",
    feedback: "Each procedure row must be for one session. Review the procedure rows before trying again.",
  },
  {
    locale: "th", action: "save", code: "PROCEDURE_SESSION_COUNT",
    feedback: "หัตถการแต่ละรายการต้องเป็นการทำหนึ่งครั้ง ตรวจสอบรายการหัตถการก่อนลองอีกครั้ง",
  },
  {
    locale: "en", action: "save", code: "PROCEDURE_TEMPLATE_UNAVAILABLE",
    feedback: "A procedure template or its linked billing item is no longer eligible or accessible. Check the procedure selection before trying again.",
  },
  {
    locale: "th", action: "save", code: "PROCEDURE_TEMPLATE_UNAVAILABLE",
    feedback: "แบบหัตถการหรือรายการค่าบริการที่เชื่อมไว้ไม่เข้าเงื่อนไขหรือไม่สามารถเข้าถึงได้แล้ว ตรวจสอบหัตถการที่เลือกก่อนลองอีกครั้ง",
  },
  {
    locale: "en", action: "submit", code: "PROCEDURE_ORDER_UNVERIFIED",
    feedback: "Clinic could not verify the linked procedure order. Check the encounter status before trying again.",
  },
  {
    locale: "th", action: "submit", code: "PROCEDURE_ORDER_UNVERIFIED",
    feedback: "Clinic ตรวจสอบยืนยันคำขอหัตถการที่เชื่อมไว้ไม่ได้ ตรวจสอบสถานะการตรวจก่อนลองอีกครั้ง",
  },
  {
    locale: "en", action: "save", code: "PRIVATE_UNKNOWN_CODE",
    feedback: "Marley rejected this change. Check the current record before trying again.",
  },
  {
    locale: "th", action: "submit", code: "PROCEDURE_ORDER_UNVERIFIED", extra: { message: "PRIVATE_BACKEND_TEXT" },
    feedback: "Marley ไม่รับการเปลี่ยนแปลงนี้ กรุณาตรวจสอบข้อมูลล่าสุดก่อนลองอีกครั้ง",
  },
])("shows scoped procedure 417 feedback for $action in $locale ($code)", async ({ locale, action, code, extra, feedback }) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const labels = locale === "th"
    ? { add: "เพิ่มหัตถการ", save: "บันทึกร่าง", review: "ตรวจทานและส่ง", confirm: "ยืนยัน", check: "ตรวจสอบสถานะการตรวจ" }
    : { add: "Add procedure", save: "Save draft", review: "Review & submit", confirm: "Confirm submission", check: "Check encounter status" };
  const post = vi.fn(() => HttpResponse.json({ code, ...extra }, { status: 417 }));
  const status = vi.fn(() => reply({ appointment: APT, encounter: ENC, docstatus: 0, modified: VERSION, can_issue: true }));
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(enrolledDraft)),
    http.get(`${METHOD}procedure_choices`, () => choices([velvetMask])),
    http.get(`${METHOD}linked_status`, status),
    http.post(`${METHOD}${action === "save" ? "save_linked" : "complete_linked"}`, post),
  );
  setupEnrolledIssuance();
  const user = userEvent.setup();
  if (action === "save") {
    await user.click(await screen.findByRole("button", { name: labels.add }));
    await user.click(await screen.findByRole("button", { name: choiceText(velvetMask) }));
    await user.click(screen.getByRole("button", { name: labels.save }));
  } else {
    await user.click(await screen.findByRole("button", { name: labels.review }));
    await user.click(screen.getByRole("button", { name: labels.confirm }));
  }

  expect(await screen.findByText(feedback, { selector: '[role="alert"]' })).toBeVisible();
  expect(screen.queryByText(code)).not.toBeInTheDocument();
  expect(screen.queryByText("PRIVATE_BACKEND_TEXT")).not.toBeInTheDocument();
  expect(status).not.toHaveBeenCalled();
  if (action === "save") {
    expect(screen.getByText(velvetMask.label)).toBeVisible();
    expect(screen.getByRole("button", { name: labels.save })).toBeEnabled();
  } else {
    expect(screen.queryByRole("button", { name: labels.review })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: labels.check }));
    expect(await screen.findByRole("button", { name: labels.review })).toBeEnabled();
    expect(status).toHaveBeenCalledTimes(1);
  }
  expect(post).toHaveBeenCalledTimes(1);
});

it("renders procedure issuance only from the legacy submit response", async () => {
  const row = { id: "FICTIONAL-PEARL-ROW", procedure: pearlFacial.label, issued: false };
  const saved = withProcedures(row);
  const submitted = {
    ...withProcedures({ ...row, issued: true }),
    encounter: { ...encounter, docstatus: 1 },
  };
  const submit = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(submit.mock.calls.length ? submitted : saved)),
    http.post(`${METHOD}complete_linked`, async ({ request }) => {
      submit(await request.json());
      return reply(submitted);
    }),
  );
  setup(canonical, "DOC");
  const user = userEvent.setup();
  const procedures = within(await screen.findByRole("region", { name: "Procedures" }));
  expect(procedures.queryByText("Issued")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Review & submit" }));
  expect(screen.getByText("Submitting can issue procedure requests. It does not mark procedures as performed.")).toBeVisible();
  expect(procedures.getByRole("button", { name: "Add procedure" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Confirm submission" }));
  expect(await procedures.findByText("Issued")).toBeVisible();
  expect(procedures.queryByRole("button", { name: "Add procedure" })).not.toBeInTheDocument();
  expect(submit).toHaveBeenCalledWith({ appointment_ref: REF, expected_version: VERSION, encounter_id: ENC });
});

it("does not turn a denied procedure lookup into a free-text draft", async () => {
  const fallback = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(draft)),
    http.get(`${METHOD}procedure_choices`, () => new HttpResponse(null, { status: 403 })),
    http.get("/api/resource/Clinical%20Procedure%20Template", fallback),
  );
  setup(canonical, "DOC");
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Add procedure" }));
  const input = screen.getByRole("searchbox", { name: "Procedure template" });
  await user.type(input, "Fictional Pearl");
  expect(await screen.findByText("Marley did not allow this lookup.")).toBeVisible();
  await user.keyboard("{Escape}");
  expect(input).toHaveFocus();
  expect(screen.queryByText("Marley did not allow this lookup.")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  expect(fallback).not.toHaveBeenCalled();
});

it("browses Medication, fills a sole linked Item, and saves two distinct pairs together", async () => {
  const saved = vi.fn();
  const itemLookups = vi.fn();
  let finishSave!: () => void;
  const saving = new Promise<void>((resolve) => { finishSave = resolve; });
  const first = { medication: glow.id, drug_code: glowGel.id, dosage: "Daily", period: "5 Days", dosage_form: "Capsule" };
  const second = { medication: veil.id, drug_code: veilCream.id, dosage: "Twice daily", period: "7 Days", dosage_form: "Tablet" };
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(withPrescriptions())),
    http.get(`${METHOD}prescription_choices`, ({ request }) => {
      const params = new URL(request.url).searchParams;
      const medication = params.get("medication");
      expect(params.get("appointment_ref")).toBe(REF);
      itemLookups(medication, params.get("search"));
      return choices(medication === null ? [glow, veil, mist]
        : medication === glow.id ? [glowGel] : medication === veil.id ? [veilGel, veilCream] : []);
    }),
    http.get("/api/resource/Prescription%20Dosage", () => HttpResponse.json({ data: [{ name: "Daily" }, { name: "Twice daily" }] })),
    http.get("/api/resource/Prescription%20Duration", () => HttpResponse.json({ data: [{ name: "5 Days" }, { name: "7 Days" }] })),
    http.get("/api/resource/Dosage%20Form", () => HttpResponse.json({ data: [{ name: "Capsule" }, { name: "Tablet" }] })),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      saved(await request.json());
      await saving;
      return reply(withPrescriptions({ ...prescription, ...first, id: "FICTIONAL-GLOW-RX" },
        { ...prescription, ...second, id: "FICTIONAL-VEIL-RX" }));
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  const add = await screen.findByRole("button", { name: "Add prescription" });
  await user.click(add);
  await user.click(add);
  const firstRow = within(screen.getByRole("group", { name: "New prescription 1" }));
  const secondGroup = screen.getByRole("group", { name: "New prescription 2" });
  const secondRow = within(secondGroup);
  expect(secondGroup).toHaveFocus();
  expect(itemLookups).not.toHaveBeenCalled();
  expect(firstRow.getByRole("searchbox", { name: "Stock item" })).toBeDisabled();
  const medication = firstRow.getByRole("searchbox", { name: "Medication" });
  await user.click(medication);
  const glowOption = await firstRow.findByRole("button", { name: choiceText(glow) });
  expect(medication).toHaveValue("");
  await user.keyboard("{ArrowDown}");
  expect(glowOption).toHaveFocus();
  await user.keyboard("{Enter}");
  expect(await firstRow.findByText(choiceText(glowGel))).toBeVisible();
  expect(medication).toHaveAccessibleDescription(/Selected.*Fictional Glow Aftercare/);
  expect(firstRow.getByRole("searchbox", { name: "Stock item" })).toHaveAccessibleDescription(/Selected.*Fictional Glow Recovery Gel/);
  await user.click(secondRow.getByRole("searchbox", { name: "Medication" }));
  await user.click(await secondRow.findByRole("button", { name: choiceText(veil) }));
  await user.click(secondRow.getByRole("searchbox", { name: "Stock item" }));
  expect(await secondRow.findByRole("button", { name: choiceText(veilGel) })).toBeVisible();
  expect(secondRow.queryByRole("button", { name: choiceText(glowGel) })).not.toBeInTheDocument();
  await user.click(secondRow.getByRole("button", { name: choiceText(veilCream) }));
  for (const [row, fields] of [
    [firstRow, { Dosage: "Daily", Duration: "5 Days", "Dosage form": "Capsule" }],
    [secondRow, { Dosage: "Twice daily", Duration: "7 Days", "Dosage form": "Tablet" }],
  ] as const) {
    for (const [label, option] of Object.entries(fields)) {
      await user.click(row.getByRole("searchbox", { name: label }));
      await user.click(await row.findByRole("button", { name: option }));
    }
  }
  expect(itemLookups).toHaveBeenCalledWith(null, "");
  expect(itemLookups).toHaveBeenCalledWith(glow.id, "");
  expect(itemLookups).toHaveBeenCalledWith(veil.id, "");
  expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
  await user.click(add);
  const extra = within(screen.getByRole("group", { name: "New prescription 3" }));
  await user.click(extra.getByRole("searchbox", { name: "Medication" }));
  await user.click(await extra.findByRole("button", { name: choiceText(mist) }));
  expect(await extra.findByText("No eligible stock items are linked to this medication.")).toBeVisible();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  expect(saved).not.toHaveBeenCalled();
  await user.click(extra.getByRole("button", { name: "Remove prescription" }));
  expect(firstRow.getByText(choiceText(glowGel))).toBeVisible();
  expect(secondRow.getByText(choiceText(veilCream))).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  expect(add).toBeDisabled();
  const lockedItem = firstRow.getByRole("searchbox", { name: "Stock item" });
  expect(lockedItem).toBeDisabled();
  const lookupCount = itemLookups.mock.calls.length;
  await user.click(lockedItem);
  expect(itemLookups).toHaveBeenCalledTimes(lookupCount);
  expect(firstRow.getByRole("button", { name: "Remove prescription" })).toBeDisabled();
  await waitFor(() => expect(saved).toHaveBeenCalledTimes(1));
  finishSave();
  expect(await screen.findByText("Draft saved.")).toBeVisible();
  expect(screen.getByText(glow.id)).toBeVisible();
  expect(screen.getByText(veil.id)).toBeVisible();
  expect(saved.mock.calls).toEqual([[{
    appointment_ref: REF, expected_version: VERSION,
    clinical: { medications: { add: [first, second], edit: [] } },
  }]]);
});

it("ignores a stale linked result and never fills from a filtered or incomplete singleton", async () => {
  let releaseGlow!: () => void;
  const pending = new Promise<void>((resolve) => { releaseGlow = resolve; });
  const started = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(withPrescriptions())),
    http.get(`${METHOD}prescription_choices`, async ({ request }) => {
      const { searchParams } = new URL(request.url);
      const medication = searchParams.get("medication");
      if (medication === glow.id) {
        started();
        await pending;
        return choices([glowGel]);
      }
      if (medication === veil.id) return choices([veilGel], Boolean(searchParams.get("search")));
      return choices([glow, veil]);
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Add prescription" }));
  const medication = screen.getByRole("searchbox", { name: "Medication" });
  await user.click(medication);
  await user.click(await screen.findByRole("button", { name: choiceText(glow) }));
  await waitFor(() => expect(started).toHaveBeenCalled());
  await user.click(medication);
  await user.click(await screen.findByRole("button", { name: choiceText(veil) }));
  const item = screen.getByRole("searchbox", { name: "Stock item" });
  await user.click(item);
  expect(await screen.findByRole("button", { name: choiceText(veilGel) })).toBeVisible();
  expect(item).not.toHaveAccessibleDescription();
  await user.type(item, "Recovery");
  const filtered = await screen.findByRole("button", { name: choiceText(veilGel) });
  expect(item).not.toHaveAccessibleDescription();
  await user.click(filtered);
  await act(async () => { releaseGlow(); await pending; });
  expect(item).toHaveAccessibleDescription(`Selected ${choiceText(veilGel)}`);
  expect(screen.queryByText(choiceText(glowGel))).not.toBeInTheDocument();
});

it("keeps an explicit Item selection when the unfiltered singleton arrives late", async () => {
  let releaseBrowse!: () => void;
  const pending = new Promise<void>((resolve) => { releaseBrowse = resolve; });
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(withPrescriptions())),
    http.get(`${METHOD}prescription_choices`, async ({ request }) => {
      const { searchParams } = new URL(request.url);
      if (searchParams.get("medication") !== veil.id) return choices([veil]);
      if (searchParams.get("search")) return choices([veilCream]);
      await pending;
      return choices([veilGel]);
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  try {
    await user.click(await screen.findByRole("button", { name: "Add prescription" }));
    await user.click(screen.getByRole("searchbox", { name: "Medication" }));
    await user.click(await screen.findByRole("button", { name: choiceText(veil) }));
    const item = screen.getByRole("searchbox", { name: "Stock item" });
    await user.type(item, "Cream");
    await user.click(await screen.findByRole("button", { name: choiceText(veilCream) }));
    releaseBrowse();
    await user.click(item);
    expect(await screen.findByRole("button", { name: choiceText(veilGel) })).toBeVisible();
    expect(item).toHaveAccessibleDescription(`Selected ${choiceText(veilCream)}`);
  } finally {
    releaseBrowse();
  }
});

it("selects native prescription masters, adds to the draft, and submits once with native request readback", async () => {
  const saved = vi.fn();
  const submitted = vi.fn();
  let record = withPrescriptions();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(saved.mock.calls.length ? record : {
      context: { ...context, status: "Checked In" }, encounter: null, notes: { ...notes, items: [] }, medications: emptyMedications,
      procedures: emptyProcedures,
    })),
    http.get(`${METHOD}prescription_choices`, ({ request }) => {
      const params = new URL(request.url).searchParams;
      if (params.get("medication") === glow.id) return choices([glowGel]);
      return choices(params.get("search") === "Glow" ? [glow] : []);
    }),
    http.get("/api/resource/Prescription%20Dosage", () => HttpResponse.json({ data: [{ name: "Daily" }] })),
    http.get("/api/resource/Prescription%20Duration", () => HttpResponse.json({ data: [{ name: "5 Days" }] })),
    http.get("/api/resource/Dosage%20Form", () => HttpResponse.json({ data: [{ name: "Capsule" }] })),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      saved(await request.json());
      record = { ...withPrescriptions({ ...prescription, medication: glow.id, drug_code: glowGel.id }),
        encounter: { ...encounter, modified: "NEW-VERSION" } };
      return reply(record);
    }),
    http.post(`${METHOD}complete_linked`, async ({ request }) => {
      submitted(await request.json());
      record = {
        ...withPrescriptions({ ...prescription, medication: glow.id, drug_code: glowGel.id, supported: false, medication_request: "MR-NATIVE-1" }),
        encounter: { ...encounter, modified: "SUBMITTED-VERSION", docstatus: 1 },
      };
      return reply(record);
    }),
  );
  const page = setup(ROUTES.appointment(REF), "DOC");
  const user = userEvent.setup();
  await user.click(await screen.findByRole("link", { name: "Open encounter" }));
  expect(await screen.findByText("No prescriptions recorded.")).toBeVisible();
  await user.click(await screen.findByRole("button", { name: "Add prescription" }));
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  for (const [label, query, result] of [
    ["Medication", "Glow", choiceText(glow)], ["Dosage", "Dai", "Daily"],
    ["Duration", "Days", "5 Days"], ["Dosage form", "Cap", "Capsule"],
  ] as const) {
    await user.type(screen.getByRole("searchbox", { name: label }), query);
    await user.click(await screen.findByRole("button", { name: result }));
  }
  expect(saved).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  expect(await screen.findByText("No linked medication request.")).toBeVisible();
  expect(page.router.state.location.pathname + page.router.state.location.search).toBe(canonical);
  expect(saved.mock.calls).toEqual([[{
    appointment_ref: REF, expected_version: null, clinical: {
      medications: { add: [{ medication: glow.id, drug_code: glowGel.id, dosage: "Daily", period: "5 Days", dosage_form: "Capsule" }], edit: [] },
    },
  }]]);
  expect(screen.queryByText("MR-NATIVE-1")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Review & submit" }));
  expect(screen.getByText("Submitting can issue prescription orders.")).toBeVisible();
  const confirm = screen.getByRole("button", { name: "Confirm submission" });
  act(() => { fireEvent.click(confirm); fireEvent.click(confirm); });
  expect(await screen.findByText("MR-NATIVE-1")).toBeVisible();
  expect(screen.getByText("Issued")).toBeVisible();
  expect(submitted.mock.calls).toEqual([[{ appointment_ref: REF, encounter_id: ENC, expected_version: "NEW-VERSION" }]]);
  page.unmount();
  setup(canonical);
  expect(await screen.findByText("MR-NATIVE-1")).toBeVisible();
  expect(screen.queryByRole("button", { name: /Add prescription|Edit dosage/ })).not.toBeInTheDocument();
  expect(submitted).toHaveBeenCalledTimes(1);
});

it("edits only the exact prescription child dosage links and preserves the Item and other rows", async () => {
  const nonstandard: LinkedMedication = { ...prescription, id: "RX-OTHER", drug_code: "ITEM-OTHER", supported: false,
    details: { ...prescription.details, comment: "Native as-needed instruction", interval: 8, interval_uom: "Hour", dosage_by_interval: 1 } };
  const saved = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(withPrescriptions(nonstandard, prescription))),
    http.get("/api/resource/Prescription%20Dosage", () => HttpResponse.json({ data: [{ name: "Twice daily" }] })),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      saved(await request.json());
      return reply(withPrescriptions(nonstandard, { ...prescription, dosage: "Twice daily" }));
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  expect(await screen.findByText("Native as-needed instruction")).toBeVisible();
  expect(screen.getByText("8 Hour")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Edit dosage for RX-OTHER" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Edit dosage for RX-ROW" }));
  expect(screen.queryByRole("searchbox", { name: "Stock item" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  await user.type(screen.getByRole("searchbox", { name: "Dosage" }), "Twice");
  await user.click(await screen.findByRole("button", { name: "Twice daily" }));
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  expect(await screen.findByText("Draft saved.")).toBeVisible();
  expect(saved.mock.calls).toEqual([[{
    appointment_ref: REF, expected_version: VERSION, clinical: {
      medications: { add: [], edit: [{ id: "RX-ROW", dosage: "Twice daily", period: "5 Days", dosage_form: "Capsule" }] },
    },
  }]]);
  expect(screen.getByText("ITEM-1")).toBeVisible();
  expect(screen.getByText("ITEM-OTHER")).toBeVisible();
});

it.each(["unavailable", "truncated"] as const)("does not present %s prescription data as an empty list", async (state) => {
  const medications = state === "unavailable" ? { state, complete: false, items: [] } :
    { state: "available", complete: false, items: [prescription] };
  server.use(http.get(`${METHOD}open_for_appointment`, () => reply({ ...draft, medications })));
  const posts = postSpy();
  try {
    setup(canonical);
    expect(await screen.findByText(state === "unavailable" ? "Prescription records are unavailable here." :
      "Only the first 100 prescription rows are shown.")).toBeVisible();
    expect(screen.queryByText("No prescriptions recorded.")).not.toBeInTheDocument();
    if (state === "unavailable") expect(screen.queryByRole("button", { name: "Add prescription" })).not.toBeInTheDocument();
    else expect(screen.getByText("ITEM-1")).toBeVisible();
    const submit = screen.getByRole("button", { name: "Review & submit" });
    expect(submit).toBeDisabled();
    expect(submit).toHaveAccessibleDescription(RX_REVIEW_REQUIRED);
    expect(screen.queryByRole("button", { name: "Confirm submission" })).not.toBeInTheDocument();
    expectNoDeskLink();
    expect(posts.posts).toEqual([]);
  } finally {
    posts.stop();
  }
});

it("blocks prescription save when replacement text has not been selected and restores the baseline on cancel", async () => {
  const posts = postSpy();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(withPrescriptions(prescription))),
    http.get("/api/resource/Prescription%20Duration", () => HttpResponse.json({ data: [{ name: "7 Days" }] })),
    http.get("/api/resource/Prescription%20Dosage", () => HttpResponse.json({ data: [{ name: "Twice daily" }] })),
  );
  try {
    setup(canonical);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Edit dosage for RX-ROW" }));
    await user.type(screen.getByRole("searchbox", { name: "Duration" }), "7 Days");
    await user.click(await screen.findByRole("button", { name: "7 Days" }));
    expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
    await user.type(screen.getByRole("searchbox", { name: "Dosage" }), "Twice");
    expect(await screen.findByRole("button", { name: "Twice daily" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Cancel prescription changes" }));
    await user.click(screen.getByRole("button", { name: "Edit dosage for RX-ROW" }));
    expect(screen.getAllByText("Daily")).toHaveLength(2);
    expect(screen.getAllByText("5 Days")).toHaveLength(2);
    expect(screen.queryByText("7 Days")).not.toBeInTheDocument();
    expect(posts.posts).toEqual([]);
  } finally {
    posts.stop();
  }
});

it("keeps blocked prescription review in Clinic when an encounter id contains route delimiters", async () => {
  const id = "ENC?native#exact";
  server.use(http.get(`${METHOD}open_for_appointment`, () => reply({
    ...draft, encounter: { ...encounter, id },
    medications: { state: "unavailable", complete: false, items: [] },
  })));
  const { router } = setup(ROUTES.linkedVisit(REF, id), "DOC");
  const submit = await screen.findByRole("button", { name: "Review & submit" });
  expect(submit).toBeDisabled();
  expect(submit).toHaveAccessibleDescription(RX_REVIEW_REQUIRED);
  expectNoDeskLink();
  expect(router.state.location.pathname).toBe(ROUTES.visit(id));
});

it("shows denied prescription lookup honestly without a fallback catalog or free-text selection", async () => {
  const posts = postSpy();
  const lookup = vi.fn();
  const fallback = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(withPrescriptions())),
    http.get(`${METHOD}prescription_choices`, () => {
      lookup();
      return new HttpResponse(null, { status: 403 });
    }),
    http.get("/api/resource/Item", () => {
      fallback();
      return new HttpResponse(null, { status: 403 });
    }),
  );
  try {
    setup(canonical);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Add prescription" }));
    const picker = screen.getByRole("searchbox", { name: "Medication" });
    expect(lookup).not.toHaveBeenCalled();
    await user.click(picker);
    expect(await screen.findByText("Marley did not allow this lookup.")).toBeVisible();
    expect(lookup).toHaveBeenCalledTimes(1);
    expect(fallback).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: /ITEM-/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
    expect(posts.posts).toEqual([]);
  } finally {
    posts.stop();
  }
});

it("keeps prescription input recoverable after a lost save, even if readback matches", async () => {
  const saved = vi.fn();
  const opened = vi.fn();
  let record = withPrescriptions(prescription);
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => { opened(); return reply(record); }),
    http.get("/api/resource/Prescription%20Duration", () => HttpResponse.json({ data: [{ name: "7 Days" }] })),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      saved(await request.json());
      record = { ...withPrescriptions({ ...prescription, period: "7 Days" }), encounter: { ...encounter, modified: "NEW-VERSION" } };
      return HttpResponse.error();
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit dosage for RX-ROW" }));
  await user.type(screen.getByRole("searchbox", { name: "Duration" }), "7 Days");
  await user.click(await screen.findByRole("button", { name: "7 Days" }));
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  expect(await screen.findByText("Your prescription changes")).toBeVisible();
  expect(screen.getByText("RX-ROW")).toBeVisible();
  expect(screen.getByText("7 Days")).toBeVisible();
  await user.click(await screen.findByRole("button", { name: "Check encounter status" }));
  await waitFor(() => expect(opened).toHaveBeenCalledTimes(3));
  expect(screen.queryByText("Draft saved.")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Save draft" })).not.toBeInTheDocument();
  expect(saved).toHaveBeenCalledTimes(1);
});

it.each([
  { state: "unavailable", complete: true, items: [] },
  { state: "available", complete: true, items: [prescription, prescription] },
])("rejects contradictory prescription projection %# instead of exposing actions", async (medications) => {
  server.use(http.get(`${METHOD}open_for_appointment`, () => reply({ ...draft, medications })));
  setup(canonical);
  expect(await screen.findByText("Encounter could not be loaded.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Add prescription" })).not.toBeInTheDocument();
});

it.each([
  ["en", "Open encounter", "The patient must be checked in before you can open an encounter."],
  ["th", "เปิดการตรวจ", "ต้องเช็กอินผู้ป่วยก่อนเปิดการตรวจ"],
] as const)("explains the check-in prerequisite in %s without opening a linked read", async (locale, launch, message) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const linked = vi.fn(() => reply(draft));
  server.use(
    http.get(APPOINTMENT_VIEW, () => reply({ ...detail, status: "Scheduled" })),
    http.get(`${METHOD}open_for_appointment`, linked),
  );
  setup(ROUTES.appointment(REF), "DOC");
  expect(await screen.findByText("Scheduled")).toBeVisible();
  expect(screen.queryByRole("link", { name: launch })).not.toBeInTheDocument();
  expect(screen.getByText(message)).toBeVisible();
  expect(linked).not.toHaveBeenCalled();
});

it.each(["Open", "Confirmed", "Cancelled", "No Show", "Checked Out", "Other"])(
  "does not offer launch or prescribe check-in for unsupported status %s", async (status) => {
    server.use(http.get(APPOINTMENT_VIEW, () => reply({ ...detail, status })));
    setup(ROUTES.appointment(REF), "DOC");
    expect(await screen.findByText(status, { selector: "dd" })).toBeVisible();
    expect(screen.queryByRole("link", { name: "Open encounter" })).not.toBeInTheDocument();
    expect(screen.getByText("An encounter cannot be opened from this appointment status.")).toBeVisible();
  },
);

it.each([true, false, undefined] as const)("shows the launch according to the authoritative is_fixture=%s flag", async (is_fixture) => {
  const { encounter_launch_policy, ...withoutPolicy } = detail;
  server.use(http.get(APPOINTMENT_VIEW, () => reply({
    ...withoutPolicy, is_fixture, ...(is_fixture === false ? { encounter_launch_policy } : {}),
  })));
  setup(ROUTES.appointment(REF), "DOC");
  expect(await screen.findByTestId("appointment-reference")).toBeVisible();
  if (is_fixture !== false) expect(screen.queryByRole("link", { name: "Open encounter" })).not.toBeInTheDocument();
  else expect(screen.getByRole("link", { name: "Open encounter" })).toBeVisible();
});

it("shows no linked launch on a full native detail in the Reception workspace", async () => {
  setup(ROUTES.appointment(REF));
  expect(await screen.findByTestId("appointment-reference")).toBeVisible();
  expect(screen.queryByRole("link", { name: "Open encounter" })).not.toBeInTheDocument();
});

it("keeps a limited Reception detail read-only even when the patient is checked in", async () => {
  const linked = vi.fn(() => reply(draft));
  server.use(
    http.get(APPOINTMENT_VIEW, () => reply({
      appointment_id: REF, appointment_date: detail.appointment_date, appointment_time: detail.appointment_time,
      patient_number: "HLC-PAT-2026-00001", patient_display_name: "Reception patient", status: "Checked In",
      modified: VERSION, can_reschedule: false, can_checkin: false,
    })),
    http.get(`${METHOD}open_for_appointment`, linked),
  );
  setup(ROUTES.appointment(REF));
  expect(await screen.findByText("Reception patient")).toBeVisible();
  expect(screen.queryByRole("link", { name: "Open encounter" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /check in|reschedule|cancel appointment|no-show/i })).not.toBeInTheDocument();
  expect(linked).not.toHaveBeenCalled();
});

it("keeps a denied Doctor appointment detail out of the encounter workflow", async () => {
  const linked = vi.fn(() => reply(draft));
  server.use(
    http.get(APPOINTMENT_VIEW, () => new HttpResponse(null, { status: 403 })),
    http.get(`${METHOD}open_for_appointment`, linked),
  );
  setup(ROUTES.appointment(REF), "DOC");
  expect(await screen.findByText("Your account does not have permission for this action.")).toBeVisible();
  expect(screen.queryByRole("link", { name: "Open encounter" })).not.toBeInTheDocument();
  expect(linked).not.toHaveBeenCalled();
});

it.each([
  ["Checked In", 403, "Permission denied", false],
  ["Closed", 417, "This encounter is unavailable.", false],
  ["Checked In", 503, "The service is unavailable. Try again.", true],
] as const)("uses the native GET, not %s status, to handle HTTP %i", async (status, code, message, retry) => {
  const linked = vi.fn(() => HttpResponse.json({ exception: "Private diagnostic" }, { status: code }));
  const posts = postSpy();
  try {
    server.use(
      http.get(APPOINTMENT_VIEW, () => reply({ ...detail, status })),
      http.get(`${METHOD}open_for_appointment`, linked),
    );
    const page = setup(ROUTES.appointment(REF), "DOC");
    const launch = await screen.findByRole("link", { name: "Open encounter" });
    expect(linked).not.toHaveBeenCalled();
    await userEvent.setup().click(launch);
    expect(await screen.findByText(message)).toBeVisible();
    expect(page.router.state.location.pathname + page.router.state.location.search).toBe(ROUTES.linkedVisit(REF));
    expect(linked).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("Private diagnostic")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save draft" })).not.toBeInTheDocument();
    if (retry) expect(screen.getByRole("button", { name: "Try again" })).toBeVisible();
    else expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(posts.posts).toEqual([]);
  } finally {
    posts.stop();
  }
});

it.each([
  [417, "This encounter is unavailable."],
  [403, "Permission denied"],
] as const)("keeps direct launch blocked on HTTP %i without a speculative appointment read", async (status, message) => {
  const linked = vi.fn(() => new HttpResponse(null, { status }));
  const appointment = vi.fn(() => reply({ ...detail, status: "Scheduled" }));
  server.use(
    http.get(APPOINTMENT_VIEW, appointment),
    http.get(`${METHOD}open_for_appointment`, linked),
  );
  setup(ROUTES.linkedVisit(REF), "DOC");
  expect(await screen.findByText(message)).toBeVisible();
  expect(linked).toHaveBeenCalledTimes(1);
  expect(appointment).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "Save draft" })).not.toBeInTheDocument();
});

it("starts from appointment detail, saves, reopens the same draft, and completes it once", async () => {
  let current: unknown = { context: { ...context, status: "Checked In" }, encounter: null, notes: { ...notes, items: [] }, medications: emptyMedications };
  let status = "Checked In";
  const opened = vi.fn();
  const saved = vi.fn();
  const submitted = vi.fn();
  let finish!: () => void;
  const blocked = new Promise<void>((resolve) => { finish = resolve; });
  server.use(
    http.get(APPOINTMENT_VIEW, () => reply({ ...detail, status })),
    http.get(`${METHOD}open_for_appointment`, ({ request }) => {
      opened(new URL(request.url).searchParams.get("appointment_ref"));
      return reply(current);
    }),
    http.get("/api/resource/Complaint", () => HttpResponse.json({ data: [{ name: "Pain" }] })),
    http.get("/api/resource/Diagnosis", () => HttpResponse.json({ data: [{ name: "D-1" }] })),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      saved(await request.json(), request.headers.get("X-Frappe-CSRF-Token"));
      current = draft;
      status = "Closed";
      return reply(current);
    }),
    http.post(`${METHOD}complete_linked`, async ({ request }) => {
      submitted(await request.json());
      await blocked;
      current = completed;
      return reply(current);
    }),
  );
  const user = userEvent.setup();
  const page = setup(ROUTES.appointment(REF), "DOC");
  const launch = await screen.findByRole("link", { name: "Open encounter" });
  expect(launch.getAttribute("href")).not.toContain(`/visits/${REF}`);
  expect(opened).not.toHaveBeenCalled();
  await user.click(launch);
  expect(await screen.findByText(APT)).toBeVisible();
  expect(opened).toHaveBeenCalledWith(REF);
  expect(saved).not.toHaveBeenCalled();
  await user.type(screen.getByRole("searchbox", { name: "Symptoms" }), "Pain");
  await user.click(await screen.findByRole("button", { name: "Pain" }));
  await user.type(screen.getByRole("searchbox", { name: "Diagnoses" }), "D-1");
  await user.click(await screen.findByRole("button", { name: "D-1" }));
  const composer = screen.getByRole("textbox", { name: "Visit narrative" });
  expect(composer).toHaveAccessibleDescription(/History.*Examination.*Plan.*Follow-up/);
  expect(screen.getByText("More details").closest("details")).not.toHaveAttribute("open");
  expect(screen.queryByRole("textbox", { name: /encounter comment/i })).not.toBeInTheDocument();
  expect(screen.getByRole("searchbox", { name: "Symptoms" }).closest(".visit-preview-fields"))
    .toBe(screen.getByRole("searchbox", { name: "Diagnoses" }).closest(".visit-preview-fields"));
  await user.type(composer, note.text);
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  expect(await screen.findByText(note.text)).toBeVisible();
  expect(saved).toHaveBeenCalledWith({
    appointment_ref: REF, expected_version: null,
    clinical: { symptoms: ["Pain"], diagnoses: ["D-1"], note: { id: null, modified: null, text: note.text } },
  }, "native-csrf");
  expect(page.router.state.location.pathname + page.router.state.location.search).toBe(canonical);
  await act(async () => page.router.navigate(ROUTES.appointment(REF)));
  expect(await screen.findByText("Closed", { selector: "dd" })).toBeVisible();
  await user.click(await screen.findByRole("link", { name: "Open encounter" }));
  expect(await screen.findByText(note.text)).toBeVisible();
  expect(page.router.state.location.pathname + page.router.state.location.search).toBe(canonical);
  await user.click(screen.getByRole("button", { name: "Review & submit" }));
  const confirm = screen.getByRole("button", { name: "Confirm submission" });
  act(() => {
    fireEvent.click(confirm);
    fireEvent.click(confirm);
  });
  await waitFor(() => expect(submitted).toHaveBeenCalledTimes(1));
  expect(submitted).toHaveBeenCalledWith({ appointment_ref: REF, encounter_id: ENC, expected_version: VERSION });
  expect(screen.getByRole("button", { name: "Confirm submission" })).toBeDisabled();
  finish();
  expect(await screen.findByText("Submitted")).toBeVisible();
  expect(screen.queryByRole("button", { name: /review & submit|confirm submission|save draft/i })).not.toBeInTheDocument();
  expect(page.router.state.location.pathname + page.router.state.location.search).toBe(canonical);
  page.unmount();
  setup(canonical);
  expect(await screen.findByText("Submitted")).toBeVisible();
  expect(screen.getByText(note.text)).toBeVisible();
  expect(screen.getByText("Pain")).toBeVisible();
  expect(screen.getByText("D-1")).toBeVisible();
});

it.each(["mismatch", "malformed", "denied", "duplicate ref", "wrong appointment"] as const)("stops before actions for %s context", async (reason) => {
  const get = vi.fn();
  server.use(http.get(`${METHOD}open_for_appointment`, () => {
    get();
    if (reason === "denied") return new HttpResponse(null, { status: 403 });
    if (reason === "malformed") return reply({ encounter });
    if (reason === "wrong appointment") return reply(draft);
    return reply({ ...draft, encounter: { ...encounter, id: "WRONG-ID" } });
  }));
  setup(reason === "duplicate ref" ? `${canonical}&appointment_ref=APT-OTHER` :
    reason === "wrong appointment" ? `${ROUTES.visit(ENC)}?appointment_ref=APT-OTHER` : canonical);
  expect(await screen.findByText(reason === "denied" ? "Permission denied" : "Encounter could not be loaded.")).toBeVisible();
  expect(screen.queryByText("WRONG-ID")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Save draft" })).not.toBeInTheDocument();
  if (reason === "duplicate ref") expect(get).not.toHaveBeenCalled();
});

it("treats the bare launch-segment docname as a native encounter read", async () => {
  const read = vi.fn();
  const linked = vi.fn();
  server.use(
    http.get(`${METHOD}view`, ({ request }) => {
      read(new URL(request.url).searchParams.get("encounter_id"));
      return reply({
        id: "appointment", patientId: PAT, patientName: "Saved Patient", practitioner: context.practitioner,
        encounterDate: null, docstatus: 0, symptoms: ["Native symptom"], diagnoses: [],
      });
    }),
    http.get(`${METHOD}open_for_appointment`, () => {
      linked();
      return reply(draft);
    }),
  );
  setup(ROUTES.visit("appointment"));
  expect(await screen.findByRole("heading", { name: "Saved Patient" })).toBeVisible();
  expect(read).toHaveBeenCalledExactlyOnceWith("appointment");
  expect(linked).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "Save draft" })).not.toBeInTheDocument();
});

it("lets Frappe decide linked encounter access without adding a clinic role gate", async () => {
  const get = vi.fn();
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("PHA", {})),
    http.get(`${METHOD}open_for_appointment`, () => {
      get();
      return reply(completed);
    }),
  );
  setup(canonical, "PHA");
  expect(await screen.findByText("Submitted")).toBeVisible();
  expect(get).toHaveBeenCalledTimes(1);
  expect(screen.queryByTestId("role-guard-denied")).not.toBeInTheDocument();
});

it.each(["DOC", "REC", "PHA"] as const)(
  "never loads or renders legacy finance panels for %s on a native linked visit",
  async (role) => {
    const billingReads = vi.fn();
    const previews = vi.fn();
    server.use(
      http.get(NATIVE_BOOTSTRAP, () => nativeSession(role, { "read.patient": "enabled", "read.appointment": "read_only" })),
      http.get(`${METHOD}open_for_appointment`, () => reply(draft)),
      http.get(BILLING_PREVIEW, previews),
      http.get(NOTE_READ, ({ request }) => {
        const doctype = new URL(request.url).searchParams.get("doctype");
        if (doctype === "Patient Appointment" || doctype === "Patient") billingReads(doctype);
        return reply({});
      }),
    );
    setup(canonical, role);
    expect(await screen.findByRole("heading", { name: PAT })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Visit invoice" })).not.toBeInTheDocument();
    expect(billingReads).not.toHaveBeenCalled();
    expect(previews).not.toHaveBeenCalled();
  },
);

it.each(["submitted", "draft", "unavailable"] as const)("reconciles a lost submit response with a %s GET", async (result) => {
  const get = vi.fn();
  const post = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => {
      get();
      if (!post.mock.calls.length || result === "draft") return reply(draft);
      return result === "submitted" ? reply(completed) : new HttpResponse(null, { status: 503 });
    }),
    http.post(`${METHOD}complete_linked`, () => {
      post();
      return HttpResponse.error();
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Review & submit" }));
  await user.click(screen.getByRole("button", { name: "Confirm submission" }));
  if (result === "submitted") expect(await screen.findByText("Submitted")).toBeVisible();
  else if (result === "draft") {
    expect(await screen.findByText("The encounter still appears as a draft. Submission is not confirmed.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Review & submit" })).not.toBeInTheDocument();
  } else {
    expect(await screen.findByRole("button", { name: "Check encounter status" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Review & submit" })).not.toBeInTheDocument();
  }
  expect(get).toHaveBeenCalledTimes(2);
  expect(post).toHaveBeenCalledTimes(1);
});

it("keeps an ambiguous submit locked through repeated draft reads until a delayed commit appears", async () => {
  let current = draft;
  const get = vi.fn();
  const post = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => {
      get();
      return reply(current);
    }),
    http.post(`${METHOD}complete_linked`, () => {
      post();
      return HttpResponse.error();
    }),
  );
  const page = setup(canonical);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Review & submit" }));
  await user.click(screen.getByRole("button", { name: "Confirm submission" }));
  let check = await screen.findByRole("button", { name: "Check encounter status" });
  await user.click(check);
  await waitFor(() => expect(get).toHaveBeenCalledTimes(3));
  check = await screen.findByRole("button", { name: "Check encounter status" });
  expect(screen.queryByRole("button", { name: /review & submit|confirm submission|save draft/i })).not.toBeInTheDocument();
  page.unmount();
  setup(canonical);
  check = await screen.findByRole("button", { name: "Check encounter status" });
  expect(screen.queryByRole("button", { name: "Review & submit" })).not.toBeInTheDocument();
  current = completed;
  await user.click(check);
  expect(await screen.findByText("Submitted")).toBeVisible();
  expect(screen.getByText(note.text)).toBeVisible();
  expect(get).toHaveBeenCalledTimes(5);
  expect(post).toHaveBeenCalledTimes(1);
});

it("distinguishes a write explicitly rejected by Frappe from a lost submit response", async () => {
  const get = vi.fn();
  const post = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => {
      get();
      return reply(draft);
    }),
    http.post(`${METHOD}complete_linked`, () => {
      post();
      return new HttpResponse(null, { status: 417 });
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Review & submit" }));
  await user.click(screen.getByRole("button", { name: "Confirm submission" }));
  expect(await screen.findByText("Marley rejected this change. Check the current record before trying again.")).toBeVisible();
  expect(get).toHaveBeenCalledTimes(1);
  await user.click(screen.getByRole("button", { name: "Check encounter status" }));
  expect(await screen.findByRole("button", { name: "Review & submit" })).toBeEnabled();
  expect(get).toHaveBeenCalledTimes(2);
  expect(post).toHaveBeenCalledTimes(1);
});

it("creates a symptom once in the shared catalog and saves the combined selection only via Save draft", async () => {
  const created = vi.fn();
  const saved = vi.fn();
  let finishCreate!: () => void;
  const pending = new Promise<void>((resolve) => { finishCreate = resolve; });
  const name = "Dry eyes";
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(draft)),
    http.get("/api/resource/Complaint", ({ request }) => {
      const filters = new URL(request.url).searchParams.get("filters");
      return HttpResponse.json({ data: filters?.includes("Itching") ? [{ name: "Itching" }] : [] });
    }),
    http.post("/api/resource/Complaint", async ({ request }) => {
      created(await request.json(), request.headers.get("X-Frappe-CSRF-Token"));
      await pending;
      return HttpResponse.json({ data: { doctype: "Complaint", name, complaints: name } });
    }),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      saved(await request.json());
      return reply({ ...draft, encounter: { ...encounter, modified: "NEW-VERSION", symptoms: ["Pain", "Itching", name] } });
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  const input = await screen.findByRole("searchbox", { name: "Symptoms" });
  fireEvent.change(input, { target: { value: "Itching" } });
  await user.click(await screen.findByRole("button", { name: "Itching" }));
  fireEvent.change(input, { target: { value: `  ${name}  ` } });
  const create = await screen.findByRole("button", { name: "Create symptom" });
  expect(screen.getByText(/added to the shared symptom catalog/)).toBeVisible();
  await user.dblClick(create);
  await waitFor(() => expect(created.mock.calls).toEqual([[{ complaints: name }, "native-csrf"]]));
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  expect(saved).not.toHaveBeenCalled();
  finishCreate();
  expect(await screen.findByRole("button", { name: `Remove ${name}` })).toBeVisible();
  expect(screen.getByRole("button", { name: "Remove Pain" })).toBeVisible();
  expect(screen.getByRole("button", { name: "Remove Itching" })).toBeVisible();
  expect(saved).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() => expect(saved.mock.calls).toEqual([[{
    appointment_ref: REF, expected_version: VERSION, clinical: { symptoms: ["Pain", "Itching", name] },
  }]]));
  expect(created).toHaveBeenCalledTimes(1);
});

it.each([
  ["denied Complaint lookup", "Symptoms", "Dry eyes", 403, [], "Marley did not allow this lookup."],
  ["already-selected exact symptom", "Symptoms", "pain", 200, [{ name: "Pain" }], "No matching terms."],
  ["empty Diagnosis lookup", "Diagnoses", "Dry eyes", 200, [], "No matching terms."],
] as const)("does not offer Create symptom for %s", async (_, label, text, status, data, message) => {
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(draft)),
    http.get(`/api/resource/${label === "Symptoms" ? "Complaint" : "Diagnosis"}`, () => HttpResponse.json({ data }, { status })),
  );
  setup(canonical);
  fireEvent.change(await screen.findByRole("searchbox", { name: label }), { target: { value: text } });
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Create symptom" })).not.toBeInTheDocument();
});

it.each([
  ["denied write", () => new HttpResponse(null, { status: 403 }), "Marley did not allow this action."],
  ["validation", () => HttpResponse.json({ exc_type: "ValidationError" }, { status: 417 }), "Marley did not create this symptom."],
  ["duplicate", () => HttpResponse.json({ exc_type: "DuplicateEntryError" }, { status: 409 }), "Marley did not create this symptom."],
  ["lost response", () => HttpResponse.error(), "Could not confirm whether Marley created this symptom."],
  ["wrong docname", () => HttpResponse.json({ data: { doctype: "Complaint", name: "Other", complaints: "Dry eyes" } }), "Could not confirm whether Marley created this symptom."],
  ["wrong doctype", () => HttpResponse.json({ data: { doctype: "Diagnosis", name: "Dry eyes", complaints: "Dry eyes" } }), "Could not confirm whether Marley created this symptom."],
  ["wrong complaints field", () => HttpResponse.json({ data: { doctype: "Complaint", name: "Dry eyes", complaints: "Other" } }), "Could not confirm whether Marley created this symptom."],
] as const)("does not add or retry a symptom after %s", async (_, response, message) => {
  const created = vi.fn();
  const saved = vi.fn();
  let catalogHasSymptom = false;
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(draft)),
    http.get("/api/resource/Complaint", () => HttpResponse.json({ data: catalogHasSymptom ? [{ name: "Dry eyes" }] : [] })),
    http.post("/api/resource/Complaint", () => {
      created();
      return response();
    }),
    http.post(`${METHOD}save_linked`, () => {
      saved();
      return reply(draft);
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  const input = await screen.findByRole("searchbox", { name: "Symptoms" });
  fireEvent.change(input, { target: { value: "Dry eyes" } });
  await user.click(await screen.findByRole("button", { name: "Create symptom" }));
  expect(await screen.findByText(message, { exact: false })).toHaveAttribute("role", "alert");
  expect(input).toHaveValue("Dry eyes");
  expect(screen.getByRole("button", { name: "Remove Pain" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Remove Dry eyes" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Create symptom" })).not.toBeInTheDocument();
  if (message !== "Marley did not allow this action.") {
    await user.click(screen.getByRole("button", { name: "Search again" }));
    expect(await screen.findByText("No matching terms.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Create symptom" })).not.toBeInTheDocument();
    catalogHasSymptom = true;
    await user.click(screen.getByRole("button", { name: "Search again" }));
    expect(await screen.findByRole("button", { name: "Dry eyes" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Remove Dry eyes" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Dry eyes" }));
    expect(screen.getByRole("button", { name: "Remove Dry eyes" })).toBeVisible();
  }
  expect(created).toHaveBeenCalledTimes(1);
  expect(saved).not.toHaveBeenCalled();
});

it("preserves coded changes and note input even when a delayed read matches the ambiguous save", async () => {
  const changedVersion = "2026-11-20 09:45:00.000001";
  const noteText = "New follow-up instructions.";
  let current = draft;
  const get = vi.fn();
  const save = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => {
      get();
      return reply(current);
    }),
    http.get("/api/resource/Complaint", () => HttpResponse.json({ data: [{ name: "Itching" }] })),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      save(await request.json());
      return HttpResponse.error();
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  await user.type(await screen.findByRole("searchbox", { name: "Symptoms" }), "Itching");
  await user.click(await screen.findByRole("button", { name: "Itching" }));
  await user.click(screen.getByRole("button", { name: "Edit note NOTE-1" }));
  const editable = screen.getByRole("textbox", { name: "Visit narrative" });
  await user.clear(editable);
  await user.type(editable, noteText);
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  expect(await screen.findByText("The save is not confirmed. Your changes are shown below so you can copy them if needed.")).toBeVisible();
  let input = screen.getByRole("textbox", { name: "Visit narrative" });
  expect(input).toHaveValue(noteText);
  expect(input).toHaveAttribute("readonly");
  expect(screen.getByText("Itching")).toBeVisible();
  expect(screen.queryByRole("button", { name: /save draft|review & submit/i })).not.toBeInTheDocument();
  current = {
    ...draft,
    encounter: { ...encounter, modified: changedVersion, symptoms: ["Pain", "Itching"] },
    notes: { ...notes, items: [{ ...note, text: noteText }] }, // right content, unchanged note version
  };
  await user.click(screen.getByRole("button", { name: "Check encounter status" }));
  await waitFor(() => expect(get).toHaveBeenCalledTimes(3));
  input = screen.getByRole("textbox", { name: "Visit narrative" });
  expect(input).toHaveValue(noteText);
  expect(input).toHaveAttribute("readonly");
  current = { ...current, notes: { ...notes, items: [{ ...note, modified: changedVersion, text: noteText }] } };
  await user.click(await screen.findByRole("button", { name: "Check encounter status" }));
  expect(await screen.findByText("The save is not confirmed. Your changes are shown below so you can copy them if needed.")).toBeVisible();
  input = screen.getByRole("textbox", { name: "Visit narrative" });
  expect(input).toHaveValue(noteText);
  expect(input).toHaveAttribute("readonly");
  expect(screen.getByText("Itching")).toBeVisible();
  expect(screen.queryByText("Draft saved.")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /save draft|review & submit/i })).not.toBeInTheDocument();
  expect(get).toHaveBeenCalledTimes(4);
  expect(save.mock.calls).toEqual([[{
    appointment_ref: REF,
    expected_version: VERSION,
    clinical: { symptoms: ["Pain", "Itching"], note: { id: note.id, modified: note.modified, text: noteText } },
  }]]);
});

it("keeps draft reads and Patient History available when recovery marker reads are blocked on remount", async () => {
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(draft)),
    http.get(`${METHOD}list_for_patient`, () => reply({
      items: [{ id: ENC, patientId: PAT, patientName: "Timeline Patient", practitioner: context.practitioner, encounterDate: null, docstatus: 0 }],
      nextOffset: null,
    })),
  );
  const page = setup(canonical);
  expect(await screen.findByRole("button", { name: "Review & submit" })).toBeEnabled();
  page.unmount();
  const read = Storage.prototype.getItem;
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(function (this: Storage, key) {
    if (key.startsWith("clinic.linked.")) throw new DOMException("Blocked", "SecurityError");
    return read.call(this, key);
  });
  const posts = postSpy();
  try {
    setup(canonical);
    expect(await screen.findByText("This browser could not protect against a repeat request. No changes were sent.")).toBeVisible();
    expect(screen.getByText(note.text)).toBeVisible();
    const history = screen.getByRole("link", { name: "Patient History" });
    expect(history).toHaveAttribute("href", ROUTES.patientHistory(PAT));
    expect(screen.queryByRole("button", { name: /save draft|review & submit|add clinical note/i })).not.toBeInTheDocument();
    await userEvent.setup().click(history);
    expect(await screen.findByRole("heading", { name: `Visit ${ENC}` })).toBeVisible();
    expect(posts.posts).toEqual([]);
  } finally {
    posts.stop();
  }
});

it("sends no POST if browser storage silently drops the recovery marker", async () => {
  server.use(http.get(`${METHOD}open_for_appointment`, () => reply(draft)));
  const write = Storage.prototype.setItem;
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
    if (!key.startsWith("clinic.linked.")) write.call(this, key, value);
  });
  const posts = postSpy();
  try {
    setup(canonical);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Review & submit" }));
    await user.click(screen.getByRole("button", { name: "Confirm submission" }));
    expect(await screen.findByText("This browser could not protect against a repeat request. No changes were sent.")).toBeVisible();
    expect(screen.getByText(note.text)).toBeVisible();
    expect(posts.posts).toEqual([]);
  } finally {
    posts.stop();
  }
});

it("does not treat an indistinguishable new note as proof of an ambiguous save", async () => {
  let current = draft;
  const get = vi.fn();
  const save = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => {
      get();
      return reply(current);
    }),
    http.post(`${METHOD}save_linked`, () => {
      save();
      return HttpResponse.error();
    }),
  );
  const page = setup(canonical);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Add clinical note" }));
  await user.type(screen.getByRole("textbox", { name: "Visit narrative" }), "Possible duplicate note.");
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  await screen.findByRole("button", { name: "Check encounter status" });
  current = {
    ...draft,
    encounter: { ...encounter, modified: "2026-11-20 09:45:00.000001" },
    notes: { ...notes, items: [...notes.items, { ...note, id: "NOTE-2", text: "Possible duplicate note." }] },
  };
  await user.click(screen.getByRole("button", { name: "Check encounter status" }));
  await waitFor(() => expect(get).toHaveBeenCalledTimes(3));
  expect(await screen.findByRole("button", { name: "Check encounter status" })).toBeEnabled();
  expect(screen.getByRole("textbox", { name: "Visit narrative" })).toHaveValue("Possible duplicate note.");
  expect(JSON.stringify(sessionStorage)).not.toMatch(/Possible duplicate note|PAT-REAL|ENC-REAL|APT-REAL/);
  expect(screen.queryByText("Draft saved.")).not.toBeInTheDocument();
  page.unmount();
  setup(canonical);
  expect(await screen.findByText("The save is not confirmed. Check the encounter status in Clinic before making further changes.")).toBeVisible();
  expect(get).toHaveBeenCalledTimes(4);
  expect(screen.queryByRole("button", { name: /save draft|review & submit/i })).not.toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "Visit narrative" })).not.toBeInTheDocument();
  expect(save).toHaveBeenCalledTimes(1);
});

it("paginates clinical notes and updates only the explicitly selected note and version", async () => {
  const rich = {
    id: "NOTE-RICH",
    modified: VERSION,
    text: '<p>Native <strong>formatted</strong> note.</p><img src="/not-a-note-image"><script>DO NOT RENDER</script>',
  };
  const older = { id: "NOTE-2", modified: "2026-11-19 09:00:00.000001", text: "Second note." };
  const offsets = vi.fn();
  const saved = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, ({ request }) => {
      const offset = new URL(request.url).searchParams.get("note_offset");
      offsets(offset);
      return reply({ ...draft, notes: offset === "0"
        ? { ...notes, items: [note, rich], next_offset: 20 }
        : { ...notes, items: [older] } });
    }),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      saved(await request.json());
      return reply({
        ...draft,
        notes: { ...notes, items: [note, rich, { ...older, text: "Updated note &lt; 3." }] },
      });
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  expect(await screen.findByText("Native formatted note.")).toBeVisible();
  expect(screen.queryByText("DO NOT RENDER")).not.toBeInTheDocument();
  expect(document.querySelector('img[src="/not-a-note-image"]')).toBeNull();
  expect(screen.queryByRole("button", { name: "Edit note NOTE-RICH" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Load more notes" }));
  expect(await screen.findByText(older.text)).toBeVisible();
  expect(screen.getByText(note.text)).toBeVisible();
  expect(offsets.mock.calls).toEqual([["0"], ["20"]]);
  await user.click(screen.getByRole("button", { name: "Edit note NOTE-2" }));
  const input = screen.getByRole("textbox", { name: "Visit narrative" });
  expect(input).toHaveValue(older.text);
  await user.clear(input);
  await user.type(input, "Updated note < 3.");
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  expect(await screen.findByText("Updated note < 3.")).toBeVisible();
  expect(saved.mock.calls).toEqual([[{
    appointment_ref: REF,
    expected_version: VERSION,
    clinical: { note: { id: older.id, modified: older.modified, text: "Updated note &lt; 3." } },
  }]]);
});

const formattedNote = {
  ...note,
  text: '<div class="ql-editor read-mode"><h2>Plan</h2><p><strong>Return</strong> &nbsp;<em>soon</em>.</p><ul><li data-list="bullet"><span class="ql-ui" contenteditable="false"></span><u>Review</u></li></ul></div>',
};
it.each(["saved", "denied", "stale", "unknown"] as const)("keeps enrolled Save note isolated from dirty assessment and medication (%s)", async (outcome) => {
  const write = vi.fn();
  const updated = { ...note, modified: "2026-11-20 09:31:00.000001", text: "Updated note &lt; 3." };
  const projected = { ...enrolledDraft, notes: { ...notes, items: [updated] } };
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(outcome === "unknown" && write.mock.calls.length ? projected : enrolledDraft)),
    http.get(`${METHOD}prescription_choices`, () => choices([glow])),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      write(await request.json());
      if (outcome === "unknown") return HttpResponse.error();
      if (outcome !== "saved") return new HttpResponse(null, { status: outcome === "denied" ? 403 : 409 });
      // Deliberately different unrelated projection; note-only receipt cannot rebase local edits.
      return reply({ ...projected, medications: emptyMedications, encounter: { ...encounter, symptoms: ["Other"] } });
    }),
  );
  const page = setupEnrolledIssuance();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Remove Pain" }));
  await user.click(screen.getByRole("button", { name: "Add prescription" }));
  const medication = within(screen.getByRole("group", { name: "New prescription 1" })).getByRole("searchbox", { name: "Medication" });
  await user.click(medication);
  await user.click(await screen.findByRole("button", { name: choiceText(glow) }));
  const trigger = screen.getByRole("button", { name: "Edit note NOTE-1" });
  await user.click(trigger);
  const dialog = within(screen.getByRole("dialog", { name: "Edit note" }));
  expect(dialog.getByText(PAT)).toBeVisible();
  expect(dialog.getByText(ENC)).toBeVisible();
  const input = dialog.getByRole("textbox", { name: "Visit narrative" });
  expect(input).toHaveValue(note.text);
  await user.clear(input);
  await user.type(input, "Updated note < 3.");
  await user.click(dialog.getByRole("button", { name: "Save note" }));
  expect(write).toHaveBeenCalledExactlyOnceWith({
    appointment_ref: REF, expected_version: VERSION,
    clinical: { note: { id: note.id, modified: note.modified, text: updated.text } },
  });
  if (outcome === "saved") {
    expect(await screen.findByText("Note saved.")).toBeVisible();
    expect(screen.getByText("Updated note < 3.")).toBeVisible();
    expect(trigger).toHaveFocus();
  } else {
    const message = {
      denied: "You don’t have access to save this note.",
      stale: "This note couldn’t be saved. Your text is still here.",
      unknown: "Note save is not confirmed. Do not submit it again.",
    }[outcome];
    expect(await dialog.findByText(message)).toBeVisible();
    expect(dialog.getByRole("textbox", { name: "Visit narrative" })).toHaveValue("Updated note < 3.");
    if (outcome === "unknown") {
      expect(dialog.getByRole("button", { name: "Save note" })).toBeDisabled();
      await user.click(dialog.getByRole("button", { name: "Check encounter status" }));
      expect(await dialog.findByText(message)).toBeVisible();
      expect(write).toHaveBeenCalledTimes(1);
    }
    expect(screen.queryByText("Note saved.")).not.toBeInTheDocument();
  }
  expect(page.router.state.location.pathname + page.router.state.location.search).toBe(canonical);
  expect(medication).toHaveAccessibleDescription(/Selected.*Fictional Glow Aftercare/);
  expect(screen.queryByRole("button", { name: "Remove Pain" })).not.toBeInTheDocument();
});

it("does not start a note or create an encounter from an enrolled appointment-only visit", async () => {
  const post = vi.fn();
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => enrolledSession("DOC")),
    http.get(`${METHOD}open_for_appointment`, () => reply({
      ...draft, encounter: null, notes: { ...notes, items: [] },
    })),
    http.post(`${METHOD}save_linked`, post),
  );
  renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.linkedVisit(REF)], role: "DOC", sessionMode: "live" });
  expect(await screen.findByText("Save the draft before adding a note.")).toBeVisible();
  expect(screen.queryByRole("button", { name: /add clinical note|save note/i })).not.toBeInTheDocument();
  expect(post).not.toHaveBeenCalled();
});

it("does not treat identical note text as an enrolled create receipt or replay the request", async () => {
  const text = "A note with an unknown outcome.";
  const post = vi.fn(() => HttpResponse.error());
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(post.mock.calls.length ? {
      ...enrolledDraft, notes: { ...notes, items: [note, { ...note, id: "NOTE-OTHER", text }] },
    } : enrolledDraft)),
    http.post(`${METHOD}save_linked`, post),
  );
  const { unmount } = setupEnrolledIssuance();
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Add clinical note" }));
  const dialog = within(screen.getByRole("dialog", { name: "Add clinical note" }));
  await user.type(dialog.getByRole("textbox", { name: "Visit narrative" }), text);
  await user.click(dialog.getByRole("button", { name: "Save note" }));
  await dialog.findByText("Note save is not confirmed. Do not submit it again.");
  expect(dialog.getByRole("textbox", { name: "Visit narrative" })).toHaveValue(text);
  expect(screen.queryByText("Note saved.")).not.toBeInTheDocument();
  unmount();
  setupEnrolledIssuance();
  expect(await screen.findByText("The save is not confirmed. Check the encounter status in Clinic before making further changes.")).toBeVisible();
  expect(screen.queryByRole("button", { name: /save draft|save note/i })).not.toBeInTheDocument();
  expect(post).toHaveBeenCalledTimes(1);
});

it.each([200, 403, 417])("edits a formatted note with its version and preserves unrelated marks (HTTP %s)", async (status) => {
  const save = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply({ ...draft, notes: { ...notes, items: [formattedNote] } })),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      const body = await request.json() as { clinical: { note: typeof formattedNote } };
      save(body);
      return status === 200
        ? reply({ ...draft, notes: { ...notes, items: [{ ...formattedNote, text: body.clinical.note.text }] } })
        : new HttpResponse(null, { status });
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  expect(await screen.findByText("Return", { selector: "strong" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Edit note NOTE-1" }));
  const editor = screen.getByRole("textbox", { name: "Visit narrative" });
  expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  expect(save).not.toHaveBeenCalled();
  await act(async () => {
    const editableMark = editor.querySelector("strong")?.firstChild;
    if (!editableMark) throw new Error("Formatted editor lost the bold run");
    editableMark.textContent = "Return next week";
    fireEvent.input(editor);
  });
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  expect(save).toHaveBeenCalledWith({
    appointment_ref: REF, expected_version: VERSION, clinical: { note: {
      id: note.id, modified: note.modified,
      text: '<div class="ql-editor read-mode"><h2>Plan</h2><p><strong>Return next week</strong> &nbsp;<em>soon</em>.</p><ul><li data-list="bullet"><span class="ql-ui" contenteditable="false"></span><u>Review</u></li></ul></div>',
    } },
  });
  if (status === 200) {
    expect(await screen.findByText("Draft saved.")).toBeVisible();
    expect(screen.getByText("soon", { selector: "em" })).toBeVisible();
  } else {
    expect(await screen.findByText(status === 403 ? "Marley did not allow this action." :
      "Marley rejected this change. Check the current record before trying again.")).toBeVisible();
    expect(editor).toHaveTextContent("Return next week");
  }
});

it.each(["unchanged", "unsupported"] as const)("does not send a note update for %s formatted content", async (kind) => {
  const original = kind === "unchanged" ? formattedNote : {
    ...formattedNote,
    text: '<div class="ql-editor read-mode"><p><strong>Visible</strong><img src="/no-note-image" onerror="alert(1)"><a href="javascript:alert(1)">link</a><script>HIDDEN</script></p></div>',
  };
  const projected = { ...draft, notes: { ...notes, items: [original] } };
  const save = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(projected)),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      save(await request.json());
      return reply(projected);
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  const remove = await screen.findByRole("button", { name: "Remove Pain" });
  if (kind === "unchanged") {
    await user.click(screen.getByRole("button", { name: "Edit note NOTE-1" }));
    expect(screen.getByRole("textbox", { name: "Visit narrative" })).toHaveTextContent("Review");
    expect(screen.getByRole("button", { name: "Save draft" })).toBeDisabled();
  } else {
    expect(screen.getByText("This formatted note is shown as text. Editing is unavailable in Clinic so the original formatting is preserved.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Edit note NOTE-1" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "link" })).not.toBeInTheDocument();
    expect(screen.queryByText("HIDDEN")).not.toBeInTheDocument();
    expect(document.querySelector('img[src="/no-note-image"]')).toBeNull();
  }
  await user.click(remove);
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  expect(save).toHaveBeenCalledWith({ appointment_ref: REF, expected_version: VERSION, clinical: { symptoms: [] } });
});

it("inserts only plain clipboard text and refuses dropped or pasted files in the formatted editor", async () => {
  const save = vi.fn();
  const projected = { ...draft, notes: { ...notes, items: [formattedNote] } };
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply(projected)),
    http.post(`${METHOD}save_linked`, async ({ request }) => {
      save(await request.json());
      return reply(projected);
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "Edit note NOTE-1" }));
  const editor = screen.getByRole("textbox", { name: "Visit narrative" });
  const paragraph = editor.querySelector("p")?.lastChild;
  if (!paragraph) throw new Error("Missing paragraph");
  editor.focus();
  const range = document.createRange();
  range.setStart(paragraph, paragraph.textContent?.length ?? 0);
  range.collapse(true);
  window.getSelection()?.removeAllRanges();
  window.getSelection()?.addRange(range);
  const read = vi.fn((type: string) => type === "text/plain" ? " <pasted>" : '<a href="javascript:alert(1)">HTML Only</a>');
  await act(async () => {
    fireEvent.paste(editor, { clipboardData: { files: [], getData: read } });
  });
  expect(read.mock.calls).toEqual([["text/plain"]]);
  expect(editor).toHaveTextContent("<pasted>");
  expect(editor.querySelector("a")).toBeNull();
  const write = vi.fn();
  fireEvent.copy(editor, { clipboardData: { setData: write } });
  expect(write.mock.calls.map(([mime]) => mime)).toEqual(["text/plain"]);
  const file = new File(["data"], "not-a-note.png", { type: "image/png" });
  await act(async () => {
    fireEvent.paste(editor, { clipboardData: { files: [file], getData: read } });
    fireEvent.drop(editor, { dataTransfer: { files: [file], getData: read } });
  });
  expect(read).toHaveBeenCalledTimes(1);
  expect(editor.querySelector("img")).toBeNull();
  await user.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
  expect(save.mock.calls[0]?.[0]?.clinical?.note?.text).toContain(" &lt;pasted&gt;");
});

it("distinguishes unavailable notes from an empty list and still submits the authorized encounter", async () => {
  const unavailable = { state: "unavailable", items: [], next_offset: null };
  const post = vi.fn();
  server.use(
    http.get(`${METHOD}open_for_appointment`, () => reply({ ...draft, notes: unavailable })),
    http.post(`${METHOD}complete_linked`, () => {
      post();
      return reply({ ...completed, notes: unavailable });
    }),
  );
  setup(canonical);
  const user = userEvent.setup();
  expect(await screen.findByText("Clinical notes are not available here.")).toBeVisible();
  expect(screen.queryByText("No clinical notes to display.")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Add clinical note" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Review & submit" }));
  await user.click(screen.getByRole("button", { name: "Confirm submission" }));
  expect(await screen.findByText("Submitted")).toBeVisible();
  expect(post).toHaveBeenCalledTimes(1);
});

it("opens the same read-only patient timeline from Patient History and the encounter", async () => {
  const listed = vi.fn();
  const row = { id: ENC, patientId: PAT, patientName: "Native patient", practitioner: "PRAC-REAL", encounterDate: "2026-11-20", docstatus: 1 };
  server.use(
    http.get("/api/method/clinic_ui.api.patients.view", () => reply({
      workspace_patient_id: PAT, display_name: row.patientName, first_name: null, last_name: null, sex: null, dob: null, status: null,
    })),
    http.get(`${METHOD}list_for_patient`, ({ request }) => {
      listed(new URL(request.url).searchParams.get("patient_ref"));
      return reply({ items: [row, { ...row, id: "ENC-OLDER" }], nextOffset: null });
    }),
    http.get(`${METHOD}open_for_appointment`, () => reply(completed)),
    http.get(`${METHOD}view`, () => reply({ ...row, symptoms: [], diagnoses: [] })),
    http.post(NOTES_LIST, () => new HttpResponse(null, { status: 503 })),
  );
  const posts = postSpy();
  try {
    const page = setup(ROUTES.patient(PAT));
    const user = userEvent.setup();
    for (const entry of [ROUTES.patient(PAT), canonical]) {
      await act(async () => page.router.navigate(entry));
      if (entry === canonical) {
        expect(await screen.findByRole("heading", { name: row.patientName })).toBeVisible();
        expect(screen.getByText("20/11/2026")).toBeVisible();
        expect(screen.queryByRole("textbox", { name: "Visit narrative" })).not.toBeInTheDocument();
      }
      await user.click(await screen.findByRole("link", { name: "Patient History" }));
      expect(await screen.findByRole("heading", { name: `Visit ${ENC}` })).toBeVisible();
      expect(screen.getByRole("heading", { name: row.patientName })).toBeVisible();
      expect(screen.getByRole("heading", { name: "Visit ENC-OLDER" })).toBeVisible();
      expect(screen.queryByRole("link", { name: `Visit ${ENC}` })).not.toBeInTheDocument();
      const card = screen.getByRole("article", { name: `Visit ${ENC}` });
      const [lab, photo, narrative] = Array.from(card.querySelectorAll(
        ".visit-history-report, .visit-history-evidence, .visit-history-narrative",
      ));
      expect(lab).toHaveTextContent("Lab reports");
      expect(photo).toHaveTextContent("View visit photos");
      expect(photo?.querySelector("details")).not.toHaveAttribute("open");
      expect(narrative).toHaveTextContent("Read visit note");
      const detail = narrative?.querySelector("details");
      expect(detail).not.toHaveAttribute("open");
      await user.click(within(card).getByText("Read visit note"));
      expect(detail).toHaveAttribute("open");
      expect(await within(card).findByText("Clinical notes are not available here.")).toBeVisible();
      expect(within(card).queryByRole("textbox")).not.toBeInTheDocument();
    }
    expect(listed.mock.calls).toEqual([[PAT], [PAT]]);
    expect(posts.posts.map((url) => new URL(url).pathname)).toEqual([NOTES_LIST, NOTES_LIST]);
  } finally {
    posts.stop();
  }
});

const historyRow = { id: ENC, patientId: PAT, patientName: "Native patient", practitioner: null, encounterDate: null, docstatus: 1 };

it.each([
  ["exact", "Native patient"],
  ["replacement", "Encounter could not be loaded."],
  ["denied", "Permission denied"],
] as const)("opens an exact Doctor history link without write or fallback (%s)", async (outcome, heading) => {
  const row = { ...historyRow, id: "ENC-1", appointmentRef: "APT-1" };
  const savedReads = vi.fn();
  const linkedReads = vi.fn();
  server.use(
    http.get(`${METHOD}list_for_patient`, () => reply({ items: [row], nextOffset: null })),
    http.get(`${METHOD}open_for_appointment`, ({ request }) => {
      linkedReads(new URL(request.url).searchParams.get("appointment_ref"));
      if (outcome === "denied") return new HttpResponse(null, { status: 403 });
      return reply({
        ...completed, context: { ...completed.context, appointment: row.appointmentRef },
        encounter: { ...completed.encounter, id: outcome === "replacement" ? "ENC-REPLACEMENT" : row.id },
      });
    }),
    http.get(`${METHOD}view`, ({ request }) => {
      savedReads(new URL(request.url).searchParams.get("encounter_id"));
      return reply({ ...row, symptoms: [], diagnoses: [] });
    }),
  );
  const posts = postSpy();
  try {
    const { router } = setup(`${ROUTES.patient(PAT)}?view=history`, "DOC");
    await userEvent.setup().click(await screen.findByRole("link", { name: "Open visit" }));
    expect(await screen.findByRole("heading", { name: heading })).toBeVisible();
    const { pathname, search } = router.state.location;
    expect(`${pathname}${search}`).toBe(ROUTES.linkedVisit("APT-1", "ENC-1"));
    expect(linkedReads.mock.calls).toEqual([["APT-1"]]);
    expect(savedReads.mock.calls).toEqual(outcome === "exact" ? [["ENC-1"]] : []);
    expect(screen.queryByText("ENC-REPLACEMENT")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save draft" })).not.toBeInTheDocument();
    expect(posts.posts).toEqual([]);
  } finally {
    posts.stop();
  }
});

const historyNote = (name: string, text: string, clinicalNoteType: string | null = "Progress Note") => ({
  doctype: "Clinical Note", name, patient: PAT, reference_doc: "Patient Encounter", reference_name: ENC,
  note: text, clinical_note_type: clinicalNoteType,
});

async function historyRpcBody(request: Request, path: string) {
  const url = new URL(request.url);
  expect(url.href).toBe(new URL(path, window.location.origin).href);
  expect(request.headers.get("Content-Type")).toBe("application/json");
  expect(request.headers.get("X-Frappe-CSRF-Token")).toBe("native-csrf");
  return request.json();
}

it("reads exact native names lazily, rechecks each note, renders safely and paginates without editor controls", async () => {
  const lists = vi.fn();
  const reads = vi.fn();
  const names = Array.from({ length: 11 }, (_, index) => `${PAT}-${ENC}-${index.toString().padStart(5, "0")}`);
  server.use(
    http.get(`${METHOD}list_for_patient`, () => reply({ items: [historyRow], nextOffset: null })),
    http.post(NOTES_LIST, async ({ request }) => {
      const body = await historyRpcBody(request, NOTES_LIST);
      lists(body);
      return reply((body.limit_start === 0 ? names : names.slice(10)).map((name) => ({ name })));
    }),
    http.post(NOTE_READ, async ({ request }) => {
      const body = await historyRpcBody(request, NOTE_READ);
      reads(body);
      const { name } = body;
      const text = name === names[0] ? '<div class="ql-editor read-mode"><p><strong>Formatted follow-up</strong></p></div>' :
        name === names[1] ? '<p>Fallback note</p><img src="/unexpected-file"><script>unsafe payload</script>' :
          `Narrative ${name}`;
      return reply(historyNote(name, text, name === names[0] ? null : name === names[1] ? "" : "Progress Note"));
    }),
  );
  const posts = postSpy();
  try {
    // Route is a workspace alias, not the native patient identity used in the filter.
    setup(ROUTES.patientHistory("workspace-alias"));
    const summary = await screen.findByText("Read visit note");
    expect(lists).not.toHaveBeenCalled();
    expect(reads).not.toHaveBeenCalled();
    const user = userEvent.setup();
    await user.click(summary);
    const supported = await screen.findByText("Formatted follow-up", { selector: "strong" });
    expect(supported).toBeVisible();
    expect(screen.getByText("Fallback note")).toBeVisible();
    expect(screen.queryByText("unsafe payload")).not.toBeInTheDocument();
    expect(document.querySelector('img[src="/unexpected-file"]')).toBeNull();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    // The first page's document reads run concurrently.
    const firstPageReads = [...reads.mock.calls].sort(([left], [right]) => left.name.localeCompare(right.name));
    expect(firstPageReads).toEqual(names.slice(0, 10).map((name) => [{ doctype: "Clinical Note", name }]));
    await user.click(screen.getByRole("button", { name: "Load more notes" }));
    expect(await screen.findByText(`Narrative ${names[10]}`)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Load more notes" })).not.toBeInTheDocument();
    expect(lists.mock.calls).toEqual([0, 10].map((offset) => [{
      doctype: "Clinical Note", filters: {
        reference_doc: "Patient Encounter", reference_name: ENC, patient: PAT,
        clinical_note_type: ["!=", "Medical Certificate"],
      },
      fields: ["name"], order_by: "name asc", limit_page_length: 11, limit_start: offset,
    }]));
    expect(reads).toHaveBeenLastCalledWith({ doctype: "Clinical Note", name: names[10] });
    expect(posts.posts.map((url) => new URL(url).pathname)).toEqual([
      NOTES_LIST, ...Array<string>(10).fill(NOTE_READ), NOTES_LIST, NOTE_READ,
    ]);
  } finally {
    posts.stop();
  }
});

it.each([
  ["denied list", 403, null, "Permission denied"],
  ["denied document", 200, 403, "Permission denied"],
  ["empty", 200, null, "No clinical notes to display."],
  ["mismatched patient", 200, { patient: "OTHER" }, "Clinical notes are not available here."],
  ["mismatched encounter", 200, { reference_name: "OTHER" }, "Clinical notes are not available here."],
  ["wrong reference doctype", 200, { reference_doc: "Patient Appointment" }, "Clinical notes are not available here."],
  ["masked note", 200, { note: "XXXXXXXX" }, "Clinical notes are not available here."],
  ["stripped note", 200, { note: undefined }, "Clinical notes are not available here."],
  ["missing note type", 200, { clinical_note_type: undefined }, "Clinical notes are not available here."],
  ["masked note type", 200, { clinical_note_type: "XXXXXXXX" }, "Clinical notes are not available here."],
  ["non-string note type", 200, { clinical_note_type: 1 }, "Clinical notes are not available here."],
  ["medical certificate", 200, { clinical_note_type: "Medical Certificate" }, "Clinical notes are not available here."],
  ["unavailable list", 503, null, "Clinical notes are not available here."],
] as const)("shows the correct timeline note state: %s", async (_, status, document, message) => {
  const read = vi.fn();
  server.use(
    http.get(`${METHOD}list_for_patient`, () => reply({ items: [historyRow], nextOffset: null })),
    http.post(NOTES_LIST, () => status !== 200 ? new HttpResponse(null, { status }) :
      reply(document === null ? [] : [{ name: "NOTE-PRIVATE" }])),
    http.post(NOTE_READ, () => {
      read();
      return typeof document === "number" ? new HttpResponse(null, { status: document }) :
        reply({ ...historyNote("NOTE-PRIVATE", "Private note must not render"), ...document });
    }),
  );
  setup(ROUTES.patientHistory(PAT));
  await userEvent.setup().click(await screen.findByText("Read visit note"));
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.queryByText("Private note must not render")).not.toBeInTheDocument();
  expect(read).toHaveBeenCalledTimes(document === null ? 0 : 1);
});

it("does not expose the standalone unlinked draft in staff navigation or the router", async () => {
  const target = "/clinic/encounters/new";
  server.use(http.get("/api/method/clinic_ui.api.directory.synthetic_patients", () => reply({ items: [] })));
  const posts = postSpy();
  try {
    const page = setup(ROUTES.appointment(REF));
    expect(await screen.findByTestId("appointment-reference")).toHaveTextContent(REF);
    expect(document.querySelector(`a[href="${target}"]`)).toBeNull();
    await act(async () => page.router.navigate(ROUTES.patients));
    await screen.findByRole("heading", { level: 1 });
    expect(document.querySelector(`a[href="${target}"]`)).toBeNull();
    await act(async () => page.router.navigate(target));
    expect(await screen.findByTestId("route-error")).toBeVisible();
    expect(posts.posts).toEqual([]);
  } finally {
    posts.stop();
  }
});

import { HttpResponse, http } from "msw";
import { expect, it } from "vitest";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { completeLinkedEncounter, openLinkedBilling, openLinkedEncounter, saveLinkedEncounter, searchLabChoices, searchPrescriptionChoices, searchProcedureChoices } from "./linked-encounter";
import { clearNativeCsrfToken, fetchNativeSession } from "./session";

const METHOD = "/api/method/clinic_ui.api.encounters.open_for_appointment";

it("keeps procedure rejection metadata scoped to HTTP 417 encounter writes", async () => {
  const code = "PROCEDURE_TEMPLATE_UNAVAILABLE";
  const validation = { code: "VALIDATION", retryable: false };
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession("DOC", {})),
    http.get(METHOD, () => HttpResponse.json({ code }, { status: 417 })),
    http.post("/api/method/clinic_ui.api.encounters.save_linked", () => HttpResponse.json({ code }, { status: 417 })),
    http.post("/api/method/clinic_ui.api.encounters.complete_linked", () => HttpResponse.json({ code }, { status: 417 })),
  );
  await fetchNativeSession();
  try {
    await expect(openLinkedEncounter("APPT-1", new AbortController().signal)).rejects.toEqual(validation);
    await expect(saveLinkedEncounter("APPT-1", null, {})).rejects.toEqual({ ...validation, procedureRejection: code });
    await expect(completeLinkedEncounter("APPT-1", "ENC-1", "version", "APPT-1"))
      .rejects.toEqual({ ...validation, procedureRejection: code });

    server.use(
      http.post("/api/method/clinic_ui.api.encounters.save_linked", () => HttpResponse.json({ code }, { status: 500 })),
      http.post("/api/method/clinic_ui.api.encounters.complete_linked", () => new HttpResponse("invalid JSON", { status: 417 })),
    );
    await expect(saveLinkedEncounter("APPT-1", null, {})).rejects.toEqual({ code: "UPSTREAM_UNAVAILABLE", retryable: true });
    await expect(completeLinkedEncounter("APPT-1", "ENC-1", "version", "APPT-1")).rejects.toEqual(validation);
  } finally {
    clearNativeCsrfToken();
  }
});

function response(patient: string) {
  return {
    context: { appointment: "APPT-1", patient, practitioner: "DOC-1", status: "Open" },
    encounter: null,
    notes: { state: "available", items: [], next_offset: null },
    medications: { state: "available", complete: true, items: [] },
  };
}

async function open(patient: string) {
  server.use(http.get(METHOD, () => HttpResponse.json({ message: response(patient) })));
  return openLinkedEncounter("APPT-1", new AbortController().signal);
}

it("accepts a maximum-length opaque patient reference in linked context", async () => {
  const patient = `cpr1_${"a".repeat(803)}`;
  await expect(open(patient)).resolves.toMatchObject({ context: { patient } });
});

it("preserves legacy patient IDs up to 256 characters", async () => {
  const patient = "p".repeat(256);
  await expect(open(patient)).resolves.toMatchObject({ context: { patient } });
});

it.each(["cpr1_", "cpr1_invalid!", `cpr1_${"a".repeat(804)}`, "p".repeat(257)])(
  "rejects malformed or oversized patient identity %s",
  async (patient) => {
    await expect(open(patient)).rejects.toEqual({ code: "MALFORMED", retryable: false });
  },
);

it.each([{ appointment: "OTHER" }, { appointment: "APPT-1", notes: [] }, { appointment: "" }])(
  "rejects invalid billing reference %o", async (message) => {
    server.use(http.get("/api/method/clinic_ui.api.encounters.open_billing_for_appointment",
      () => HttpResponse.json({ message })));
    await expect(openLinkedBilling("APPT-1", new AbortController().signal))
      .rejects.toEqual({ code: "MALFORMED", retryable: false });
  },
);

it("rejects a native appointment returned for a different opaque alias", async () => {
  server.use(http.get("/api/method/clinic_ui.api.encounters.open_billing_for_appointment",
    () => HttpResponse.json({ message: { appointment: "APPT-1" } })));
  await expect(openLinkedBilling("wsa1_0123456789abcdef0123456789abcdef_0123456789abcdef_abcdefghijklmnop",
    new AbortController().signal)).rejects.toEqual({ code: "MALFORMED", retryable: false });
});

const CHOICES = "/api/method/clinic_ui.api.encounters.prescription_choices";
const beautyItem = { id: "FICTIONAL-GLASS-GEL", label: "Fictional Glass Skin Recovery Gel" };

it("requests stock choices through the linked appointment and preserves completeness", async () => {
  const ref = "wsa1_0123456789abcdef0123456789abcdef_0123456789abcdef_abcdefghijklmnop";
  server.use(http.get(CHOICES, ({ request }) => {
    expect(Object.fromEntries(new URL(request.url).searchParams)).toEqual({
      appointment_ref: ref, search: "Glass & glow", medication: "FICTIONAL-GLASS-MED",
    });
    return HttpResponse.json({ message: { items: [beautyItem], complete: false } });
  }));
  await expect(searchPrescriptionChoices(ref, "Glass & glow", "FICTIONAL-GLASS-MED", new AbortController().signal))
    .resolves.toEqual({ items: [beautyItem], complete: false });
});

it.each([{ items: [beautyItem] }, { items: [beautyItem, beautyItem], complete: true }])(
  "rejects an unsafe choice response %o", async (message) => {
    server.use(http.get(CHOICES, () => HttpResponse.json({ message })));
    await expect(searchPrescriptionChoices("APPT-1", "", null, new AbortController().signal))
      .rejects.toEqual({ code: "MALFORMED", retryable: false });
  },
);

const procedureLookup = "/api/method/clinic_ui.api.encounters.procedure_choices";
const labLookup = "/api/method/clinic_ui.api.encounters.lab_choices";
it("requests Lab choices only through the appointment and preserves template IDs and completeness", async () => {
  const ref = "wsa1_0123456789abcdef0123456789abcdef_0123456789abcdef_abcdefghijklmnop";
  const message = { items: [{ id: "TEST-BLOOD-07", label: "Blood & iron" }], complete: false };
  server.use(http.get(labLookup, ({ request }) => {
    expect(Object.fromEntries(new URL(request.url).searchParams)).toEqual({
      appointment_ref: ref, search: "Blood & iron",
    });
    return HttpResponse.json({ message });
  }));
  await expect(searchLabChoices(ref, "Blood & iron", new AbortController().signal)).resolves.toEqual(message);
});
it("keeps persisted Lab row identity, template code, and issuance separate", async () => {
  const lab_tests = { state: "available", complete: true, items: [
    { id: "LAB-ROW-1", lab_test_code: "TEST-BLOOD-07", issued: false },
    { id: "LAB-ROW-2", lab_test_code: "TEST-BLOOD-07", issued: true },
  ] };
  server.use(http.get(METHOD, () => HttpResponse.json({ message: { ...beautyVisit, lab_tests } })));
  await expect(openLinkedEncounter("APPT-1", new AbortController().signal)).resolves.toMatchObject({ lab_tests });
});
const pearlTemplate = { id: "FICTIONAL-PEARL-FACIAL", label: "Fictional Pearl Facial" };
const pearlRow = { id: "FICTIONAL-PEARL-ROW", procedure: pearlTemplate.id, issued: false };
const silkRow = { id: "FICTIONAL-SILK-ROW", procedure: "FICTIONAL-SILK-FACIAL", issued: true };
const beautyVisit = {
  ...response("FICTIONAL-PEARL-PATIENT"),
  encounter: { id: "FICTIONAL-PEARL-VISIT", docstatus: 0, modified: "FICTIONAL-PEARL-VERSION", symptoms: [], diagnoses: [] },
};
const restrictedMedication = { id: "FICTIONAL-GLASS-ROW", medication: "FICTIONAL-GLASS-MED", drug_code: beautyItem.id };
const unavailableMedications = { state: "unavailable", complete: false, items: [] };
const restrictedMedications = { ...unavailableMedications, display_items: [restrictedMedication] };

it.each([unavailableMedications, restrictedMedications])("preserves read-only prescription availability and optional identities", async (medications) => {
  server.use(http.get(METHOD, () => HttpResponse.json({ message: { ...beautyVisit, medications } })));
  await expect(openLinkedEncounter("APPT-1", new AbortController().signal)).resolves.toMatchObject({ medications });
});

it.each([
  { ...restrictedMedications, display_items: [{ ...restrictedMedication, strength_uom: "Hidden unit" }] },
  { ...restrictedMedications, display_items: [{ ...restrictedMedication, medication: null }] },
  { ...restrictedMedications, display_items: [{ ...restrictedMedication, drug_code: " " }] },
  { ...restrictedMedications, display_items: [restrictedMedication, restrictedMedication] },
  { ...restrictedMedications, display_items: [] },
  { ...restrictedMedications, display_items: Array.from({ length: 101 }, (_, index) => ({ ...restrictedMedication, id: `ROW-${index}` })) },
  { ...restrictedMedications, complete: true },
  { ...restrictedMedications, state: "available" },
])("rejects unsafe restricted prescription identity responses", async (medications) => {
  server.use(http.get(METHOD, () => HttpResponse.json({ message: { ...beautyVisit, medications } })));
  await expect(openLinkedEncounter("APPT-1", new AbortController().signal))
    .rejects.toEqual({ code: "MALFORMED", retryable: false });
});

const supportedMedication = {
  id: "FICTIONAL-STRENGTH-ROW",
  medication: "FICTIONAL-STRENGTH-MED",
  drug_code: "FICTIONAL-STRENGTH-ITEM",
  dosage: "Once daily",
  period: "5 Days",
  dosage_form: "Capsule",
  medication_request: null,
  supported: true,
  details: {
    comment: null, interval: 0, interval_uom: "Day", strength: 10, strength_uom: "MG",
    dosage_by_interval: 0, number_of_repeats_allowed: 0, intent: null, priority: null, update_schedule: 1,
  },
};
const savedMedications = (items: object[]) => ({ state: "available", complete: true, items });

it.each([
  supportedMedication,
  { ...supportedMedication, details: { ...supportedMedication.details, interval_uom: "Hour" } },
  { ...supportedMedication, details: { ...supportedMedication.details, interval_uom: null } },
  { ...supportedMedication, details: { ...supportedMedication.details, interval_uom: "" } },
  { ...supportedMedication, details: { ...supportedMedication.details, strength: 7.5, strength_uom: "ML" } },
  // Native rows without a strength pair keep the absent-pair shape.
  { ...supportedMedication, details: { ...supportedMedication.details, strength: 0, strength_uom: null } },
  { ...supportedMedication, details: { ...supportedMedication.details, strength: null, strength_uom: null } },
  { ...supportedMedication, details: { ...supportedMedication.details, interval: null } },
])("accepts a supported native medication row with canonical details", async (row) => {
  const medications = savedMedications([row]);
  server.use(http.get(METHOD, () => HttpResponse.json({ message: { ...beautyVisit, medications } })));
  await expect(openLinkedEncounter("APPT-1", new AbortController().signal)).resolves.toMatchObject({ medications });
});

it.each([
  { strength: 10, strength_uom: null },
  { strength: null, strength_uom: "MG" },
  { strength: 0, strength_uom: "MG" },
  { strength: -10, strength_uom: "MG" },
  { strength: 10, strength_uom: "" },
  { interval_uom: "Week" },
  { interval: 1 },
  { interval: 1, interval_uom: "Hour" },
  { comment: "Take with food" },
  { dosage_by_interval: 1 },
  { number_of_repeats_allowed: 1 },
  { intent: "FICTIONAL-INTENT" },
  { priority: "FICTIONAL-PRIORITY" },
  { update_schedule: 0 },
  { update_schedule: false },
])("rejects an unsafe supported medication detail override %o", async (details) => {
  const medications = savedMedications([
    { ...supportedMedication, details: { ...supportedMedication.details, ...details } },
  ]);
  server.use(http.get(METHOD, () => HttpResponse.json({ message: { ...beautyVisit, medications } })));
  await expect(openLinkedEncounter("APPT-1", new AbortController().signal))
    .rejects.toEqual({ code: "MALFORMED", retryable: false });
});

it("keeps unsupported nonstandard medication rows readable without qualifying them", async () => {
  const medications = savedMedications([
    { ...supportedMedication, supported: false, details: { ...supportedMedication.details, interval: 8, interval_uom: "Week" } },
  ]);
  server.use(http.get(METHOD, () => HttpResponse.json({ message: { ...beautyVisit, medications } })));
  await expect(openLinkedEncounter("APPT-1", new AbortController().signal)).resolves.toMatchObject({ medications });
});

it("scopes procedure choices to the appointment and preserves bounded-result status", async () => {
  const ref = "wsa1_0123456789abcdef0123456789abcdef_0123456789abcdef_abcdefghijklmnop";
  server.use(http.get(procedureLookup, ({ request }) => {
    expect(Object.fromEntries(new URL(request.url).searchParams)).toEqual({
      appointment_ref: ref, search: "Pearl & Glow",
    });
    return HttpResponse.json({ message: { items: [pearlTemplate], complete: false } });
  }));
  await expect(searchProcedureChoices(ref, "Pearl & Glow", new AbortController().signal))
    .resolves.toEqual({ items: [pearlTemplate], complete: false });
});

it.each([
  { items: [pearlTemplate] },
  { items: [pearlTemplate, pearlTemplate], complete: true },
  { items: Array.from({ length: 21 }, (_, index) => ({ ...pearlTemplate, id: `${pearlTemplate.id}-${index}` })), complete: false },
  ...["Wound\u200Bcare", "Wound < dressing", "𠀀".repeat(141)].map((id) => ({
    items: [{ ...pearlTemplate, id }], complete: true,
  })),
])("rejects malformed or unbounded procedure choices", async (message) => {
  server.use(http.get(procedureLookup, () => HttpResponse.json({ message })));
  await expect(searchProcedureChoices("APPT-1", "", new AbortController().signal))
    .rejects.toEqual({ code: "MALFORMED", retryable: false });
});

it("decodes saved procedure rows without inferring issuance", async () => {
  const procedures = { state: "available", items: [pearlRow, silkRow], complete: true };
  server.use(http.get(METHOD, () => HttpResponse.json({ message: { ...beautyVisit, procedures } })));
  await expect(openLinkedEncounter("APPT-1", new AbortController().signal)).resolves.toMatchObject({ procedures });
});

it.each([
  { state: "available", complete: true, items: [pearlRow, pearlRow] },
  { state: "available", complete: true, items: [{ ...pearlRow, issued: "false" }] },
  { state: "available", complete: true, items: [{ ...pearlRow, procedure: null }] },
  { state: "unavailable", complete: false, items: [pearlRow] },
])("rejects unsafe saved procedure projections", async (procedures) => {
  server.use(http.get(METHOD, () => HttpResponse.json({ message: { ...beautyVisit, procedures } })));
  await expect(openLinkedEncounter("APPT-1", new AbortController().signal))
    .rejects.toEqual({ code: "MALFORMED", retryable: false });
});

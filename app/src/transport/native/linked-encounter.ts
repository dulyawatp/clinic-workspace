import { z } from "zod";
import type { AppError } from "../../domain/errors";
import { mapHttpError } from "../error-map";
import type { EncounterReadError } from "./encounter-read";
import { frappeRequest, FRAPPE_CSRF_HEADER } from "./frappe";
import { procedureTemplateName } from "./procedure-template-name";
import { classifyNativeForbidden, nativeCsrfToken } from "./session";

const isDisplayIdentifier = (value: string) =>
  value.trim() !== "" && value.trim() === value &&
    !Array.from(value).some((char) => char.charCodeAt(0) < 32 || char.charCodeAt(0) === 127);
const id = z.string().max(256).refine(isDisplayIdentifier);
const patientId = z.string().refine((value) => value.startsWith("cpr1_")
  ? value.length <= 808 && /^cpr1_[A-Za-z0-9_-]+$/.test(value)
  : id.safeParse(value).success);
const version = z.string().refine((value) => value.trim() !== "");
const note = z.object({ id, modified: version, text: z.string() });
const reference = z.union([id, z.literal(""), z.null()]);
const check = z.union([z.literal(0), z.literal(1), z.boolean(), z.null()]);
const medication = z.object({
  id,
  medication: reference.optional(),
  drug_code: reference,
  dosage: reference,
  period: reference,
  dosage_form: reference,
  medication_request: reference,
  supported: z.boolean(),
  details: z.object({
    comment: z.string().nullable(),
    interval: z.number().int().nullable(),
    interval_uom: z.string().nullable(),
    strength: z.number().nullable(),
    strength_uom: reference,
    dosage_by_interval: check,
    number_of_repeats_allowed: z.number().nullable(),
    intent: reference,
    priority: reference,
    update_schedule: check,
  }),
}).refine((row) => {
  if (!row.supported) return true;
  // Native rows may carry a master strength pair and an inert Day/Hour interval
  // unit. Whether that pair matches an authorized Medication and UOM stays a
  // server decision; this shape only rejects pairs native cannot support.
  const { update_schedule, strength, strength_uom, interval_uom, ...unsafe } = row.details;
  const strengthAbsent = (strength === null || strength === 0) && (strength_uom === null || strength_uom === "");
  const strengthPresent = strength !== null && Number.isFinite(strength) && strength > 0 &&
    strength_uom !== null && strength_uom !== "";
  return Boolean(row.drug_code && row.dosage && row.period && row.dosage_form && !row.medication_request) &&
    update_schedule !== false && update_schedule !== 0 && !Object.values(unsafe).some(Boolean) &&
    (strengthAbsent || strengthPresent) &&
    (interval_uom === null || interval_uom === "" || interval_uom === "Day" || interval_uom === "Hour");
});
const unavailableMedications = { state: z.literal("unavailable"), complete: z.literal(false), items: z.tuple([]) };
const displayMedication = z.strictObject({ id, medication: id, drug_code: id });
const medications = z.union([
  z.object({ state: z.literal("available"), complete: z.boolean(), items: z.array(medication).max(100), display_items: z.never().optional() }),
  z.object({ ...unavailableMedications, display_items: z.never().optional() }),
  z.strictObject({ ...unavailableMedications, display_items: z.array(displayMedication).min(1).max(100) }),
]);
// Historic names are display-only. A name ineligible for a new order or billing
// must not invalidate the saved encounter projection.
const savedProcedureName = z.string().refine((value) => Array.from(value).length <= 256 && isDisplayIdentifier(value));
const procedure = z.object({ id, procedure: savedProcedureName, issued: z.boolean() }).strict();
const procedures = z.discriminatedUnion("state", [
  z.object({ state: z.literal("available"), complete: z.boolean(), items: z.array(procedure).max(100) }),
  z.object({ state: z.literal("unavailable"), complete: z.literal(false), items: z.tuple([]) }),
]);
const labTest = z.object({ id, lab_test_code: id, issued: z.boolean() }).strict();
const labTests = z.discriminatedUnion("state", [
  z.object({ state: z.literal("available"), complete: z.boolean(), items: z.array(labTest).max(100) }),
  z.object({ state: z.literal("unavailable"), complete: z.literal(false), items: z.tuple([]) }),
]);
const projection = z.object({
  context: z.object({ appointment: id, patient: patientId, practitioner: id, status: z.string().min(1) }),
  encounter: z.object({
    id, modified: version, docstatus: z.union([z.literal(0), z.literal(1)]),
    symptoms: z.array(id), diagnoses: z.array(id),
  }).nullable(),
  notes: z.discriminatedUnion("state", [
    z.object({ state: z.literal("available"), items: z.array(note).max(20), next_offset: z.number().int().positive().nullable() }),
    z.object({ state: z.literal("unavailable"), items: z.tuple([]), next_offset: z.null() }),
  ]),
  medications,
  procedures: procedures.default({ state: "unavailable", complete: false, items: [] }),
  lab_tests: labTests.default({ state: "unavailable", complete: false, items: [] }),
  can_issue: z.boolean().optional(),
});

export type LinkedEncounter = z.infer<typeof projection>;
export type LinkedNote = z.infer<typeof note>;
export type LinkedMedication = z.infer<typeof medication>;
export type LinkedMedications = z.infer<typeof medications>;
export type LinkedProcedures = z.infer<typeof procedures>;
export type LinkedLabTests = z.infer<typeof labTests>;
export type PrescriptionDosage = { dosage: string; period: string; dosage_form: string };
export type MedicationChanges = {
  add: (PrescriptionDosage & { medication: string; drug_code: string })[];
  edit: (PrescriptionDosage & { id: string })[];
};
export type LinkedClinical = {
  symptoms?: string[];
  diagnoses?: string[];
  note?: { id: string | null; modified: string | null; text: string };
  medications?: MedicationChanges;
  procedures?: string[];
  lab_tests?: string[];
};
export const invalidLinkedEncounter = { code: "MALFORMED", retryable: false } as const;
const method = "clinic_ui.api.encounters.";
const alias = /^wsa1_[0-9a-f]{32}_[0-9a-f]{16}_[A-Za-z0-9_-]{16,128}$/;

export function isAppointmentRef(value: string): boolean {
  return id.safeParse(value).success && (!value.startsWith("wsa1_") || alias.test(value));
}

async function json(response: Response, signal?: AbortSignal) {
  if (response.status === 403 && signal) throw await classifyNativeForbidden(signal);
  if (response.status === 417) throw { code: "VALIDATION", retryable: false } satisfies AppError;
  if (!response.ok) throw mapHttpError(response.status, null);
  return response.json().catch(() => { throw invalidLinkedEncounter; });
}

async function linkedProjection(
  response: Response, ref: string, offset: number, signal?: AbortSignal,
): Promise<LinkedEncounter> {
  const parsed = z.object({ message: projection }).safeParse(await json(response, signal));
  if (!parsed.success) throw invalidLinkedEncounter;
  const result = parsed.data.message;
  const { notes, encounter, context, medications: prescriptions, procedures: orders, lab_tests: labs } = result;
  const prescriptionRows = prescriptions.state === "available" ? prescriptions.items : prescriptions.display_items ?? [];
  if ((!alias.test(ref) && context.appointment !== ref) ||
      (!encounter && (notes.state !== "available" || notes.items.length || notes.next_offset !== null)) ||
      (!encounter && (!prescriptions.complete || prescriptions.items.length)) ||
      (!encounter && orders.state === "available" && (!orders.complete || orders.items.length)) ||
      (!encounter && labs.state === "available" && (!labs.complete || labs.items.length)) ||
      (notes.next_offset !== null && notes.next_offset <= offset) ||
      new Set(prescriptionRows.map((item) => item.id)).size !== prescriptionRows.length ||
      new Set(orders.items.map((item) => item.id)).size !== orders.items.length ||
      new Set(labs.items.map((item) => item.id)).size !== labs.items.length ||
      new Set(notes.items.map((item) => item.id)).size !== notes.items.length) throw invalidLinkedEncounter;
  return result;
}

export async function openLinkedEncounter(ref: string, signal: AbortSignal, noteOffset = 0) {
  const params = new URLSearchParams({ appointment_ref: ref, note_offset: String(noteOffset) });
  const response = await frappeRequest(`${method}open_for_appointment?${params}`, { signal });
  return linkedProjection(response, ref, noteOffset, signal);
}
export async function openLinkedBilling(ref: string, signal: AbortSignal) {
  const params = new URLSearchParams({ appointment_ref: ref });
  const response = await frappeRequest(`${method}open_billing_for_appointment?${params}`, { signal, redirect: "error" });
  const parsed = z.object({ message: z.object({ appointment: id }).strict() }).safeParse(await json(response, signal));
  if (!parsed.success || parsed.data.message.appointment !== ref) throw invalidLinkedEncounter;
  return parsed.data.message.appointment;
}

const procedureRejection = z.strictObject({
  code: z.enum(["PROCEDURE_SESSION_COUNT", "PROCEDURE_TEMPLATE_UNAVAILABLE", "PROCEDURE_ORDER_UNVERIFIED"]),
});
export type LinkedEncounterWriteError = EncounterReadError & {
  procedureRejection?: z.infer<typeof procedureRejection>["code"];
};

async function write(action: "save_linked" | "complete_linked", ref: string, body: object) {
  const token = nativeCsrfToken();
  if (!token) throw { code: "FORBIDDEN", retryable: false } satisfies EncounterReadError;
  const response = await frappeRequest(`${method}${action}`, {
    method: "POST",
    redirect: "error",
    headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
    body: JSON.stringify({ appointment_ref: ref, ...body }),
  });
  if (response.status === 417) {
    const reason = procedureRejection.safeParse(await response.json().catch(() => null));
    throw {
      code: "VALIDATION",
      retryable: false,
      ...(reason.success && { procedureRejection: reason.data.code }),
    } satisfies LinkedEncounterWriteError;
  }
  return response;
}

export async function saveLinkedEncounter(ref: string, expectedVersion: string | null, clinical: LinkedClinical) {
  return linkedProjection(await write("save_linked", ref, { expected_version: expectedVersion, clinical }), ref, 0);
}

const submitIdentity = { appointment: id, encounter: id };
const submitAcknowledgement = z.strictObject({ message: z.strictObject({ ...submitIdentity, docstatus: z.literal(1) }) });
const submitStatus = z.strictObject({ message: z.strictObject({
  ...submitIdentity, docstatus: z.union([z.literal(0), z.literal(1)]), modified: version, can_issue: z.boolean(),
}) });

export async function completeLinkedEncounter(ref: string, encounterId: string, expectedVersion: string, nativeAppointment?: string) {
  const response = await write("complete_linked", ref, { encounter_id: encounterId, expected_version: expectedVersion });
  if (nativeAppointment === undefined) return { state: "legacy" as const, visit: await linkedProjection(response, ref, 0) };
  const parsed = submitAcknowledgement.safeParse(await json(response));
  if (!parsed.success || parsed.data.message.appointment !== nativeAppointment || parsed.data.message.encounter !== encounterId)
    throw invalidLinkedEncounter;
  return { state: "acknowledged" as const };
}

export async function readLinkedSubmitStatus(ref: string, nativeAppointment: string, encounterId: string, signal: AbortSignal) {
  const params = new URLSearchParams({ appointment_ref: ref, encounter_id: encounterId });
  const response = await frappeRequest(`${method}linked_status?${params}`, { signal, redirect: "error" });
  const parsed = submitStatus.safeParse(await json(response, signal));
  if (!parsed.success || parsed.data.message.appointment !== nativeAppointment || parsed.data.message.encounter !== encounterId ||
      (parsed.data.message.docstatus === 1 && parsed.data.message.can_issue))
    throw invalidLinkedEncounter;
  return parsed.data.message;
}

/** Stock Frappe resource reads enforce master permissions. Search selects docnames only. */
export async function searchClinicalMaster(
  doctype: "Complaint" | "Diagnosis", search: string, signal: AbortSignal,
): Promise<string[]> {
  if (/[%_\\]/.test(search)) throw { code: "VALIDATION", retryable: false } satisfies AppError;
  const params = new URLSearchParams({
    fields: JSON.stringify(["name"]),
    order_by: "name asc",
    limit_page_length: "20",
  });
  if (search) params.set("filters", JSON.stringify([["name", "like", `%${search}%`]]));
  const response = await fetch(`/api/resource/${doctype}?${params}`, {
    signal, credentials: "same-origin", cache: "no-store", headers: { accept: "application/json" },
  });
  const parsed = z.object({ data: z.array(z.object({ name: id })).max(20) }).safeParse(await json(response, signal));
  if (!parsed.success) throw invalidLinkedEncounter;
  return [...new Set(parsed.data.data.map(({ name }) => name))];
}

export async function createComplaint(complaints: string): Promise<string> {
  if (complaints.length > 100 || !id.safeParse(complaints).success) {
    throw { code: "VALIDATION", retryable: false } satisfies AppError;
  }
  const token = nativeCsrfToken();
  if (!token) throw { code: "FORBIDDEN", retryable: false } satisfies AppError;
  const response = await fetch("/api/resource/Complaint", {
    method: "POST", credentials: "same-origin", cache: "no-store", redirect: "error",
    headers: { accept: "application/json", "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
    body: JSON.stringify({ complaints }),
  });
  // Stock Complaint is named from its complaints field. Never attach a different document.
  const receipt = z.object({ data: z.object({
    doctype: z.literal("Complaint"), name: z.literal(complaints), complaints: z.literal(complaints),
  }) }).safeParse(await json(response));
  if (!receipt.success) throw invalidLinkedEncounter;
  return receipt.data.data.name;
}

export type PrescriptionMaster = "Prescription Dosage" | "Prescription Duration" | "Dosage Form";
const prescriptionChoice = z.object({ id, label: z.string().refine((label) => Boolean(label.trim())) });
const prescriptionChoices = z.object({ items: z.array(prescriptionChoice).max(20), complete: z.boolean() });
const procedureChoices = prescriptionChoices.extend({
  items: z.array(prescriptionChoice.extend({ id: procedureTemplateName })).max(20),
});
export type PrescriptionChoice = z.infer<typeof prescriptionChoice>;
export type PrescriptionChoices = z.infer<typeof prescriptionChoices>;

export async function searchProcedureChoices(ref: string, search: string, signal: AbortSignal): Promise<PrescriptionChoices> {
  const params = new URLSearchParams({ appointment_ref: ref, search });
  const response = await frappeRequest(`${method}procedure_choices?${params}`, { signal, redirect: "error" });
  const parsed = z.object({ message: procedureChoices }).safeParse(await json(response, signal));
  if (!parsed.success) throw invalidLinkedEncounter;
  const result = parsed.data.message;
  if (new Set(result.items.map((item) => item.id)).size !== result.items.length) throw invalidLinkedEncounter;
  return result;
}

export async function searchLabChoices(ref: string, search: string, signal: AbortSignal): Promise<PrescriptionChoices> {
  const params = new URLSearchParams({ appointment_ref: ref, search });
  const response = await frappeRequest(`${method}lab_choices?${params}`, { signal, redirect: "error" });
  const parsed = z.object({ message: prescriptionChoices }).safeParse(await json(response, signal));
  if (!parsed.success) throw invalidLinkedEncounter;
  const result = parsed.data.message;
  if (new Set(result.items.map((item) => item.id)).size !== result.items.length) throw invalidLinkedEncounter;
  return result;
}

export async function searchPrescriptionChoices(
  ref: string, search: string, medication: string | null, signal: AbortSignal,
): Promise<PrescriptionChoices> {
  const params = new URLSearchParams({ appointment_ref: ref, search });
  if (medication !== null) params.set("medication", medication);
  const response = await frappeRequest(`${method}prescription_choices?${params}`, { signal, redirect: "error" });
  const parsed = z.object({ message: prescriptionChoices }).safeParse(await json(response, signal));
  if (!parsed.success) throw invalidLinkedEncounter;
  const result = parsed.data.message;
  if (new Set(result.items.map((item) => item.id)).size !== result.items.length) throw invalidLinkedEncounter;
  return result;
}

/** Dosage masters use ordinary Frappe list permissions. */
export async function searchPrescriptionMaster(
  doctype: PrescriptionMaster, text: string, signal: AbortSignal,
): Promise<PrescriptionChoice[]> {
  if (text && (text.length > 100 || !id.safeParse(text).success)) {
    throw { code: "VALIDATION", retryable: false } satisfies AppError;
  }
  const exact = /[%_\\]/.test(text);
  const params = new URLSearchParams({
    fields: JSON.stringify(["name"]),
    order_by: "name asc",
    limit_page_length: "20",
  });
  if (text) params.set("filters", JSON.stringify([["name", exact ? "=" : "like", exact ? text : `%${text}%`]]));
  const response = await fetch(`/api/resource/${encodeURIComponent(doctype)}?${params}`, {
    signal, credentials: "same-origin", cache: "no-store", headers: { accept: "application/json" },
  });
  const parsed = z.object({ data: z.array(z.object({ name: id })).max(20) }).safeParse(await json(response, signal));
  if (!parsed.success || new Set(parsed.data.data.map(({ name }) => name)).size !== parsed.data.data.length) {
    throw invalidLinkedEncounter;
  }
  return parsed.data.data.map(({ name }) => ({ id: name, label: name }));
}

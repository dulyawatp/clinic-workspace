import { z } from "zod";
import { mapHttpError } from "../error-map";
import type { EncounterReadError } from "./encounter-read";
import { frappeRequest, FRAPPE_CSRF_HEADER } from "./frappe";
import { classifyNativeForbidden, nativeCsrfToken } from "./session";

const doctype = "Clinical Note";
const reference = "Patient Encounter";
const medicalCertificate = "Medical Certificate";
const pageSize = 10;
const maxOffset = 1_000_000;
const malformed: EncounterReadError = { code: "MALFORMED", retryable: true };
const name = z.string().max(256).refine((value) => value !== "XXXXXXXX" && Boolean(value.trim()) && !/[\u0000-\u001f\u007f]/.test(value));
// Frappe substitutes this sentinel when the Text Editor field is masked.
const text = z.string().refine((value) => value !== "XXXXXXXX");
const names = z.array(z.object({ name })).max(pageSize + 1);
const note = z.object({
  name,
  doctype: z.literal(doctype),
  patient: name,
  reference_doc: z.literal(reference),
  reference_name: name,
  note: text,
  clinical_note_type: z.string().refine((value) => value !== "XXXXXXXX" && value !== medicalCertificate).nullable(),
});
const protectedPage = z.strictObject({
  items: z.array(z.strictObject({ id: name, text })).max(pageSize),
  nextOffset: z.number().int().max(maxOffset).nullable(),
});

export type HistoryNotePage = {
  items: { id: string; text: string }[];
  nextOffset: number | null;
};

async function read(path: "get" | "get_list" | "history_notes", params: object, signal: AbortSignal): Promise<unknown> {
  const token = nativeCsrfToken();
  if (!token) throw { code: "FORBIDDEN", retryable: false } satisfies EncounterReadError;
  // These RPCs only read. Use POST to keep patient-derived identifiers out of URLs.
  const isProtected = path === "history_notes";
  const response = await frappeRequest(isProtected ? "clinic_ui.api.encounters.history_notes" : `frappe.client.${path}`, {
    method: "POST", redirect: "error", signal,
    headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
    body: JSON.stringify(isProtected ? params : { doctype, ...params }),
  });
  if (response.status === 403) throw await classifyNativeForbidden(signal);
  if (!response.ok) throw mapHttpError(response.status, null);
  const envelope = await response.json().catch(() => null);
  if (!envelope || typeof envelope !== "object" || !("message" in envelope)) throw malformed;
  return envelope.message;
}

export async function listHistoryNotes(
  encounterId: string, patientId: string, offset: number, signal: AbortSignal,
): Promise<HistoryNotePage> {
  if (patientId.startsWith("cpr1_")) {
    if (!name.safeParse(encounterId).success || !/^cpr1_[A-Za-z0-9_-]{1,803}$/.test(patientId) ||
        !Number.isSafeInteger(offset) || offset < 0 || offset > maxOffset) throw malformed;
    const parsed = protectedPage.safeParse(await read("history_notes", {
      encounter_id: encounterId, patient_ref: patientId, offset,
    }, signal));
    if (!parsed.success || new Set(parsed.data.items.map(({ id }) => id)).size !== parsed.data.items.length ||
        (parsed.data.nextOffset !== null &&
          (parsed.data.items.length !== pageSize || parsed.data.nextOffset !== offset + pageSize))) throw malformed;
    return parsed.data;
  }
  if (!name.safeParse(encounterId).success || !name.safeParse(patientId).success ||
      !Number.isSafeInteger(offset + pageSize) || offset < 0) throw malformed;
  const parsed = names.safeParse(await read("get_list", {
    filters: {
      reference_doc: reference, reference_name: encounterId, patient: patientId,
      clinical_note_type: ["!=", medicalCertificate],
    },
    fields: ["name"],
    order_by: "name asc",
    limit_start: offset,
    limit_page_length: pageSize + 1,
  }, signal));
  if (!parsed.success || new Set(parsed.data.map((row) => row.name)).size !== parsed.data.length) throw malformed;

  // Listing may allow select-only access. Read each exact document to apply
  // native document read permission and field stripping/masking before use.
  const items = await Promise.all(parsed.data.slice(0, pageSize).map(async (row) => {
    const result = note.safeParse(await read("get", { name: row.name }, signal));
    if (!result.success || result.data.name !== row.name || result.data.patient !== patientId ||
        result.data.reference_name !== encounterId) throw malformed;
    return { id: result.data.name, text: result.data.note };
  }));
  return { items, nextOffset: parsed.data.length > pageSize ? offset + pageSize : null };
}

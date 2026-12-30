import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { procedureTemplateName } from "./procedure-template-name";
import { nativeCsrfToken } from "./session";

const text = (max: number) => z.string().min(1).max(max).refine((value) =>
  value === value.trim() && !/[<>\u0000-\u001f\u007f]/u.test(value));
const label = text(140);
const positiveRate = z.number().positive().refine((value) => value < 1e12);
const identity = z.strictObject({ name: label });
const currentCharge = identity.extend({
  modified: text(64),
  item: z.union([label, z.literal(""), z.null()]),
  rate: z.number().nullable(),
});
const chargeInput = identity.extend({
  modified: currentCharge.shape.modified,
  item: label,
  rate: positiveRate,
});
const labInput = identity.extend({
  department: label,
  item_code: label,
  item_group: label,
  rate: positiveRate,
});
const error = z.object({ code: z.string() });
const procedureChoice = z.object({ name: label, label: z.string().min(1) });
const procedureItem = procedureChoice.extend({ item_group: z.string() });
const procedurePage = <T extends z.ZodType>(row: T) =>
  z.object({ items: z.array(row), has_more: z.boolean() });
function hasDescriptionMarkup(text: string) {
  if (!text.includes("<")) return false;
  const template = document.createElement("template");
  // Parse in inert template content, never inserted into the document. Escape
  // ampersands so literal entities survive the round trip as plain text.
  const normalized = text.replace(/\r\n?/g, "\n");
  template.innerHTML = normalized.replace(/&/g, "&amp;");
  // HTML parsing can discard standalone closing tags and declarations,
  // so inspecting only the resulting nodes would miss some markup.
  return template.content.textContent !== normalized;
}

const procedureDescription = z.string().refine((value) => {
  if (!value.trim()) return false;
  for (const character of value) {
    const code = character.charCodeAt(0);
    // Allow tabs and line breaks, but not other C0/C1 controls.
    if ((code < 32 && code !== 9 && code !== 10 && code !== 13) || (code >= 127 && code <= 159)) return false;
  }
  return !hasDescriptionMarkup(value);
}).transform((value) => value.trim());
const procedureIdentity = z.strictObject({ name: procedureTemplateName });
const procedureInput = procedureIdentity.extend({
  description: procedureDescription, item: label, item_group: label,
});

export type PractitionerCharge = z.infer<typeof currentCharge>;
export type ProcedureChoice = z.infer<typeof procedureChoice> & { item_group?: string };
export type ProcedureChoices = { items: ProcedureChoice[]; has_more: boolean };
type Failure = "denied" | "unavailable" | "invalid" | "stale" | "conflict" | "uncertain";
export type ClinicalMasterOutcome<T> = { state: "confirmed"; value: T } | { state: Failure };

type NamedMethod = "practitioner" | "save_practitioner" | "create_lab" | "create_procedure_template";
type Method = NamedMethod | "search_procedure_items" | "search_procedure_groups";

async function postMaster<T>(
  method: Method,
  body: object,
  schema: z.ZodType<T>,
  onUnknown: Failure,
  signal?: AbortSignal,
  matches?: (value: T) => boolean,
): Promise<ClinicalMasterOutcome<T>> {
  const token = nativeCsrfToken();
  if (!token) return { state: "denied" };
  try {
    const response = await frappeRequest(`clinic_ui.api.clinical_master_forms.${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify(body),
      signal,
    });
    if (response.status === 401 || response.status === 403) return { state: "denied" };
    const data: unknown = await response.json();
    if (!response.ok) {
      const parsed = error.safeParse(data);
      const code = parsed.data?.code;
      if (response.status === 409 && code === "STALE_VERSION") return { state: "stale" };
      if (response.status === 409 && code === "OPERATION_CONFLICT") return { state: "conflict" };
      if ([400, 417, 422].includes(response.status) && code === "VALIDATION")
        return { state: "invalid" };
      return { state: onUnknown };
    }
    const result = z.object({ message: schema }).safeParse(data);
    if (result.success && (!matches || matches(result.data.message)))
      return { state: "confirmed", value: result.data.message };
  } catch {
    // A failed transport or malformed response cannot prove a write rolled back.
  }
  return { state: onUnknown };
}

function request<T extends { name: string }>(method: NamedMethod, body: { name: string }, schema: z.ZodType<T>) {
  return postMaster(method, body, schema, method === "practitioner" ? "unavailable" : "uncertain",
    undefined, (value) => value.name === body.name);
}

export function loadPractitionerCharge(name: string): Promise<ClinicalMasterOutcome<PractitionerCharge>> {
  const parsed = identity.safeParse({ name });
  return parsed.success
    ? request("practitioner", parsed.data, currentCharge)
    : Promise.resolve({ state: "invalid" });
}

export function savePractitionerCharge(input: z.infer<typeof chargeInput>): Promise<ClinicalMasterOutcome<{ name: string }>> {
  const parsed = chargeInput.safeParse(input);
  return parsed.success
    ? request("save_practitioner", parsed.data, identity)
    : Promise.resolve({ state: "invalid" });
}

export function createExternalLabTemplate(input: z.infer<typeof labInput>): Promise<ClinicalMasterOutcome<{ name: string }>> {
  const parsed = labInput.safeParse(input);
  return parsed.success
    ? request("create_lab", parsed.data, identity)
    : Promise.resolve({ state: "invalid" });
}

export function searchProcedureItems(query: string, page: number, signal: AbortSignal): Promise<ClinicalMasterOutcome<ProcedureChoices>> {
  return postMaster("search_procedure_items", { query, page }, procedurePage(procedureItem), "unavailable", signal);
}

export function searchProcedureGroups(query: string, page: number, signal: AbortSignal): Promise<ClinicalMasterOutcome<ProcedureChoices>> {
  return postMaster("search_procedure_groups", { query, page }, procedurePage(procedureChoice), "unavailable", signal);
}

export function createProcedureTemplate(input: z.infer<typeof procedureInput>): Promise<ClinicalMasterOutcome<{ name: string }>> {
  const parsed = procedureInput.safeParse({ ...input, name: input.name.trim() });
  return parsed.success
    ? request("create_procedure_template", parsed.data, procedureIdentity)
    : Promise.resolve({ state: "invalid" });
}

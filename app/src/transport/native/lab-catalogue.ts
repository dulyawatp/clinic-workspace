import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { classifyNativeForbidden, nativeCsrfToken } from "./session";

export const LAB_CATALOGUE_MAX_TEXT = 140;
export const LAB_CATALOGUE_MAX_PAGE = 50;

const wireText = (max: number) => z.string().refine((value) =>
  value.length > 0 && [...value].length <= max &&
  value === value.trim() && !/\p{C}/u.test(value));
const inputText = wireText(LAB_CATALOGUE_MAX_TEXT);
const masterText = wireText(256);
const department = z.string().refine((value) =>
  [...value].length <= LAB_CATALOGUE_MAX_TEXT && value === value.trim() &&
  !/[\u0000-\u001f\u007f]/u.test(value));
const row = z.strictObject({ name: inputText, itemCode: masterText });
const page = z.strictObject({ items: z.array(row).max(20), hasNext: z.boolean() })
  .refine(({ items }) => new Set(items.map(({ name }) => name)).size === items.length);
const detail = row.extend({
  department,
  disabled: z.boolean(),
  referencePrice: z.strictObject({
    amount: z.number().nonnegative().refine((value) => value < 1e12),
    currency: masterText,
  }).nullable(),
});

export type LabCataloguePage = z.infer<typeof page>;
export type LabCatalogueDetail = z.infer<typeof detail>;
export type LabCatalogueFailure = "denied" | "expired" | "invalid" | "unavailable";
type Outcome<T> = { kind: "ready"; value: T } | {
  kind: LabCatalogueFailure;
  discardResults?: true;
};

async function request<T>(
  method: "search_labs" | "lab_details",
  body: { query: string; page: number } | { name: string },
  schema: z.ZodType<T>,
  signal: AbortSignal,
): Promise<Outcome<T>> {
  const token = nativeCsrfToken();
  if (!token) return { kind: "denied" };
  try {
    const response = await frappeRequest(`clinic_ui.api.clinical_master_forms.${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify(body),
      signal,
    });
    if (response.status === 401) return { kind: "expired" };
    if (response.status === 403) {
      try {
        const reason = await classifyNativeForbidden(signal);
        return { kind: reason.code === "AUTH_EXPIRED" ? "expired" : "denied" };
      } catch {
        // Even if the expiry check fails, the previous rows are no longer safe to show.
        return { kind: "unavailable", discardResults: true };
      }
    }
    if ([400, 417, 422].includes(response.status)) return { kind: "invalid" };
    if (response.ok) {
      const result = z.strictObject({ message: schema }).safeParse(await response.json());
      if (result.success) return { kind: "ready", value: result.data.message };
    }
  } catch {
    // Don't display native error bodies. Aborted replies are discarded by the caller.
  }
  return { kind: "unavailable" };
}

export function searchLabs(query: string, pageNumber: number, signal: AbortSignal): Promise<Outcome<LabCataloguePage>> {
  if (!inputText.safeParse(query).success || !Number.isInteger(pageNumber) ||
      pageNumber < 1 || pageNumber > LAB_CATALOGUE_MAX_PAGE) return Promise.resolve({ kind: "invalid" });
  return request("search_labs", { query, page: pageNumber }, page, signal);
}

export function labDetails(name: string, signal: AbortSignal): Promise<Outcome<LabCatalogueDetail>> {
  if (!inputText.safeParse(name).success) return Promise.resolve({ kind: "invalid" });
  return request("lab_details", { name }, detail.refine((value) => value.name === name), signal);
}

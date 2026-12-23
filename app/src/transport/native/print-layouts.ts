import { z } from "zod";
import { type PrintLayout, parsePrintLayout } from "../../features/admin/print-layout";
import { captureClinicRequestContext, FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const prefix = "Clinic Layout - ";
const singleLine = z.string().min(1).refine((value) =>
  value.trim() === value && !/[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(value));
const safeTitle = (value: string) => Array.from(value).length <= 90 && !/[<>]|\{[{%#]/u.test(value);
const titleSchema = singleLine.refine(safeTitle);
const layoutName = singleLine.refine((value) =>
  value.startsWith(prefix) && titleSchema.safeParse(value.slice(prefix.length)).success);

function parsedLayout(raw: string): PrintLayout | undefined {
  try {
    return typeof raw === "string" ? parsePrintLayout(raw) : undefined;
  } catch {
    return undefined;
  }
}

// Native storage may reserialize object keys or whitespace; array order still matters.
function layoutKey(layout: PrintLayout): string {
  return JSON.stringify(layout, (_key, value: unknown) =>
    value !== null && typeof value === "object" && !Array.isArray(value)
      ? Object.fromEntries(Object.entries(value).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0))
      : value);
}

const layoutRecord = z.strictObject({
  name: layoutName,
  modified: singleLine,
  format_data: z.string().refine((raw) => parsedLayout(raw) !== undefined),
  hasDraft: z.boolean(),
  canWrite: z.boolean(),
  canApply: z.boolean(),
});
const layoutPage = z.strictObject({
  items: z.array(z.strictObject({ name: layoutName, hasDraft: z.boolean() })).max(20),
  hasNext: z.boolean(),
  canCreate: z.boolean(),
});
const errorEnvelope = z.object({
  code: z.string().optional(),
  message: z.object({ code: z.string() }).optional(),
});

export type LayoutRecord = z.infer<typeof layoutRecord>;
export type LayoutPage = z.infer<typeof layoutPage>;
type Outcome<T> =
  | { kind: "ready"; value: T }
  | { kind: "denied" | "expired" | "forbidden" | "invalid" | "conflict" | "unavailable" | "uncertain" };
type Method = "list_layouts" | "load_layout" | "create_layout" | "save_draft" | "apply_draft";

async function request<T>(
  method: Method, body: object, schema: z.ZodType<T>, signal: AbortSignal,
): Promise<Outcome<T>> {
  const token = nativeCsrfToken();
  if (!token) return { kind: "denied" };
  const isCurrent = captureClinicRequestContext();
  const active = () => !signal.aborted && isCurrent();
  if (!active()) return { kind: "unavailable" };
  const fallback = {
    kind: method === "list_layouts" || method === "load_layout" ? "unavailable" : "uncertain",
  } as const;
  try {
    const response = await frappeRequest(`clinic_ui.api.print_layouts.${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify(body),
      signal,
    });
    if (!active()) return fallback;
    if (response.status === 401) return { kind: "expired" };
    if (response.status === 403) return { kind: "forbidden" };
    if (response.status === 422 || response.status === 409 || response.status === 503) {
      const parsed = errorEnvelope.safeParse(await response.json());
      if (!active()) return fallback;
      const code = parsed.data?.message?.code ?? parsed.data?.code;
      if (response.status === 422 && code === "VALIDATION") return { kind: "invalid" };
      if (response.status === 409 && code === "OPERATION_CONFLICT") return { kind: "conflict" };
      if (response.status === 503 && code === "UNAVAILABLE") return { kind: "unavailable" };
    }
    if (response.ok) {
      const parsed = z.strictObject({ message: schema }).safeParse(await response.json());
      if (active() && parsed.success) return { kind: "ready", value: parsed.data.message };
    }
  } catch {
    // A failed or unreadable reply cannot establish whether a write committed.
  }
  return fallback;
}

function sameLayout(raw: string, expected: string): boolean {
  const layout = parsedLayout(raw);
  return layout !== undefined && layoutKey(layout) === expected;
}

export async function listPrintLayouts(page: number, signal: AbortSignal, query?: string): Promise<Outcome<LayoutPage>> {
  if (!Number.isSafeInteger(page) || page < 1 || (query !== undefined && typeof query !== "string"))
    return { kind: "invalid" };
  return request("list_layouts", query?.trim() ? { page, query } : { page }, layoutPage, signal);
}

export async function loadPrintLayout(name: string, signal: AbortSignal): Promise<Outcome<LayoutRecord>> {
  if (!layoutName.safeParse(name).success) return { kind: "invalid" };
  return request("load_layout", { name }, layoutRecord.refine((record) => record.name === name), signal);
}

export async function createPrintLayout(title: string, format_data: string, signal: AbortSignal): Promise<Outcome<LayoutRecord>> {
  const titleResult = titleSchema.safeParse(typeof title === "string" ? title.trim() : title);
  const layout = parsedLayout(format_data);
  if (!titleResult.success || !layout) return { kind: "invalid" };
  const key = layoutKey(layout);
  const receipt = layoutRecord.refine((record) =>
    record.name === prefix + titleResult.data && !record.hasDraft && sameLayout(record.format_data, key));
  return request("create_layout", { title: titleResult.data, format_data }, receipt, signal);
}

export async function savePrintLayoutDraft(name: string, modified: string, format_data: string, signal: AbortSignal): Promise<Outcome<LayoutRecord>> {
  const layout = parsedLayout(format_data);
  if (!layoutName.safeParse(name).success || !singleLine.safeParse(modified).success || !layout)
    return { kind: "invalid" };
  const key = layoutKey(layout);
  const receipt = layoutRecord.refine((record) =>
    record.name === name && record.modified !== modified && record.hasDraft && sameLayout(record.format_data, key));
  return request("save_draft", { name, modified, format_data }, receipt, signal);
}

export async function applyPrintLayoutDraft(name: string, modified: string, expectedFormatData: string, signal: AbortSignal): Promise<Outcome<LayoutRecord>> {
  const expected = parsedLayout(expectedFormatData);
  if (!layoutName.safeParse(name).success || !singleLine.safeParse(modified).success || !expected)
    return { kind: "invalid" };
  const key = layoutKey(expected);
  const receipt = layoutRecord.refine((record) =>
    record.name === name && record.modified !== modified && !record.hasDraft && sameLayout(record.format_data, key));
  return request("apply_draft", { name, modified }, receipt, signal);
}

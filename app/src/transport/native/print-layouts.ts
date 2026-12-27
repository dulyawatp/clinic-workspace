import { z } from "zod";
import { type PrintLayout, parsePrintLayout } from "../../features/admin/print-layout";
import {
  certificateLayoutName,
  certificateLayoutPrefix,
  certificateLayoutTitle,
} from "./certificate-formats";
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

const appliedLayout = z.strictObject({
  name: layoutName,
  format_data: z.string().refine((raw) => parsedLayout(raw) !== undefined),
});
const layoutRecord = appliedLayout.extend({
  modified: singleLine,
  hasDraft: z.boolean(),
  canWrite: z.boolean(),
  canApply: z.boolean(),
});
const layoutPage = z.strictObject({
  items: z.array(z.strictObject({ name: layoutName, hasDraft: z.boolean() })).max(20),
  hasNext: z.boolean(),
  canCreate: z.boolean(),
  certificateFields: z.boolean().optional(),
});
const errorEnvelope = z.object({
  code: z.string().optional(),
  message: z.object({ code: z.string() }).optional(),
});
const publicationReceipt = z.strictObject({
  name: certificateLayoutName,
  modified: singleLine,
  disabled: z.boolean(),
});

export type LayoutRecord = z.infer<typeof layoutRecord>;
export type LayoutPage = z.infer<typeof layoutPage>;
type Outcome<T> =
  | { kind: "ready"; value: T }
  | { kind: "denied" | "expired" | "forbidden" | "invalid" | "conflict" | "unavailable" | "uncertain" };
type Method = "list_layouts" | "load_layout" | "load_applied_layout" | "create_layout" | "save_draft" | "apply_draft" | "preview_pdf" | "publish_layout" | "disable_layout";

async function request<T>(
  method: Method, body: object, reader: z.ZodType<T> | ((response: Response) => Promise<T | undefined>), signal: AbortSignal,
): Promise<Outcome<T>> {
  const token = nativeCsrfToken();
  if (!token) return { kind: "denied" };
  const isCurrent = captureClinicRequestContext();
  const active = () => !signal.aborted && isCurrent();
  if (!active()) return { kind: "unavailable" };
  const write = method === "create_layout" || method === "save_draft" || method === "apply_draft" ||
    method === "publish_layout" || method === "disable_layout";
  const fallback = { kind: write ? "uncertain" : "unavailable" } as const;
  try {
    const response = await frappeRequest(`clinic_ui.api.print_layouts.${method}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        [FRAPPE_CSRF_HEADER]: token,
        ...(method === "preview_pdf" ? { accept: "application/pdf" } : {}),
      },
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
      const value = typeof reader === "function" ? await reader(response)
        : z.strictObject({ message: reader }).safeParse(await response.json()).data?.message;
      if (active() && value !== undefined) return { kind: "ready", value };
    }
  } catch {
    // A failed or unreadable reply cannot establish whether a write committed.
  }
  return fallback;
}

export async function previewPrintLayout(
  format_data: string, source: Pick<LayoutRecord, "name" | "modified"> | undefined, signal: AbortSignal,
): Promise<Outcome<Blob>> {
  if (!parsedLayout(format_data) || (source &&
    (!layoutName.safeParse(source.name).success || !singleLine.safeParse(source.modified).success))) {
    return { kind: "invalid" };
  }
  return request("preview_pdf", { format_data, ...(source ? { name: source.name, modified: source.modified } : {}) }, async (response) => {
    const mime = response.headers.get("Content-Type")?.split(";")[0]?.trim().toLowerCase();
    if (response.status !== 200 || response.redirected || mime !== "application/pdf") return undefined;
    const bytes = await response.arrayBuffer();
    const signature = [0x25, 0x50, 0x44, 0x46, 0x2d]; // %PDF-
    const prefix = new Uint8Array(bytes, 0, Math.min(bytes.byteLength, signature.length));
    if (!signature.every((byte, index) => prefix[index] === byte)) return undefined;
    return new Blob([bytes], { type: mime });
  }, signal);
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

export async function loadAppliedPrintLayout(name: string, signal: AbortSignal): Promise<Outcome<z.infer<typeof appliedLayout>>> {
  if (!layoutName.safeParse(name).success) return { kind: "invalid" };
  return request("load_applied_layout", { name }, appliedLayout.refine((source) => source.name === name), signal);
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

export async function publishPrintLayout(name: string, modified: string, title: string, signal: AbortSignal) {
  const parsed = certificateLayoutTitle.safeParse(typeof title === "string" ? title.trim() : title);
  if (!parsed.success || !layoutName.safeParse(name).success || !singleLine.safeParse(modified).success)
    return { kind: "invalid" as const };
  const receipt = publicationReceipt.refine((record) =>
    record.name === certificateLayoutPrefix + parsed.data && record.disabled === false);
  return request("publish_layout", { name, modified, title: parsed.data }, receipt, signal);
}

export async function disablePrintLayout(name: string, modified: string, signal: AbortSignal) {
  if (!certificateLayoutName.safeParse(name).success || !singleLine.safeParse(modified).success)
    return { kind: "invalid" as const };
  const receipt = publicationReceipt.refine((record) =>
    record.name === name && record.modified !== modified && record.disabled === true);
  return request("disable_layout", { name, modified }, receipt, signal);
}

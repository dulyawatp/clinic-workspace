import { z } from "zod";
import { captureClinicRequestContext, FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const singleLine = (max: number) => z.string().min(1).max(max).refine((value) => !/[\r\n]/u.test(value));
const certificateConfig = z.strictObject({
  title: singleLine(90),
  language: z.enum(["th", "en"]),
  kind: z.enum(["visit", "leave", "health", "custom"]),
  clinicName: singleLine(140),
  heading: singleLine(140),
  statement: z.string().min(1).max(1000),
});
export const certificateFormat = z.strictObject({ name: z.string(), config: certificateConfig })
  .refine(({ name, config }) => name === `Clinic MC - ${config.title}`);
export const certificateLayoutPrefix = "Clinic MC Layout - ";
export const certificateLayoutRevision = z.string().min(1).refine((value) =>
  value.trim() === value && !/[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(value));
export const certificateLayoutTitle = certificateLayoutRevision.refine((value) =>
  Array.from(value).length <= 90 && !/[<>]|\{[{%#]/u.test(value));
export const certificateLayoutName = z.string().refine((name) =>
  name.startsWith(certificateLayoutPrefix) && certificateLayoutTitle.safeParse(name.slice(certificateLayoutPrefix.length)).success);
export const certificateLayout = z.strictObject({
  name: certificateLayoutName,
  kind: z.literal("layout"),
  modified: certificateLayoutRevision,
  canDisable: z.boolean(),
});
const adminCertificateFormat = z.union([certificateFormat, certificateLayout]);
const formatPage = z.strictObject({
  items: z.array(adminCertificateFormat).max(20),
  canCreate: z.boolean(),
  hasNext: z.boolean(),
});
const errorEnvelope = z.object({
  code: z.string().optional(),
  message: z.object({ code: z.string() }).optional(),
});

export type CertificateConfig = z.infer<typeof certificateConfig>;
export type CertificateFormat = z.infer<typeof certificateFormat>;
export type CertificateLayout = z.infer<typeof certificateLayout>;
export type AdminCertificateFormat = z.infer<typeof adminCertificateFormat>;
export function certificateFormatTitle(format: AdminCertificateFormat): string {
  return "kind" in format ? format.name.slice(certificateLayoutPrefix.length) : format.config.title;
}
export type CertificateFormatPage = z.infer<typeof formatPage>;
export type CertificateFormatFailure =
  | "denied" | "expired" | "forbidden" | "invalid" | "conflict" | "unavailable" | "uncertain";
type Outcome<T> = { kind: "ready"; value: T } | { kind: CertificateFormatFailure };

async function request<T>(
  method: "list_formats" | "create_format",
  body: { page: number; query?: string } | { config: CertificateConfig },
  schema: z.ZodType<T>,
  signal: AbortSignal,
): Promise<Outcome<T>> {
  const token = nativeCsrfToken();
  if (!token) return { kind: "denied" };
  const write = method === "create_format";
  const isCurrent = captureClinicRequestContext();
  const active = () => !signal.aborted && isCurrent();
  if (!active()) return { kind: "unavailable" };
  const fallback = { kind: write ? "uncertain" : "unavailable" } as const;
  try {
    const response = await frappeRequest(`clinic_ui.api.certificate_formats.${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify(body),
      signal,
    });
    if (!active()) return fallback;
    if (response.status === 401) return { kind: "expired" };
    if (response.status === 403) return { kind: "forbidden" };
    if (response.status === 422 || (write && response.status === 409)) {
      const parsed = errorEnvelope.safeParse(await response.json());
      if (!active()) return fallback;
      const code = parsed.data?.message?.code ?? parsed.data?.code;
      if (response.status === 422 && code === "VALIDATION") return { kind: "invalid" };
      if (response.status === 409 && code === "OPERATION_CONFLICT") return { kind: "conflict" };
    }
    if (response.ok) {
      const parsed = z.strictObject({ message: schema }).safeParse(await response.json());
      if (active() && parsed.success) return { kind: "ready", value: parsed.data.message };
    }
  } catch {
    // A failed or unreadable reply cannot establish whether create committed.
  }
  return fallback;
}

export function listCertificateFormats(page: number, signal: AbortSignal, query?: string): Promise<Outcome<CertificateFormatPage>> {
  return request("list_formats", query?.trim() ? { page, query } : { page }, formatPage, signal);
}

export function createCertificateFormat(config: CertificateConfig, signal: AbortSignal): Promise<Outcome<CertificateFormat>> {
  const parsed = certificateConfig.safeParse(config);
  if (!parsed.success) return Promise.resolve({ kind: "invalid" });
  const sent = parsed.data;
  const receipt = certificateFormat.refine(({ config: confirmed }) =>
    (Object.keys(sent) as (keyof CertificateConfig)[]).every((key) => confirmed[key] === sent[key]));
  return request("create_format", { config: sent }, receipt, signal);
}

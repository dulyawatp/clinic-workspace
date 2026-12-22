import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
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
const formatPage = z.strictObject({
  items: z.array(certificateFormat).max(20),
  canCreate: z.boolean(),
  hasNext: z.boolean(),
});
const errorEnvelope = z.object({
  code: z.string().optional(),
  message: z.object({ code: z.string() }).optional(),
});

export type CertificateConfig = z.infer<typeof certificateConfig>;
export type CertificateFormat = z.infer<typeof certificateFormat>;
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
  try {
    const response = await frappeRequest(`clinic_ui.api.certificate_formats.${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify(body),
      signal,
    });
    if (response.status === 401) return { kind: "expired" };
    if (response.status === 403) return { kind: "forbidden" };
    if (response.status === 422 || (write && response.status === 409)) {
      const parsed = errorEnvelope.safeParse(await response.json());
      const code = parsed.data?.message?.code ?? parsed.data?.code;
      if (response.status === 422 && code === "VALIDATION") return { kind: "invalid" };
      if (response.status === 409 && code === "OPERATION_CONFLICT") return { kind: "conflict" };
    }
    if (response.ok) {
      const parsed = z.strictObject({ message: schema }).safeParse(await response.json());
      if (parsed.success) return { kind: "ready", value: parsed.data.message };
    }
  } catch {
    // A failed or unreadable reply cannot establish whether create committed.
  }
  return { kind: write ? "uncertain" : "unavailable" };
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

import { z } from "zod";
import {
  type AdminCertificateFormat,
  type CertificateConfig,
  type CertificateFormatFailure,
  certificateLayout,
} from "./certificate-formats";
import { captureClinicRequestContext, FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const errorEnvelope = z.object({
  code: z.string().optional(),
  message: z.object({ code: z.string() }).optional(),
});
type Outcome<T> = { kind: "ready"; value: T } | { kind: Exclude<CertificateFormatFailure, "unavailable"> };

async function write<T>(
  method: "share_format" | "create_cashier_group",
  body: { doctor: string; format: string; config: CertificateConfig } |
    { doctor: string; format: string; kind: "layout"; modified: string } | { members: string[] },
  receipt: z.ZodType<T>,
  signal: AbortSignal,
): Promise<Outcome<T>> {
  const token = nativeCsrfToken();
  if (!token) return { kind: "denied" };
  const isCurrent = captureClinicRequestContext();
  const active = () => !signal.aborted && isCurrent();
  if (!active()) return { kind: "uncertain" };
  try {
    const response = await frappeRequest(`clinic_ui.api.certificate_access.${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify(body),
      signal,
    });
    if (!active()) return { kind: "uncertain" };
    if (response.status === 401) return { kind: "expired" };
    if (response.status === 403) return { kind: "forbidden" };
    if (response.status === 409 || response.status === 422) {
      const parsed = errorEnvelope.safeParse(await response.json());
      if (!active()) return { kind: "uncertain" };
      const code = parsed.data?.message?.code ?? parsed.data?.code;
      if (response.status === 409 && code === "OPERATION_CONFLICT") return { kind: "conflict" };
      if (response.status === 422 && code === "VALIDATION") return { kind: "invalid" };
    }
    if (response.ok) {
      const parsed = z.strictObject({ message: receipt }).safeParse(await response.json());
      if (active() && parsed.success) return { kind: "ready", value: parsed.data.message };
    }
  } catch {
    // A failed or unreadable reply cannot establish whether the write committed.
  }
  return { kind: "uncertain" };
}

export async function shareCertificateFormat(doctor: string, format: AdminCertificateFormat, signal: AbortSignal) {
  const receipt = z.strictObject({
    doctor: z.literal(doctor),
    format: z.literal(format.name),
    shared: z.literal(true),
  });
  if ("kind" in format) {
    if (!certificateLayout.safeParse(format).success) return { kind: "invalid" as const };
    return write("share_format", { doctor, format: format.name, kind: "layout", modified: format.modified }, receipt, signal);
  }
  return write("share_format", { doctor, format: format.name, config: format.config }, receipt, signal);
}

export function createCashierGroup(members: string[], signal: AbortSignal) {
  const sorted = [...members].sort();
  const receipt = z.strictObject({
    group: z.literal("Clinic Cashier"),
    members: z.array(z.string()),
  }).refine(({ members: confirmed }) =>
    confirmed.length === sorted.length && confirmed.every((member, index) => member === sorted[index]));
  return write("create_cashier_group", { members }, receipt, signal);
}

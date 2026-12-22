import { z } from "zod";
import type { CertificateConfig, CertificateFormatFailure } from "./certificate-formats";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const errorEnvelope = z.object({
  code: z.string().optional(),
  message: z.object({ code: z.string() }).optional(),
});

export type DoctorCertificateIssuePayload = {
  appointment: string;
  encounter: string;
  format: string;
  config: CertificateConfig;
  license: string;
  opinion: string;
  leaveFrom: string;
  leaveTo: string;
};
type Outcome =
  | { kind: "ready"; value: { appointment: string; encounter: string; format: string; certificate: string; issued: true } }
  | { kind: Exclude<CertificateFormatFailure, "unavailable"> };

export async function issueDoctorCertificate(
  { appointment, encounter, format, config, license, opinion, leaveFrom, leaveTo }: DoctorCertificateIssuePayload,
  signal: AbortSignal,
): Promise<Outcome> {
  const token = nativeCsrfToken();
  if (!token) return { kind: "denied" };
  try {
    const response = await frappeRequest("clinic_ui.api.doctor_certificates.issue", {
      method: "POST",
      headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify({ appointment, encounter, format, config, license, opinion, leaveFrom, leaveTo }),
      signal,
    });
    if (response.status === 401) return { kind: "expired" };
    if (response.status === 403) return { kind: "forbidden" };
    if (response.status === 409 || response.status === 422) {
      const parsed = errorEnvelope.safeParse(await response.json());
      const code = parsed.data?.message?.code ?? parsed.data?.code;
      if (response.status === 409 && code === "OPERATION_CONFLICT") return { kind: "conflict" };
      if (response.status === 422 && code === "VALIDATION") return { kind: "invalid" };
    }
    if (response.ok) {
      const receipt = z.strictObject({ message: z.strictObject({
        appointment: z.literal(appointment),
        encounter: z.literal(encounter),
        format: z.literal(format),
        certificate: z.string().regex(/^[0-9a-f]{32}$/u),
        issued: z.literal(true),
      }) });
      const parsed = receipt.safeParse(await response.json());
      if (parsed.success) return { kind: "ready", value: parsed.data.message };
    }
  } catch {
    // A failed or unreadable reply cannot establish whether issue committed.
  }
  return { kind: "uncertain" };
}

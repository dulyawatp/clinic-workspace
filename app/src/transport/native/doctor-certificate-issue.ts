import { z } from "zod";
import type { CertificateConfig, CertificateFormatFailure } from "./certificate-formats";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const errorEnvelope = z.object({
  code: z.string().optional(),
  message: z.object({ code: z.string() }).optional(),
});

type CertificateInputs = {
  appointment: string;
  encounter: string;
  format: string;
  license: string;
  opinion: string;
  leaveFrom: string;
  leaveTo: string;
};
type LayoutPreviewPayload = CertificateInputs & { kind: "layout"; modified: string };
type ReviewWitness = { encounterModified: string; reviewToken: string };
export type DoctorCertificateIssuePayload =
  | (CertificateInputs & { config: CertificateConfig })
  | (LayoutPreviewPayload & ReviewWitness);

type Outcome =
  | { kind: "ready"; value: { appointment: string; encounter: string; format: string; certificate: string; issued: true } }
  | { kind: Exclude<CertificateFormatFailure, "unavailable"> };

type PreviewOutcome =
  | ({ kind: "ready"; pdf: Blob } & ReviewWitness)
  | { kind: "denied" | "expired" | "forbidden" | "conflict" | "invalid" | "unavailable" };

async function errorCode(response: Response) {
  const parsed = errorEnvelope.safeParse(await response.json());
  const top = parsed.data?.code;
  const nested = parsed.data?.message?.code;
  if (top !== undefined && nested !== undefined && top !== nested) return undefined;
  return top ?? nested;
}

export async function previewDoctorCertificate(
  payload: LayoutPreviewPayload, signal: AbortSignal,
): Promise<PreviewOutcome> {
  const token = nativeCsrfToken();
  if (!token) return { kind: "denied" };
  try {
    const { appointment, encounter, format, kind, modified, license, opinion, leaveFrom, leaveTo } = payload;
    const response = await frappeRequest("clinic_ui.api.doctor_certificates.preview", {
      method: "POST",
      headers: { accept: "application/pdf", "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify({ appointment, encounter, format, kind, modified, license, opinion, leaveFrom, leaveTo }),
      signal,
    });
    if (response.status === 401) return { kind: "expired" };
    if (response.status === 403) return { kind: "forbidden" };
    if (response.status === 409 && await errorCode(response) === "OPERATION_CONFLICT") return { kind: "conflict" };
    if (response.status === 422) return { kind: "invalid" };
    const mime = response.headers.get("Content-Type")?.split(";")[0]?.trim().toLowerCase();
    const cache = response.headers.get("Cache-Control")?.toLowerCase().split(",").map((entry) => entry.trim());
    const encounterModified = response.headers.get("X-Clinic-Encounter-Modified");
    const reviewToken = response.headers.get("X-Clinic-Certificate-Review");
    if (response.status !== 200 || response.redirected || mime !== "application/pdf" ||
        !cache?.includes("private") || !cache.includes("no-store") ||
        !encounterModified || encounterModified.includes(",") || !reviewToken || !/^[0-9a-f]{64}$/u.test(reviewToken)) {
      return { kind: "unavailable" };
    }
    const bytes = await response.arrayBuffer();
    const signature = [0x25, 0x50, 0x44, 0x46, 0x2d]; // %PDF-
    const prefix = new Uint8Array(bytes, 0, Math.min(bytes.byteLength, signature.length));
    if (!signature.every((byte, index) => prefix[index] === byte)) return { kind: "unavailable" };
    return { kind: "ready", pdf: new Blob([bytes], { type: mime }), encounterModified, reviewToken };
  } catch {
    return { kind: "unavailable" };
  }
}

export async function issueDoctorCertificate(
  payload: DoctorCertificateIssuePayload,
  signal: AbortSignal,
): Promise<Outcome> {
  const token = nativeCsrfToken();
  if (!token) return { kind: "denied" };
  const { appointment, encounter, format, license, opinion, leaveFrom, leaveTo } = payload;
  const selection = "config" in payload
    ? { config: payload.config }
    : { kind: payload.kind, modified: payload.modified, encounterModified: payload.encounterModified, reviewToken: payload.reviewToken };
  try {
    const response = await frappeRequest("clinic_ui.api.doctor_certificates.issue", {
      method: "POST",
      headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify({ appointment, encounter, format, ...selection, license, opinion, leaveFrom, leaveTo }),
      signal,
    });
    if (response.status === 401) return { kind: "expired" };
    if (response.status === 403) return { kind: "forbidden" };
    if (response.status === 409 || response.status === 422) {
      const code = await errorCode(response);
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

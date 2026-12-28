import { z } from "zod";
import { certificateFormat, certificateLayoutName, certificateLayoutRevision } from "./certificate-formats";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const errorEnvelope = z.object({
  code: z.string().optional(),
  message: z.object({ code: z.string() }).optional(),
});
const certificateOption = z.union([
  certificateFormat,
  z.strictObject({ name: certificateLayoutName, kind: z.literal("layout"), modified: certificateLayoutRevision }),
]);
export type DoctorCertificateOption = z.infer<typeof certificateOption>;

type Outcome =
  | { kind: "ready"; value: { appointment: string; encounter: string; page: number; items: DoctorCertificateOption[]; hasNext: boolean } }
  | { kind: "denied" | "expired" | "forbidden" | "invalid" | "unavailable" };

export async function listDoctorCertificateOptions(
  appointment: string,
  encounter: string,
  page: number,
  query: string,
  signal: AbortSignal,
): Promise<Outcome> {
  const token = nativeCsrfToken();
  if (!token) return { kind: "denied" };
  if (!Number.isSafeInteger(page) || page < 1) return { kind: "invalid" };
  const context = { appointment, encounter, page };
  try {
    const response = await frappeRequest("clinic_ui.api.doctor_certificates.options", {
      method: "POST",
      headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify(query.trim() ? { ...context, query } : context),
      signal,
    });
    if (response.status === 401) return { kind: "expired" };
    if (response.status === 403) return { kind: "forbidden" };
    if (response.status === 422) {
      const parsed = errorEnvelope.safeParse(await response.json());
      if ((parsed.data?.message?.code ?? parsed.data?.code) === "VALIDATION") return { kind: "invalid" };
    }
    if (response.ok) {
      const receipt = z.strictObject({ message: z.strictObject({
        appointment: z.literal(appointment),
        encounter: z.literal(encounter),
        page: z.literal(page),
        items: z.array(certificateOption).max(20),
        hasNext: z.boolean(),
      }) });
      const parsed = receipt.safeParse(await response.json());
      if (parsed.success) return { kind: "ready", value: parsed.data.message };
    }
  } catch {
    // A failed or unreadable reply cannot supply options for this visit.
  }
  return { kind: "unavailable" };
}

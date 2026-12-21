import { z } from "zod";
import { captureClinicRequestContext, FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

export type PaymentEvidenceKind = "slip" | "photo";
export const PAYMENT_EVIDENCE_ACCEPT = "image/jpeg,image/png";
const MAX_PAYMENT_EVIDENCE_BYTES = 5 * 1024 * 1024;

export function isPaymentEvidenceImage(file: File): boolean {
  return file.size > 0 && file.size <= MAX_PAYMENT_EVIDENCE_BYTES &&
    (file.type === "image/jpeg" || file.type === "image/png");
}

const attachmentResult = z.strictObject({
  message: z.strictObject({
    state: z.literal("attached"),
    kind: z.enum(["slip", "photo"]),
  }),
});

/** One scoped POST. Anything other than the exact acknowledgement is unconfirmed. */
export async function attachPaymentEvidence(
  { payment, invoice, kind, file }: { payment: string; invoice: string; kind: PaymentEvidenceKind; file: File },
  signal: AbortSignal,
): Promise<boolean> {
  const token = nativeCsrfToken();
  if (!token || signal.aborted || !isPaymentEvidenceImage(file)) return false;
  const isCurrent = captureClinicRequestContext();
  try {
    const body = new FormData();
    body.set("payment", payment);
    body.set("invoice", invoice);
    body.set("kind", kind);
    body.set("file", file, file.type === "image/jpeg" ? "image.jpg" : "image.png");
    const response = await frappeRequest("clinic_ui.api.payment_evidence.attach", {
      method: "POST",
      body,
      signal,
      headers: { [FRAPPE_CSRF_HEADER]: token },
    });
    if (!response.ok || signal.aborted || !isCurrent()) return false;
    const result = attachmentResult.safeParse(await response.json());
    return !signal.aborted && isCurrent() && result.success && result.data.message.kind === kind;
  } catch {
    return false;
  }
}

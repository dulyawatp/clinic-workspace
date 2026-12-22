import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const certificateId = z.string().regex(/^[0-9a-f]{32}$/u);
const dateFormat = z.iso.date();
const queueItem = z.strictObject({
  certificate: certificateId,
  releasedAt: z.string().regex(/^\d{4}-\d{2}-\d{2} (?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d$/u)
    .refine((value) => dateFormat.safeParse(value.slice(0, 10)).success),
});
const errorEnvelope = z.object({
  code: z.string().optional(),
  message: z.object({ code: z.string() }).optional(),
});

export type CertificateQueueItem = z.infer<typeof queueItem>;
export type CertificateQueuePage = { page: number; items: CertificateQueueItem[]; hasNext: boolean };
type Outcome<T> = { kind: "ready"; value: T }
  | { kind: "denied" | "expired" | "forbidden" | "invalid" | "unavailable" };

async function post<T>(
  method: "list_queue" | "open_pdf",
  body: { page: number; query?: string; date?: string } | { certificate: string },
  signal: AbortSignal,
  read: (response: Response) => Promise<T | undefined>,
): Promise<Outcome<T>> {
  const token = nativeCsrfToken();
  if (!token) return { kind: "denied" };
  try {
    const response = await frappeRequest(`clinic_ui.api.certificate_queue.${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify(body),
      signal,
    });
    if (response.status === 401) return { kind: "expired" };
    if (response.status === 403) return { kind: "forbidden" };
    if (response.status === 422) {
      const parsed = errorEnvelope.safeParse(await response.json());
      if ((parsed.data?.message?.code ?? parsed.data?.code) === "VALIDATION") return { kind: "invalid" };
    }
    if (response.ok) {
      const value = await read(response);
      if (value !== undefined) return { kind: "ready", value };
    }
  } catch {
    // A failed or unreadable reply cannot supply a queue page or preview.
  }
  return { kind: "unavailable" };
}

export async function listCertificateQueue(
  page: number, query: string, date: string, signal: AbortSignal,
): Promise<Outcome<CertificateQueuePage> | { kind: "narrow" }> {
  const search = query.trim().toLowerCase();
  const day = date.trim();
  if (!Number.isSafeInteger(page) || page < 1 ||
      (search && !/^[0-9a-f]{1,32}$/u.test(search)) ||
      (day && !dateFormat.safeParse(day).success)) return { kind: "invalid" };

  const result = await post("list_queue", { page, ...(search ? { query: search } : {}), ...(day ? { date: day } : {}) }, signal, async (response) => {
    const rows = z.strictObject({
      page: z.literal(page),
      items: z.array(queueItem).max(20),
      hasNext: z.boolean(),
    });
    const narrow = z.strictObject({ page: z.literal(page), narrowSearch: z.literal(true) });
    const receipt = z.strictObject({ message: z.union([rows, narrow]) });
    const value = receipt.safeParse(await response.json()).data?.message;
    if (value && "narrowSearch" in value && response.status !== 200) return undefined;
    return value;
  });
  if (result.kind !== "ready") return result;
  if ("narrowSearch" in result.value) return { kind: "narrow" };
  return { kind: "ready", value: result.value };
}

export async function openCertificatePdf(certificate: string, signal: AbortSignal): Promise<Outcome<Blob>> {
  if (!certificateId.safeParse(certificate).success) return { kind: "invalid" };
  return post("open_pdf", { certificate }, signal, async (response) => {
    const mime = response.headers.get("Content-Type")?.split(";")[0]?.trim().toLowerCase();
    if (response.status !== 200 || response.redirected || mime !== "application/pdf") return undefined;
    const bytes = await response.arrayBuffer();
    const signature = [0x25, 0x50, 0x44, 0x46, 0x2d]; // %PDF-
    const prefix = new Uint8Array(bytes, 0, Math.min(bytes.byteLength, signature.length));
    if (!signature.every((byte, index) => prefix[index] === byte)) return undefined;
    return new Blob([bytes], { type: mime });
  });
}

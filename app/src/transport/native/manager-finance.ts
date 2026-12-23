import { z } from "zod";
import { frappeRequest, FRAPPE_CSRF_HEADER } from "./frappe";
import { isManagerAppointmentDate } from "./manager-appointments";
import { nativeCsrfToken } from "./session";

const method = "clinic_ui.api.manager_finance.";
export const financePeriodKeys = ["financePeriod", "financeStart", "financeEnd"] as const;
const date = z.string().refine(isManagerAppointmentDate);
const amount = z.string().regex(/^\d{1,28}(?:\.\d{1,9})?$/);
const count = z.number().int().nonnegative();
const scope = {
  today: date, start: date, end: date,
  revision: z.string().regex(/^[a-f0-9]{64}$/),
};
const buckets = {
  invoiced: amount, received: amount, outstanding: amount,
  invoiced_count: count, received_count: count, outstanding_count: count,
  channels: z.array(z.object({ mode: z.string().min(1).max(140), count, amount })),
  // Older publications omit the breakdown; omission and null both mean unavailable.
  transfer_accounts: z.array(z.object({ label: z.string().min(1), count, amount })).nullable().optional(),
  categories: z.array(z.object({
    category: z.enum(["consultation", "service", "medication"]), count, amount,
  })).nullable(),
};
const unavailable = z.object({ ...scope, state: z.enum(["unpublished", "incomplete", "stale"]) });
const publication = z.object({ ...scope, state: z.literal("ready") });
const report = publication.extend({
  published_at: z.string().regex(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?$/)
    .refine((value) => Number.isFinite(Date.parse(value))),
  currency: z.literal("THB"),
  days: z.array(z.object({ date, ...buckets })).min(1).max(366),
  totals: z.object(buckets),
});
const previewEnvelope = z.object({ message: z.union([publication, unavailable]) });
const reportEnvelope = z.object({ message: z.union([report, unavailable]) });

export type FinanceRange = { start: string; end: string };
export type FinanceRevision = z.infer<typeof publication>;
export type FinanceReport = z.infer<typeof report>;
export type FinanceBuckets = FinanceReport["totals"];
type Problem = { state: "denied" } | { state: "failed" };
type PreviewResult = z.infer<typeof previewEnvelope>["message"] | Problem;
type ReportResult = z.infer<typeof reportEnvelope>["message"] | Problem;

export function shiftFinanceDate(iso: string, offset: number) {
  const day = new Date(`${iso}T00:00:00Z`);
  day.setUTCDate(day.getUTCDate() + offset);
  return day.toISOString().slice(0, 10);
}

export function validFinanceRange(range: FinanceRange, today?: string) {
  const { start, end } = range;
  return isManagerAppointmentDate(start) && isManagerAppointmentDate(end) &&
    start <= end && (!today || end <= today) && end <= shiftFinanceDate(start, 365);
}

function matchesRange(result: FinanceRevision | z.infer<typeof unavailable>, range?: FinanceRange) {
  return validFinanceRange(result, result.today) && (range
    ? result.start === range.start && result.end === range.end
    : result.start === result.today && result.end === result.today);
}

function requestQuery(range?: FinanceRange) {
  return range ? `?${new URLSearchParams({ start: range.start, end: range.end })}` : "";
}

export async function readFinanceReport(range: FinanceRange | undefined, signal: AbortSignal): Promise<ReportResult> {
  try {
    const response = await frappeRequest(`${method}report${requestQuery(range)}`, { signal });
    if ([401, 403].includes(response.status)) return { state: "denied" };
    if (response.ok) {
      const parsed = reportEnvelope.safeParse(await response.json());
      if (parsed.success && matchesRange(parsed.data.message, range)) {
        const result = parsed.data.message;
        if (result.state !== "ready" || (
          result.days.at(-1)?.date === result.end &&
          result.days.every((day, index) => day.date === shiftFinanceDate(result.start, index))
        )) return result;
      }
    }
  } catch {
    // Suppress upstream diagnostics; the caller ignores cancelled scope.
  }
  return { state: "failed" };
}

async function previewResponse(response: Response, range?: FinanceRange): Promise<PreviewResult> {
  if ([401, 403].includes(response.status)) return { state: "denied" };
  if (!response.ok) return { state: "failed" };
  const parsed = previewEnvelope.safeParse(await response.json());
  return parsed.success && matchesRange(parsed.data.message, range) ? parsed.data.message : { state: "failed" };
}

export async function readFinancePreview(range: FinanceRange | undefined, signal: AbortSignal): Promise<PreviewResult> {
  try {
    return await previewResponse(await frappeRequest(`${method}preview${requestQuery(range)}`, { signal }), range);
  } catch {
    return { state: "failed" };
  }
}

export async function publishFinance({ start, end, revision }: FinanceRange & { revision: string }, signal: AbortSignal): Promise<PreviewResult> {
  try {
    const csrf = nativeCsrfToken();
    if (csrf) return await previewResponse(await frappeRequest(`${method}publish`, {
      method: "POST",
      signal,
      headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: csrf },
      body: JSON.stringify({ start, end, revision }),
    }), { start, end });
  } catch {
    // Unknown outcome: caller can check publication status, never replay.
  }
  return { state: "failed" };
}

import { z } from "zod";
import { frappeRequest } from "./frappe";

export const managerAppointmentStatuses = [
  "Scheduled", "Open", "Confirmed", "Checked In", "Checked Out", "Closed", "Cancelled", "No Show",
] as const;
export type ManagerAppointmentStatus = typeof managerAppointmentStatuses[number];
export type ManagerAppointmentFilters = {
  period: "week" | "month";
  anchor?: string;
  status?: ManagerAppointmentStatus;
};

export function isManagerAppointmentDate(value: string): boolean {
  if (!/^(?!0000)\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

const date = z.string().refine(isManagerAppointmentDate);
const status = z.enum([...managerAppointmentStatuses, "Other"]);
const count = z.number().refine((value) => Number.isSafeInteger(value) && value >= 0);
const label = z.string().refine((value) => value.trim().length > 0);
const report = z.object({
  start: date,
  end: date,
  total: count,
  status_counts: z.array(z.object({ status, count }).strict()).max(9),
  rows: z.array(z.object({
    reference: label,
    date,
    status,
    practitioner: label.nullable(),
  }).strict()).max(25),
  offset: count,
  limit: z.literal(25),
  filtered_total: count,
}).strict();
const envelope = z.object({ message: report });

type Report = z.infer<typeof report>;
export type ManagerAppointmentReport =
  | { state: "ready"; report: Report }
  | { state: "denied" }
  | { state: "failed" };

export function managerAppointmentQuery(filters: ManagerAppointmentFilters): URLSearchParams {
  const query = new URLSearchParams({ period: filters.period });
  if (filters.anchor) query.set("anchor", filters.anchor);
  if (filters.status) query.set("status", filters.status);
  return query;
}

function matchesRequest(data: Report, filters: ManagerAppointmentFilters, offset: number): boolean {
  const { start, end, total, status_counts, rows, limit, filtered_total } = data;
  const first = new Date(`${start}T00:00:00Z`);
  const last = new Date(`${end}T00:00:00Z`);
  if (filters.period === "week") {
    if (first.getUTCDay() !== 1 || last.getTime() - first.getTime() !== 6 * 86_400_000) return false;
  } else {
    const next = new Date(last);
    next.setUTCDate(last.getUTCDate() + 1);
    if (start.slice(0, 7) !== end.slice(0, 7) || first.getUTCDate() !== 1 || next.getUTCDate() !== 1)
      return false;
  }
  if (filters.anchor && (filters.anchor < start || filters.anchor > end)) return false;

  const counts = new Map(status_counts.map((entry) => [entry.status, entry.count]));
  const seenCounts = new Map<Report["rows"][number]["status"], number>();
  const expectedTotal = filters.status ? counts.get(filters.status) ?? 0 : total;
  return counts.size === status_counts.length &&
    status_counts.reduce((sum, entry) => sum + entry.count, 0) === total &&
    data.offset === offset && filtered_total === expectedTotal &&
    rows.length === Math.min(limit, Math.max(0, filtered_total - offset)) &&
    new Set(rows.map((row) => row.reference)).size === rows.length &&
    rows.every((row) => {
      const seen = (seenCounts.get(row.status) ?? 0) + 1;
      seenCounts.set(row.status, seen);
      return row.date >= start && row.date <= end && (!filters.status || row.status === filters.status) &&
        seen <= (counts.get(row.status) ?? 0);
    });
}

export async function readNativeManagerAppointments(
  filters: ManagerAppointmentFilters,
  offset: number,
  signal: AbortSignal,
): Promise<ManagerAppointmentReport> {
  const query = managerAppointmentQuery(filters);
  if (offset > 0) query.set("offset", String(offset));
  try {
    const response = await frappeRequest(`clinic_ui.api.manager_appointments.report?${query}`, {
      method: "GET",
      signal,
    });
    if (response.status === 401 || response.status === 403) return { state: "denied" };
    if (response.ok) {
      const parsed = envelope.safeParse(await response.json());
      if (parsed.success && matchesRequest(parsed.data.message, filters, offset))
        return { state: "ready", report: parsed.data.message };
    }
  } catch {
    // Do not display upstream diagnostics. Aborted results are ignored by caller.
  }
  return { state: "failed" };
}

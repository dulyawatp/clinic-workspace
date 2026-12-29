import type { AppError } from "../../domain/errors";
import { mapHttpError } from "../error-map";
import {
  hasExactKeys,
  isCalendarDate,
  isProductionPatientReference,
  isRecord,
  isSafeAppointmentLabel,
  type NativeAppointmentItem,
  type NativeAppointmentLink,
  type NativeLimitedAppointmentItem,
  readLimitedLink,
  readNativeAppointmentListItem,
} from "./appointment";
import {
  captureClinicRequestContext,
  clinicRequestWorkspace,
  frappeRequest,
} from "./frappe";
import { classifyNativeForbidden } from "./session";

const METHOD = "clinic_ui.api.appointments.calendar";
const WINDOW_KEYS = ["view", "site_today", "start_date", "end_date", "items"];

export type AppointmentCalendarView = "day" | "week" | "list";
export type AppointmentCalendarItem = (
  | NativeLimitedAppointmentItem
  | NativeAppointmentItem
) & {
  practitioner: NativeAppointmentLink | null;
  appointment_type: string | null;
};

export interface AppointmentCalendar {
  view: AppointmentCalendarView;
  site_today: string;
  start_date: string;
  end_date: string;
  items: AppointmentCalendarItem[];
}

function unavailable(): AppError {
  return { code: "UPSTREAM_UNAVAILABLE", retryable: true };
}

function windowEnd(start: string, view: AppointmentCalendarView): string {
  // UTC arithmetic on an ISO civil date; do not interpret it in the browser's
  // timezone or derive site_today from the browser clock.
  const end = new Date(`${start}T00:00:00Z`);
  end.setUTCDate(end.getUTCDate() + (view === "day" ? 0 : 6));
  return end.toISOString().replace(/T.*$/, "");
}

function readCalendar(
  body: unknown,
  view: AppointmentCalendarView,
  date: string | undefined,
  workspace: "REC" | "DOC",
): AppointmentCalendar {
  if (!isRecord(body) || !isRecord(body.message)) throw unavailable();
  const window = body.message;
  const { site_today, start_date, end_date } = window;
  if (
    !hasExactKeys(window, WINDOW_KEYS) ||
    window.view !== view ||
    !isCalendarDate(site_today) ||
    !isCalendarDate(start_date) ||
    start_date !== (date ?? site_today) ||
    !isCalendarDate(end_date) ||
    end_date !== windowEnd(start_date, view) ||
    !Array.isArray(window.items)
  )
    throw unavailable();

  const seen = new Set<string>();
  const items = window.items.map((value: unknown): AppointmentCalendarItem => {
    if (!isRecord(value)) throw unavailable();
    const { practitioner, appointment_type, ...projection } = value;
    // The list reader checks the exact keys after removing the two required
    // calendar fields. Match the selected workspace, not a cohort of rows.
    const row = readNativeAppointmentListItem(projection);
    const limited = "patient_number" in row;
    if (
      limited !== (workspace === "REC") ||
      ("workspace_patient_id" in row &&
        !isProductionPatientReference(row.workspace_patient_id)) ||
      row.appointment_date < start_date ||
      row.appointment_date > end_date ||
      row.appointment_time !== row.appointment_time.trim() ||
      /[\r\n\u2028\u2029]$/.test(row.status) ||
      seen.has(row.appointment_id)
    )
      throw unavailable();
    const link = practitioner === null ? null : readLimitedLink(practitioner);
    if (
      (practitioner !== null &&
        (!link || link.id === "XXXXXXXX" || link.label === "XXXXXXXX")) ||
      (appointment_type !== null &&
        (!isSafeAppointmentLabel(appointment_type) ||
          appointment_type === "XXXXXXXX"))
    )
      throw unavailable();
    seen.add(row.appointment_id);
    return { ...row, practitioner: link, appointment_type };
  });
  return { view, site_today, start_date, end_date, items };
}

export async function fetchAppointmentCalendar(
  view: AppointmentCalendarView,
  date: string | undefined,
  signal: AbortSignal,
): Promise<AppointmentCalendar> {
  signal.throwIfAborted();
  const workspace = clinicRequestWorkspace();
  const isCurrent = captureClinicRequestContext();
  if (
    (workspace !== "REC" && workspace !== "DOC") ||
    (view !== "day" && view !== "week" && view !== "list") ||
    (date !== undefined && !isCalendarDate(date))
  )
    throw unavailable();

  const params = new URLSearchParams({ view });
  if (date !== undefined) params.set("date", date);
  try {
    const response = await frappeRequest(`${METHOD}?${params}`, {
      method: "GET",
      signal,
    });
    signal.throwIfAborted();
    if (response.status === 401)
      throw { code: "AUTH_EXPIRED", retryable: false } satisfies AppError;
    if (response.status === 403) throw await classifyNativeForbidden(signal);
    if (response.status === 404)
      throw { code: "UNSUPPORTED", retryable: false } satisfies AppError;

    const body: unknown = await response.json().catch(() => null);
    if (!isCurrent()) throw unavailable();
    if (!response.ok) throw mapHttpError(response.status, body);
    return readCalendar(body, view, date, workspace);
  } finally {
    signal.throwIfAborted();
  }
}

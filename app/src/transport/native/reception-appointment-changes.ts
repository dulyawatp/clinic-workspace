import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const METHOD = "clinic_ui.api.reception_appointment_changes";
// Frappe's modified is a site-local wall clock, not an offset timestamp.
const VERSION = /^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?$/;
const DATE = /^(\d{4})-(\d{2})-(\d{2})$/;
const TIME = /^([01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$/;
const SLOT_TIME = /^([01]\d|2[0-3]):[0-5]\d:[0-5]\d$/;
const VISIT_END_TIME = /^([01]\d|2[0-3]):[0-5]\d$/;
const STATUS = /^[A-Za-z][A-Za-z0-9 _-]{0,63}$/;

export type AppointmentChangeErrorKind =
  | "stale"
  | "unavailable"
  | "denied"
  | "uncertain";

export class AppointmentChangeError extends Error {
  readonly kind: AppointmentChangeErrorKind;

  constructor(kind: AppointmentChangeErrorKind) {
    super(kind);
    this.name = "AppointmentChangeError";
    this.kind = kind;
  }
}

export type AppointmentLinkField =
  | "practitioner"
  | "department"
  | "service_unit";
export type AppointmentLinkOption = { id: string; label: string };

export interface AppointmentChangeIdentity {
  appointment_id: string;
  base_modified: string;
}

export interface AppointmentOptionsInput extends AppointmentChangeIdentity {
  field: AppointmentLinkField;
  txt: string;
  department?: string;
}

export interface AppointmentOptionsResult {
  options: AppointmentLinkOption[];
}

export interface AppointmentAvailabilityInput
  extends AppointmentChangeIdentity {
  appointment_date: string;
  practitioner: string;
  department: string | null;
}

export interface AppointmentSlot {
  appointment_time: string;
  end_time: string;
  service_unit: string | null;
  service_unit_label: string | null;
  visit_end_time?: string | null;
}

export interface AppointmentAvailabilityResult {
  slots: AppointmentSlot[];
}

interface RescheduleBase extends AppointmentChangeIdentity {
  appointment_date: string;
}

export type AppointmentRescheduleInput =
  | (RescheduleBase & {
      appointment_for?: "Practitioner";
      practitioner: string;
      department: string | null;
      appointment_time: string;
      service_unit: string | null;
    })
  | (RescheduleBase & {
      appointment_for?: "Department";
      department: string;
    })
  | (RescheduleBase & {
      appointment_for?: "Service Unit";
      service_unit: string;
    });

export interface AppointmentChangeResult {
  appointment_id: string;
  modified: string;
  status: string;
  appointment_date: string;
  appointment_time: string;
  visit_end_time?: string | null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function hasExactKeys(
  value: Record<string, unknown>,
  keys: readonly string[],
): boolean {
  return (
    Object.keys(value).length === keys.length &&
    keys.every((key) => Object.hasOwn(value, key))
  );
}

function onlyKeys(
  value: Record<string, unknown>,
  required: readonly string[],
  optional: readonly string[] = [],
): boolean {
  const allowed = new Set([...required, ...optional]);
  return (
    required.every((key) => Object.hasOwn(value, key)) &&
    Object.keys(value).every((key) => allowed.has(key))
  );
}

function isSafeId(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.trim() === value &&
    value.length > 0 &&
    value.length <= 256 &&
    ![...value].some((char) => {
      const code = char.charCodeAt(0);
      return code < 32 || code === 127;
    })
  );
}

function isLinkIdentifier(value: unknown): value is string {
  return isSafeId(value) && [...value].length <= 140;
}

function isSafeLabel(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    value.trim() === value &&
    [...value].length <= 140 &&
    !/[<>\p{Cc}\p{Cf}\p{Cs}]/u.test(value)
  );
}

function isCalendarDate(value: unknown): value is string {
  if (typeof value !== "string") return false;
  const match = DATE.exec(value);
  if (match === null) return false;
  const [, yearText, monthText, dayText] = match;
  if (
    yearText === undefined ||
    monthText === undefined ||
    dayText === undefined
  )
    return false;
  const year = Number(yearText);
  const month = Number(monthText);
  const day = Number(dayText);
  const parsed = new Date(Date.UTC(year, month - 1, day));
  return (
    parsed.getUTCFullYear() === year &&
    parsed.getUTCMonth() === month - 1 &&
    parsed.getUTCDate() === day
  );
}

export function normalizeVersion(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const match = VERSION.exec(value);
  if (!match || !isCalendarDate(match[1]) || !match[2] || !TIME.test(match[2]))
    return null;
  const fraction = (match[3] ?? "").replace(/0+$/, "");
  return `${match[1]} ${match[2]}${fraction ? `.${fraction}` : ""}`;
}

function normalizeTime(value: unknown): string | null {
  if (typeof value !== "string" || !TIME.test(value)) return null;
  return value.length === 5 ? `${value}:00` : value;
}

function minuteOfDay(value: string): number {
  return Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5));
}

function parseVisitEndTime(
  value: Record<string, unknown>,
  start: string,
): string | null | undefined {
  if (!Object.hasOwn(value, "visit_end_time")) return undefined;
  const end = value.visit_end_time;
  if (end === null) return null;
  if (typeof end !== "string" || !VISIT_END_TIME.test(end)) invalid();
  const startMinute =
    start.length === 5
      ? start
      : start.length === 8 && start.endsWith(":00")
        ? start.slice(0, 5)
        : null;
  if (startMinute === null || minuteOfDay(end) <= minuteOfDay(startMinute))
    invalid();
  return end;
}

function invalid(): never {
  throw new AppointmentChangeError("uncertain");
}

function validIdentity(value: Record<string, unknown>): boolean {
  return (
    isSafeId(value.appointment_id) &&
    normalizeVersion(value.base_modified) !== null
  );
}

function isAbort(error: unknown): boolean {
  return (
    typeof error === "object" &&
    error !== null &&
    "name" in error &&
    (error as { name?: unknown }).name === "AbortError"
  );
}

function failureKind(
  status: number,
  body: unknown,
  write: boolean,
): AppointmentChangeErrorKind {
  if (status === 401 || status === 403) return "denied";
  if (status === 404) return write ? "uncertain" : "unavailable";
  if (status === 409 && isRecord(body) && hasExactKeys(body, ["code"])) {
    if (body.code === "STALE_VERSION") return "stale";
    if (body.code === "SLOT_UNAVAILABLE") return "unavailable";
  }
  return "uncertain";
}

async function post<T>(
  action: string,
  payload: Record<string, unknown>,
  parse: (message: unknown, expectedId: string) => T,
  expectedId: string,
  write: boolean,
  signal?: AbortSignal,
  visitTiming = false,
): Promise<T> {
  const token = nativeCsrfToken();
  if (!token) throw new AppointmentChangeError("denied");

  let response: Response;
  try {
    response = await frappeRequest(`${METHOD}.${action}`, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        [FRAPPE_CSRF_HEADER]: token,
        ...(visitTiming ? { "X-Clinic-Visit-Timing": "1" } : {}),
      },
      body: JSON.stringify(payload),
      signal,
      redirect: "error",
    });
  } catch (error) {
    if (!write && (isAbort(error) || signal?.aborted)) throw error;
    throw new AppointmentChangeError("uncertain");
  }

  let body: unknown = null;
  try {
    body = await response.json();
  } catch (error) {
    if (write) throw new AppointmentChangeError("uncertain");
    if (isAbort(error) || signal?.aborted) throw error;
  }

  if (!response.ok) {
    throw new AppointmentChangeError(failureKind(response.status, body, write));
  }
  if (!isRecord(body) || !hasExactKeys(body, ["message"])) invalid();
  try {
    return parse(body.message, expectedId);
  } catch (error) {
    if (error instanceof AppointmentChangeError) throw error;
    throw new AppointmentChangeError("uncertain");
  }
}

function parseOptionsResult(value: unknown): AppointmentOptionsResult {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ["options"]) ||
    !Array.isArray(value.options)
  )
    invalid();
  const seen = new Set<string>();
  const options = value.options.map((row: unknown): AppointmentLinkOption => {
    if (
      !isRecord(row) ||
      !hasExactKeys(row, ["id", "label"]) ||
      !isLinkIdentifier(row.id) ||
      !isSafeLabel(row.label) ||
      seen.has(row.id)
    )
      invalid();
    seen.add(row.id);
    return { id: row.id, label: row.label };
  });
  return { options };
}

function parseAvailabilityResult(
  value: unknown,
): AppointmentAvailabilityResult {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ["slots"]) ||
    !Array.isArray(value.slots)
  )
    invalid();
  const slots = value.slots.map((row: unknown): AppointmentSlot => {
    if (
      !isRecord(row) ||
      !onlyKeys(
        row,
        [
          "appointment_time",
          "end_time",
          "service_unit",
          "service_unit_label",
        ],
        ["visit_end_time"],
      )
    )
      invalid();
    if (
      typeof row.appointment_time !== "string" ||
      !SLOT_TIME.test(row.appointment_time) ||
      typeof row.end_time !== "string" ||
      !SLOT_TIME.test(row.end_time) ||
      (row.service_unit !== null && !isLinkIdentifier(row.service_unit)) ||
      (row.service_unit_label !== null && !isSafeLabel(row.service_unit_label))
    )
      invalid();
    const visitEnd = parseVisitEndTime(row, row.appointment_time);
    const slot: AppointmentSlot = {
      appointment_time: row.appointment_time,
      end_time: row.end_time,
      service_unit: row.service_unit,
      service_unit_label: row.service_unit_label,
    };
    if (visitEnd !== undefined) slot.visit_end_time = visitEnd;
    return slot;
  });
  return { slots };
}

interface WriteReadbackExpectation {
  expectedId: string;
  baseModified: string;
  appointmentDate?: string;
  appointmentTime?: string;
  expectedStatus?: string;
}

function parseWriteResult(
  value: unknown,
  expected: WriteReadbackExpectation,
  visitTiming = false,
): AppointmentChangeResult {
  if (
    !isRecord(value) ||
    !onlyKeys(
      value,
      [
        "appointment_id",
        "modified",
        "status",
        "appointment_date",
        "appointment_time",
      ],
      visitTiming ? ["visit_end_time"] : [],
    )
  )
    invalid();
  const modified = normalizeVersion(value.modified);
  const baseModified = normalizeVersion(expected.baseModified);
  if (
    !isSafeId(value.appointment_id) ||
    value.appointment_id !== expected.expectedId ||
    typeof value.modified !== "string" ||
    modified === null ||
    baseModified === null ||
    modified === baseModified ||
    typeof value.status !== "string" ||
    !STATUS.test(value.status) ||
    !isCalendarDate(value.appointment_date) ||
    typeof value.appointment_time !== "string" ||
    !TIME.test(value.appointment_time) ||
    (expected.appointmentDate !== undefined &&
      value.appointment_date !== expected.appointmentDate) ||
    (expected.appointmentTime !== undefined &&
      normalizeTime(value.appointment_time) !==
        normalizeTime(expected.appointmentTime)) ||
    (expected.expectedStatus !== undefined &&
      value.status !== expected.expectedStatus)
  )
    invalid();
  const visitEnd = visitTiming
    ? parseVisitEndTime(value, value.appointment_time)
    : undefined;
  const result: AppointmentChangeResult = {
    appointment_id: value.appointment_id,
    modified: value.modified,
    status: value.status,
    appointment_date: value.appointment_date,
    appointment_time: value.appointment_time,
  };
  if (visitEnd !== undefined) result.visit_end_time = visitEnd;
  return result;
}

export async function options(
  input: AppointmentOptionsInput,
  signal?: AbortSignal,
): Promise<AppointmentOptionsResult> {
  if (
    !isRecord(input) ||
    !onlyKeys(
      input,
      ["appointment_id", "base_modified", "field", "txt"],
      ["department"],
    ) ||
    !validIdentity(input) ||
    (input.field !== "practitioner" &&
      input.field !== "department" &&
      input.field !== "service_unit") ||
    typeof input.txt !== "string" ||
    [...input.txt].length > 256 ||
    (input.department !== undefined && !isLinkIdentifier(input.department))
  )
    invalid();
  const payload: Record<string, unknown> = {
    appointment_id: input.appointment_id,
    base_modified: input.base_modified,
    field: input.field,
    txt: input.txt,
  };
  if (input.department !== undefined) payload.department = input.department;
  return post(
    "options",
    payload,
    (message) => parseOptionsResult(message),
    input.appointment_id,
    false,
    signal,
  );
}

export async function availability(
  input: AppointmentAvailabilityInput,
  signal?: AbortSignal,
): Promise<AppointmentAvailabilityResult> {
  if (
    !isRecord(input) ||
    !onlyKeys(input, [
      "appointment_id",
      "base_modified",
      "appointment_date",
      "practitioner",
      "department",
    ]) ||
    !validIdentity(input) ||
    !isCalendarDate(input.appointment_date) ||
    !isLinkIdentifier(input.practitioner) ||
    (input.department !== null && !isLinkIdentifier(input.department))
  )
    invalid();
  return post(
    "availability",
    {
      appointment_id: input.appointment_id,
      base_modified: input.base_modified,
      appointment_date: input.appointment_date,
      practitioner: input.practitioner,
      department: input.department,
    },
    (message) => parseAvailabilityResult(message),
    input.appointment_id,
    false,
    signal,
    true,
  );
}

export async function reschedule(
  input: AppointmentRescheduleInput,
  signal?: AbortSignal,
): Promise<AppointmentChangeResult> {
  if (
    !isRecord(input) ||
    !validIdentity(input) ||
    !isCalendarDate(input.appointment_date)
  )
    invalid();
  const requestedFor = input.appointment_for;
  if (
    requestedFor !== undefined &&
    requestedFor !== "Practitioner" &&
    requestedFor !== "Department" &&
    requestedFor !== "Service Unit"
  )
    invalid();
  const inferred =
    requestedFor ??
    (Object.hasOwn(input, "practitioner")
      ? "Practitioner"
      : Object.hasOwn(input, "service_unit")
        ? "Service Unit"
        : "Department");
  let payload: Record<string, unknown>;
  let selectedTime: string | undefined;
  if (inferred === "Practitioner") {
    if (
      !onlyKeys(
        input,
        [
          "appointment_id",
          "base_modified",
          "appointment_date",
          "practitioner",
          "department",
          "appointment_time",
          "service_unit",
        ],
        ["appointment_for"],
      ) ||
      !isLinkIdentifier(input.practitioner) ||
      (input.department !== null && !isLinkIdentifier(input.department)) ||
      typeof input.appointment_time !== "string" ||
      !TIME.test(input.appointment_time) ||
      (input.service_unit !== null && !isLinkIdentifier(input.service_unit))
    )
      invalid();
    selectedTime = input.appointment_time;
    payload = {
      appointment_id: input.appointment_id,
      base_modified: input.base_modified,
      appointment_date: input.appointment_date,
      practitioner: input.practitioner,
      department: input.department,
      appointment_time: input.appointment_time,
      service_unit: input.service_unit,
    };
  } else if (inferred === "Department") {
    if (
      !onlyKeys(
        input,
        ["appointment_id", "base_modified", "appointment_date", "department"],
        ["appointment_for"],
      ) ||
      !isLinkIdentifier(input.department)
    )
      invalid();
    payload = {
      appointment_id: input.appointment_id,
      base_modified: input.base_modified,
      appointment_date: input.appointment_date,
      department: input.department,
    };
  } else {
    if (
      !onlyKeys(
        input,
        ["appointment_id", "base_modified", "appointment_date", "service_unit"],
        ["appointment_for"],
      ) ||
      !isLinkIdentifier(input.service_unit)
    )
      invalid();
    payload = {
      appointment_id: input.appointment_id,
      base_modified: input.base_modified,
      appointment_date: input.appointment_date,
      service_unit: input.service_unit,
    };
  }
  return post(
    "reschedule",
    payload,
    (message) =>
      parseWriteResult(
        message,
        {
          expectedId: input.appointment_id,
          baseModified: input.base_modified,
          appointmentDate: input.appointment_date,
          ...(selectedTime !== undefined
            ? { appointmentTime: selectedTime }
            : {}),
        },
        inferred === "Practitioner",
      ),
    input.appointment_id,
    true,
    signal,
    inferred === "Practitioner",
  );
}

export async function cancel(
  input: AppointmentChangeIdentity,
  signal?: AbortSignal,
): Promise<AppointmentChangeResult> {
  if (
    !isRecord(input) ||
    !onlyKeys(input, ["appointment_id", "base_modified"]) ||
    !validIdentity(input)
  )
    invalid();
  return post(
    "cancel",
    {
      appointment_id: input.appointment_id,
      base_modified: input.base_modified,
    },
    (message) =>
      parseWriteResult(message, {
        expectedId: input.appointment_id,
        baseModified: input.base_modified,
        expectedStatus: "Cancelled",
      }),
    input.appointment_id,
    true,
    signal,
  );
}

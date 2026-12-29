import type { AppError } from "../../domain/errors";
import { mapHttpError } from "../error-map";
import { frappeRequest } from "./frappe";
import { classifyNativeForbidden } from "./session";

const APPOINTMENTS_METHOD =
  "clinic_ui.api.appointments.synthetic_appointments";
const VIEW_METHOD = "clinic_ui.api.appointments.view";

function unavailable(): AppError {
  return { code: "UPSTREAM_UNAVAILABLE", retryable: true };
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * The canonical DTO fields. A native docname is a *value* in
 * `workspace_patient_id` or `appointment_id`, never a raw alternate field such
 * as `patient` or `name`.
 */
const COMMON_ITEM_KEYS = [
  "appointment_id",
  "appointment_date",
  "appointment_time",
  "status",
] as const;
const ITEM_KEYS = [...COMMON_ITEM_KEYS, "workspace_patient_id"] as const;
const LIMITED_ITEM_KEYS = [...COMMON_ITEM_KEYS, "patient_number", "patient_display_name"] as const;
const DETAIL_KEYS = [...ITEM_KEYS, "modified"] as const;
const READ_KEYS = [...DETAIL_KEYS, "can_reschedule", "can_checkin"] as const;
const LIMITED_READ_KEYS = [...LIMITED_ITEM_KEYS, "modified", "can_reschedule", "can_checkin"] as const;
const LIMITED_OPTIONAL_KEYS = [
  "can_cancel",
  "appointment_for",
  "practitioner",
  "department",
  "service_unit",
  "site_today",
] as const;
const APPOINTMENT_FOR_VALUES = ["Practitioner", "Department", "Service Unit"] as const;

const ISO_DATE = /^(\d{4})-(\d{2})-(\d{2})$/;
const TIME = /^([01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$/;
const STATUS = /^[A-Za-z][A-Za-z0-9 _-]{0,63}$/;
const VERSION =
  /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?$/;

/** Opaque workspace ids only: trimmed, bounded, no control characters. */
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

export function isProductionPatientReference(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.length <= 808 &&
    /^cpr1_[A-Za-z0-9_-]+$/.test(value)
  );
}

function isPatientReference(value: unknown): value is string {
  return isSafeId(value) || isProductionPatientReference(value);
}

function isSafePatientDisplayName(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 &&
    value.trim() === value && value !== "XXXXXXXX" &&
    [...value].length <= 140 && !/[<>\p{Cc}\p{Cf}\p{Cs}]/u.test(value);
}

export function isSafeAppointmentLabel(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 &&
    value.trim() === value && [...value].length <= 140 &&
    !/[<>\p{Cc}\p{Cf}\p{Cs}]/u.test(value);
}

export function readLimitedLink(value: unknown): NativeAppointmentLink | null {
  if (!isRecord(value) || !hasExactKeys(value, ["id", "label"])) return null;
  if (!isSafeId(value.id) || [...value.id].length > 140 ||
      !isSafeAppointmentLabel(value.label))
    return null;
  return { id: value.id, label: value.label };
}

/** Transport grammar only; site-specific Patient number qualification is server-owned. */
function isPatientNumber(value: unknown): value is string {
  return typeof value === "string" && value.length <= 140 &&
    /[0-9]/.test(value) && !/[^A-Za-z0-9-]/.test(value) &&
    !value.startsWith("-") && !value.endsWith("-");
}

export function isCalendarDate(value: unknown): value is string {
  if (typeof value !== "string" || value.length !== 10) return false;
  const match = ISO_DATE.exec(value);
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
  if (year === 0) return false;
  const parsed = new Date(0);
  parsed.setUTCFullYear(year, month - 1, day);
  return (
    parsed.getUTCFullYear() === year &&
    parsed.getUTCMonth() === month - 1 &&
    parsed.getUTCDate() === day
  );
}

export function hasExactKeys(
  value: Record<string, unknown>,
  keys: readonly string[],
): boolean {
  return (
    Object.keys(value).length === keys.length &&
    keys.every((key) => Object.hasOwn(value, key))
  );
}

function readCommonItemFields(value: Record<string, unknown>): NativeAppointmentFields {
  if (
    !isSafeId(value.appointment_id) ||
    !isCalendarDate(value.appointment_date) ||
    typeof value.appointment_time !== "string" ||
    !TIME.test(value.appointment_time) ||
    typeof value.status !== "string" ||
    !STATUS.test(value.status)
  )
    throw unavailable();
  return {
    appointment_id: value.appointment_id,
    appointment_date: value.appointment_date,
    appointment_time: value.appointment_time,
    status: value.status,
  };
}

function readItemFields(value: Record<string, unknown>): NativeAppointmentItem {
  if (!isPatientReference(value.workspace_patient_id)) throw unavailable();
  return { ...readCommonItemFields(value), workspace_patient_id: value.workspace_patient_id };
}

function readLimitedItemFields(value: Record<string, unknown>): NativeLimitedAppointmentItem {
  if (
    (value.patient_number !== null && !isPatientNumber(value.patient_number)) ||
    !isSafePatientDisplayName(value.patient_display_name)
  )
    throw unavailable();
  return {
    ...readCommonItemFields(value),
    patient_number: value.patient_number,
    patient_display_name: value.patient_display_name,
  };
}

/**
 * One appointment row from the list or a detail payload. Only the canonical DTO
 * fields are accepted; the identifier fields may carry an alias or a native
 * docname, but a raw alternate field is refused.
 */
export function readNativeAppointmentItem(value: unknown): NativeAppointmentItem {
  if (!isRecord(value) || !hasExactKeys(value, ITEM_KEYS)) throw unavailable();
  return readItemFields(value);
}

/** Only the native list can return the limited read projection. */
export function readNativeAppointmentListItem(value: unknown): NativeAppointmentItem | NativeLimitedAppointmentItem {
  if (isRecord(value) && hasExactKeys(value, LIMITED_ITEM_KEYS))
    return readLimitedItemFields(value);
  return readNativeAppointmentItem(value);
}

interface NativeAppointmentFields {
  appointment_id: string;
  appointment_date: string;
  appointment_time: string;
  status: string;
}

export interface NativeAppointmentItem extends NativeAppointmentFields {
  workspace_patient_id: string;
}

export interface NativeLimitedAppointmentItem extends NativeAppointmentFields {
  patient_number: string | null;
  patient_display_name: string;
}

export type NativeAppointmentFor = (typeof APPOINTMENT_FOR_VALUES)[number];
export interface NativeAppointmentLink {
  id: string;
  label: string;
}

/** The six-field detail contract: the list fields plus the version token. */
export interface NativeAppointmentDetail extends NativeAppointmentItem {
  modified: string;
}

/** Authorized read detail; only non-fixtures can expose a native docname. */
interface NativeLegacyAppointmentRead extends NativeAppointmentDetail {
  can_reschedule: boolean;
  can_checkin: boolean;
  is_fixture?: boolean;
  native_appointment_id?: string;
  native_checkin_enabled?: boolean;
  encounter_launch_policy?: "production" | "legacy";
  patient_display_name?: string;
}

export interface NativeLimitedAppointmentRead extends NativeLimitedAppointmentItem {
  modified: string;
  can_reschedule: boolean;
  can_checkin: false;
  can_cancel?: boolean;
  appointment_for?: NativeAppointmentFor;
  practitioner?: NativeAppointmentLink;
  department?: NativeAppointmentLink;
  service_unit?: NativeAppointmentLink;
  site_today?: string;
  /** Server-confirmed current queue; appointment_id is the native target. */
  reception_intake_eligible?: true;
  is_fixture?: never;
  native_appointment_id?: never;
  native_checkin_enabled?: never;
  encounter_launch_policy?: never;
}

export type NativeAppointmentRead = NativeLegacyAppointmentRead | NativeLimitedAppointmentRead;

/**
 * Parser for the write-result appointment. Only the canonical detail fields are
 * accepted; a raw alternate identifier field or a malformed version fails the
 * whole write.
 */
export function parseNativeAppointmentDetail(
  value: unknown,
  expectedId?: string,
): NativeAppointmentDetail {
  if (!isRecord(value) || !hasExactKeys(value, DETAIL_KEYS))
    throw unavailable();
  return readDetailFields(value, expectedId);
}

/** Detail fields shared by the write result and the versioned read. */
function readDetailFields(
  value: Record<string, unknown>,
  expectedId?: string,
): NativeAppointmentDetail {
  const item = readItemFields(value);
  return { ...item, modified: readVersion(value.modified, item.appointment_id, expectedId) };
}

function readVersion(modified: unknown, appointmentId: string, expectedId?: string): string {
  if (
    typeof modified !== "string" ||
    modified.length > 64 ||
    !VERSION.test(modified) ||
    (expectedId !== undefined && appointmentId !== expectedId)
  )
    throw unavailable();
  return modified;
}

/**
 * Parser for `appointments.view`. Older endpoints can omit fixture identity.
 * Never infer it from an ID, status, date, or unrelated action flags.
 */
export function parseNativeAppointmentRead(
  value: unknown,
  expectedId?: string,
): NativeAppointmentRead {
  if (!isRecord(value)) throw unavailable();
  if (Object.hasOwn(value, "patient_number")) {
    const optionalKeys = LIMITED_OPTIONAL_KEYS.filter((key) => Object.hasOwn(value, key));
    const hasIntake = Object.hasOwn(value, "reception_intake_eligible");
    const hasCancel = Object.hasOwn(value, "can_cancel");
    if (!hasExactKeys(value, [
      ...LIMITED_READ_KEYS,
      ...(hasIntake ? ["reception_intake_eligible"] : []),
      ...optionalKeys,
    ]) ||
      (hasIntake && value.reception_intake_eligible !== true) ||
      typeof value.can_reschedule !== "boolean" ||
      value.can_checkin !== false ||
      (hasCancel && typeof value.can_cancel !== "boolean") ||
      (Object.hasOwn(value, "appointment_for") &&
        (typeof value.appointment_for !== "string" ||
          !APPOINTMENT_FOR_VALUES.some((option) => option === value.appointment_for))) ||
      (Object.hasOwn(value, "site_today") &&
        (typeof value.site_today !== "string" || !isCalendarDate(value.site_today))))
      throw unavailable();
    const practitioner = Object.hasOwn(value, "practitioner")
      ? readLimitedLink(value.practitioner) : undefined;
    const department = Object.hasOwn(value, "department")
      ? readLimitedLink(value.department) : undefined;
    const serviceUnit = Object.hasOwn(value, "service_unit")
      ? readLimitedLink(value.service_unit) : undefined;
    if (practitioner === null || department === null || serviceUnit === null)
      throw unavailable();
    const item = readLimitedItemFields(value);
    return {
      ...item,
      modified: readVersion(value.modified, item.appointment_id, expectedId),
      can_reschedule: value.can_reschedule,
      can_checkin: false,
      ...(hasCancel ? { can_cancel: value.can_cancel === true } : {}),
      ...(Object.hasOwn(value, "appointment_for")
        ? { appointment_for: value.appointment_for as NativeAppointmentFor } : {}),
      ...(practitioner ? { practitioner } : {}),
      ...(department ? { department } : {}),
      ...(serviceUnit ? { service_unit: serviceUnit } : {}),
      ...(Object.hasOwn(value, "site_today")
        ? { site_today: value.site_today as string } : {}),
      ...(hasIntake ? { reception_intake_eligible: true } : {}),
    };
  }
  const hasFixture = Object.hasOwn(value, "is_fixture");
  const hasNativeId = Object.hasOwn(value, "native_appointment_id");
  const hasNativeCheckin = Object.hasOwn(value, "native_checkin_enabled");
  const hasPatientName = Object.hasOwn(value, "patient_display_name");
  const hasPolicy = Object.hasOwn(value, "encounter_launch_policy");
  if (!hasExactKeys(value, [
    ...READ_KEYS,
    ...(hasFixture ? ["is_fixture"] : []),
    ...(hasNativeId ? ["native_appointment_id"] : []),
    ...(hasNativeCheckin ? ["native_checkin_enabled"] : []),
    ...(hasPatientName ? ["patient_display_name"] : []),
    ...(hasPolicy ? ["encounter_launch_policy"] : []),
  ]))
    throw unavailable();
  const detail = readDetailFields(value, expectedId);
  if (
    typeof value.can_reschedule !== "boolean" ||
    typeof value.can_checkin !== "boolean" ||
    (hasFixture && typeof value.is_fixture !== "boolean") ||
    (hasNativeCheckin && typeof value.native_checkin_enabled !== "boolean") ||
    (hasPolicy && (value.is_fixture !== false ||
      (value.encounter_launch_policy !== "production" && value.encounter_launch_policy !== "legacy"))) ||
    (hasNativeId && (value.is_fixture !== false || !isSafeId(value.native_appointment_id)))
  )
    throw unavailable();
  return {
    ...detail,
    can_reschedule: value.can_reschedule,
    can_checkin: value.can_checkin,
    ...(value.encounter_launch_policy === "production" || value.encounter_launch_policy === "legacy"
      ? { encounter_launch_policy: value.encounter_launch_policy } : {}),
    ...(typeof value.is_fixture === "boolean" ? { is_fixture: value.is_fixture } : {}),
    ...(typeof value.native_checkin_enabled === "boolean"
      ? { native_checkin_enabled: value.native_checkin_enabled }
      : {}),
    ...(typeof value.native_appointment_id === "string"
      ? { native_appointment_id: value.native_appointment_id }
      : {}),
    // Bad optional identity text must not break the existing detail or actions.
    ...(hasPatientName && value.is_fixture === false &&
      isSafePatientDisplayName(value.patient_display_name) &&
      value.patient_display_name !== detail.workspace_patient_id
      ? { patient_display_name: value.patient_display_name }
      : {}),
  };
}

export type NativeAppointmentProjection = "doctor_assigned";

const RECEPTION_QUEUE = "reception_queue";
const MAX_QUEUE_APPOINTMENT_ID_LENGTH = 140;

interface NativeReceptionQueue {
  clinic_date: string;
  items: (NativeAppointmentFields | NativeLimitedAppointmentItem)[];
}

export async function fetchNativeReceptionQueue(
  signal: AbortSignal,
): Promise<NativeReceptionQueue> {
  const body = await fetchNativeAppointmentsBody(signal, RECEPTION_QUEUE);
  if (
    !isRecord(body) ||
    !hasExactKeys(body, ["projection", "clinic_date", "items"]) ||
    body.projection !== RECEPTION_QUEUE ||
    !isCalendarDate(body.clinic_date) ||
    body.clinic_date.length !== 10 ||
    !Array.isArray(body.items)
  )
    throw unavailable();

  const clinicDate = body.clinic_date;
  const seen = new Set<string>();
  let limitedCohort: boolean | undefined;
  const items = body.items.map((value: unknown) => {
    if (!isRecord(value)) throw unavailable();
    const limited = hasExactKeys(value, LIMITED_ITEM_KEYS);
    if (
      (!limited && !hasExactKeys(value, COMMON_ITEM_KEYS)) ||
      (limitedCohort !== undefined && limited !== limitedCohort)
    )
      throw unavailable();
    limitedCohort = limited;

    const row = limited
      ? readLimitedItemFields(value)
      : readCommonItemFields(value);
    if (
      row.appointment_date !== clinicDate ||
      [...row.appointment_id].length > MAX_QUEUE_APPOINTMENT_ID_LENGTH ||
      row.appointment_time !== row.appointment_time.trim() ||
      row.status.match(STATUS)?.[0] !== row.status ||
      seen.has(row.appointment_id)
    )
      throw unavailable();
    seen.add(row.appointment_id);
    return row;
  });
  return { clinic_date: clinicDate, items };
}

/**
 * Reads the native appointment list, optionally with an explicit projection.
 *
 * Only the Frappe envelope is unwrapped; the returned `message` is validated by
 * the feature's appointment parser. 401 is an expired session with
 * no retry and 404 is unsupported. A 403 is reconciled through the
 * authenticated bootstrap so a guest/expired session becomes `AUTH_EXPIRED`
 * while a genuine denial stays `FORBIDDEN`. There is no proxy or fixture
 * fallback.
 */
export async function fetchNativeAppointmentsBody(
  signal: AbortSignal,
  projection?: NativeAppointmentProjection | typeof RECEPTION_QUEUE,
): Promise<unknown> {
  const method = projection
    ? `${APPOINTMENTS_METHOD}?${new URLSearchParams({ projection })}`
    : APPOINTMENTS_METHOD;
  const response = await frappeRequest(method, {
    method: "GET",
    signal,
  });
  const body: unknown = await response.json().catch(() => null);
  if (response.status === 401)
    throw { code: "AUTH_EXPIRED", retryable: false } satisfies AppError;
  if (response.status === 403) throw await classifyNativeForbidden(signal);
  if (response.status === 404)
    throw { code: "UNSUPPORTED", retryable: false } satisfies AppError;
  if (!response.ok) throw mapHttpError(response.status, body);
  if (!isRecord(body) || !isRecord(body.message)) throw unavailable();
  return body.message;
}

/**
 * Reads one versioned native appointment detail through the native method.
 *
 * The only input is the server-owned workspace alias or native appointment
 * docname. The detail contract is native-only: without the native transport the
 * caller must show unsupported, never a proxy or fixture substitute.
 */
export async function fetchNativeAppointmentDetailBody(
  workspaceAppointmentId: string,
  signal: AbortSignal,
  includeEncounterPolicy = false,
): Promise<unknown> {
  if (
    typeof workspaceAppointmentId !== "string" ||
    workspaceAppointmentId.trim() === ""
  )
    throw { code: "VALIDATION", retryable: false } satisfies AppError;

  const query = new URLSearchParams({
    workspace_appointment_id: workspaceAppointmentId,
  });
  if (includeEncounterPolicy) query.set("include_encounter_policy", "1");
  const response = await frappeRequest(`${VIEW_METHOD}?${query.toString()}`, {
    method: "GET",
    signal,
  });
  const body: unknown = await response.json().catch(() => null);
  if (response.status === 401)
    throw { code: "AUTH_EXPIRED", retryable: false } satisfies AppError;
  if (response.status === 403) throw await classifyNativeForbidden(signal);
  if (response.status === 404)
    throw { code: "UNSUPPORTED", retryable: false } satisfies AppError;
  if (!response.ok) throw mapHttpError(response.status, body);
  if (!isRecord(body) || !isRecord(body.message)) throw unavailable();
  return body.message;
}

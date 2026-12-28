import { useQuery } from "@tanstack/react-query";
import { useSession } from "../../app/SessionProvider";
import type { AppError } from "../../domain/errors";
import { PATIENT_CONTACT_FIELDS, type PatientContactField } from "../../domain/patient";
import { isSelectedReception } from "../../domain/session";
import { nativeTransportEnabled } from "../../transport/native/flag";
import { fetchNativePatientDetailBody } from "../../transport/native/patient";
import { isEnrolledPatientReference } from "../../transport/native/patient-write";

/**
 * Native patient detail: display fields plus the optional Reception contact
 * projection. No native docname, linked Contact identifier or clinical data.
 */
export interface LivePatientDetail {
  workspace_patient_id: string;
  display_name: string;
  first_name: string | null;
  last_name: string | null;
  sex: string | null;
  dob: string | null;
  status: string | null;
  modified?: string;
  editable?: boolean;
  mobile?: string | null;
  phone?: string | null;
  email?: string | null;
  editable_contact_fields?: PatientContactField[];
}

const DETAIL_KEYS: ReadonlySet<string> = new Set([
  "workspace_patient_id",
  "display_name",
  "first_name",
  "last_name",
  "sex",
  "dob",
  "status",
  "modified",
  "editable",
]);
const CONTACT_DETAIL_KEYS: ReadonlySet<string> = new Set([
  ...PATIENT_CONTACT_FIELDS,
  "editable_contact_fields",
]);

function unavailable(): AppError {
  return { code: "UPSTREAM_UNAVAILABLE", retryable: true };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isText(value: unknown): value is string {
  return typeof value === "string" && value.trim() !== "";
}

function isOptionalText(value: unknown): value is string | null {
  return value === null || isText(value);
}

const ISO_DATE = /^(\d{4})-(\d{2})-(\d{2})$/;

/** Calendar validity, not just shape: `2023-02-29` and `1990-13-01` fail. */
function isCalendarDate(value: string): boolean {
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
  const parsed = new Date(Date.UTC(year, month - 1, day));
  return (
    parsed.getUTCFullYear() === year &&
    parsed.getUTCMonth() === month - 1 &&
    parsed.getUTCDate() === day
  );
}

/**
 * Strict wire validation, including workspace-specific contact keys.
 * Unexpected fields fail the read, and the response must echo the reference.
 */
function parseLivePatientDetail(
  body: unknown,
  workspacePatientId: string,
  allowContacts: boolean,
): LivePatientDetail {
  if (!isRecord(body)) throw unavailable();
  const keys = Object.keys(body);
  if (keys.some((key) => !DETAIL_KEYS.has(key) && !(allowContacts && CONTACT_DETAIL_KEYS.has(key))))
    throw unavailable();

  const {
    workspace_patient_id,
    display_name,
    first_name,
    last_name,
    sex,
    dob,
    status,
    modified,
    editable,
  } = body;

  if (!isText(workspace_patient_id) || !isText(display_name))
    throw unavailable();
  if (workspace_patient_id !== workspacePatientId) throw unavailable();
  if (!isOptionalText(first_name)) throw unavailable();
  if (!isOptionalText(last_name)) throw unavailable();
  if (!isOptionalText(sex)) throw unavailable();
  if (!isOptionalText(status)) throw unavailable();
  if (modified !== undefined && !isText(modified)) throw unavailable();
  if (editable !== undefined && typeof editable !== "boolean") throw unavailable();
  if (dob !== null && (!isText(dob) || !isCalendarDate(dob)))
    throw unavailable();

  const contacts: Partial<Record<PatientContactField, string | null>> = {};
  for (const field of PATIENT_CONTACT_FIELDS) {
    if (!(field in body)) continue;
    const value = body[field];
    if (value !== null && typeof value !== "string") throw unavailable();
    contacts[field] = value;
  }
  let contactFields: PatientContactField[] | undefined;
  if ("editable_contact_fields" in body) {
    const fields = body.editable_contact_fields;
    if (!Array.isArray(fields) || new Set(fields).size !== fields.length ||
        fields.some((field: unknown) => !PATIENT_CONTACT_FIELDS.some((key) => key === field)))
      throw unavailable();
    contactFields = fields;
  }

  return {
    workspace_patient_id,
    display_name,
    first_name,
    last_name,
    sex,
    dob,
    status,
    ...(modified === undefined ? {} : { modified }),
    ...(editable === undefined ? {} : { editable }),
    ...contacts,
    ...(contactFields === undefined ? {} : { editable_contact_fields: contactFields }),
  };
}

async function fetchLivePatient(workspacePatientId: string, allowContacts: boolean, signal: AbortSignal) {
  // The detail read exists only on the native transport. Without it the caller
  // must show an unavailable state: no proxy or fixture read stands in.
  if (!nativeTransportEnabled())
    throw { code: "UNSUPPORTED", retryable: false } satisfies AppError;
  const body = await fetchNativePatientDetailBody(workspacePatientId, signal);
  return parseLivePatientDetail(body, workspacePatientId, allowContacts);
}

export function useLivePatient(workspacePatientId: string | undefined) {
  const { status, session, authGeneration } = useSession();
  const allowContacts = isSelectedReception(session) && isEnrolledPatientReference(workspacePatientId);
  return useQuery<LivePatientDetail, AppError>({
    queryKey: [
      "live-patient",
      session?.mode,
      authGeneration,
      workspacePatientId,
      session?.user.roles[0],
      allowContacts,
    ],
    enabled:
      status === "authenticated" &&
      session?.mode === "live" &&
      workspacePatientId !== undefined &&
      session.user.roles.some(
        (role) => role === "DOC" || role === "REC" || role === "NUR",
      ),
    queryFn: ({ signal }) =>
      fetchLivePatient(workspacePatientId as string, allowContacts, signal),
    retry: false,
  });
}

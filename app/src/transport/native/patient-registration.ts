import type {
  LivePatientRegistrationRequest,
  LivePatientRegistrationStatusResult,
  LivePatientRegistrationSubmitResult,
} from "../../features/patients/LivePatientRegistrationFlow";
import {
  captureClinicRequestContext,
  FRAPPE_CSRF_HEADER,
  frappeRequest,
} from "./frappe";
import { nativeCsrfToken } from "./session";

const REGISTER = "clinic_ui.api.patients.register";
const STATUS = "clinic_ui.api.patients.registration_status";
const GENDERS = "clinic_ui.api.patients.registration_genders";
type Obj = Record<string, unknown>;
const record = (x: unknown): x is Obj =>
  !!x && typeof x === "object" && !Array.isArray(x);
const text = (x: unknown, max = 808): x is string =>
  typeof x === "string" &&
  x.trim().length > 0 &&
  x.length <= max &&
  ![...x].some((char) => {
    const n = char.charCodeAt(0);
    return n < 32 || n === 127;
  });
const patientRef = (x: unknown): x is string =>
  text(x) && /^cpr1_[A-Za-z0-9_-]+$/.test(x);
const statusOnly = (): LivePatientRegistrationSubmitResult => ({
  kind: "status_only",
});

function parseSubmit(body: unknown): LivePatientRegistrationSubmitResult {
  if (!record(body) || !record(body.message)) return statusOnly();
  const m = body.message;
  if (
    m.status === "committed" &&
    Object.keys(m).every((key) =>
      ["status", "workspace_patient_id", "native_patient_id"].includes(key),
    ) &&
    patientRef(m.workspace_patient_id) &&
    text(m.native_patient_id, 140)
  )
    return {
      kind: "committed",
      workspacePatientId: m.workspace_patient_id,
      nativePatientId: m.native_patient_id,
    };
  if (
    m.status === "rejected" &&
    Object.keys(m).every((key) => ["status", "code"].includes(key)) &&
    text(m.code, 80)
  )
    return { kind: "rejected" };
  if (
    m.status !== "review" ||
    Object.keys(m).some(
      (key) => !["status", "acknowledgement", "candidates"].includes(key),
    ) ||
    !text(m.acknowledgement, 2048) ||
    !Array.isArray(m.candidates) ||
    m.candidates.length < 1 ||
    m.candidates.length > 5
  )
    return statusOnly();
  const candidates = [];
  for (const item of m.candidates) {
    if (
      !record(item) ||
      !patientRef(item.workspace_patient_id) ||
      !["mobile", "email", "both"].includes(String(item.reason))
    )
      return statusOnly();
    const allowed = new Set([
      "workspace_patient_id",
      "reason",
      "masked_mobile",
      "masked_email",
    ]);
    if (Object.keys(item).some((key) => !allowed.has(key))) return statusOnly();
    if (item.masked_mobile !== undefined && !text(item.masked_mobile, 64))
      return statusOnly();
    if (item.masked_email !== undefined && !text(item.masked_email, 140))
      return statusOnly();
    candidates.push({
      workspacePatientId: item.workspace_patient_id,
      reason: item.reason as "mobile" | "email" | "both",
      ...(item.masked_mobile === undefined
        ? {}
        : { maskedMobile: item.masked_mobile as string }),
      ...(item.masked_email === undefined
        ? {}
        : { maskedEmail: item.masked_email as string }),
    });
  }
  return { kind: "review", ackToken: m.acknowledgement, candidates };
}

export async function registerNativePatient(
  request: LivePatientRegistrationRequest,
  allowTelephone = false,
): Promise<LivePatientRegistrationSubmitResult> {
  const token = nativeCsrfToken();
  if (!token || !text(request.operationKey, 200)) return { kind: "rejected" };
  const current = captureClinicRequestContext();
  const { firstName, lastName, nickname, sex, dob, mobile, phone, email } =
    request;
  const payload = {
    first_name: firstName,
    last_name: lastName,
    nickname,
    sex,
    dob,
    mobile,
    ...(allowTelephone && typeof phone === "string" && phone.trim()
      ? { phone }
      : {}),
    email,
    operation_key: request.operationKey,
    ...(request.ackToken ? { duplicate_ack: request.ackToken } : {}),
  };
  if (
    ![firstName, lastName, nickname, sex, dob, mobile, email].every(
      (v) => typeof v === "string",
    )
  )
    return { kind: "rejected" };
  try {
    const response = await frappeRequest(REGISTER, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        [FRAPPE_CSRF_HEADER]: token,
      },
      body: JSON.stringify(payload),
    });
    if (!response.ok) return statusOnly();
    const body: unknown = await response.json();
    if (!current()) return statusOnly();
    return parseSubmit(body);
  } catch {
    return statusOnly();
  }
}

export async function readNativePatientRegistrationStatus(
  operationKey: string,
): Promise<LivePatientRegistrationStatusResult> {
  const token = nativeCsrfToken();
  if (!token || !text(operationKey, 200)) return { kind: "status_only" };
  const current = captureClinicRequestContext();
  try {
    const response = await frappeRequest(STATUS, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        [FRAPPE_CSRF_HEADER]: token,
      },
      body: JSON.stringify({ operation_key: operationKey }),
    });
    if (!response.ok) return { kind: "status_only" };
    const body: unknown = await response.json();
    if (!current()) return { kind: "status_only" };
    if (!record(body) || !record(body.message)) return { kind: "status_only" };
    const m = body.message;
    if (m.status === "committed" && patientRef(m.workspace_patient_id))
      return { kind: "committed", workspacePatientId: m.workspace_patient_id };
    return { kind: "status_only" };
  } catch {
    return { kind: "status_only" };
  }
}

export async function fetchNativePatientRegistrationGenders(): Promise<
  { value: string; label: string }[]
> {
  const response = await frappeRequest(GENDERS, { method: "GET" });
  if (!response.ok) throw new Error("Patient registration genders unavailable");
  const body: unknown = await response.json();
  if (
    !record(body) ||
    !record(body.message) ||
    !Array.isArray(body.message.items) ||
    body.message.items.length > 50
  )
    throw new Error("Invalid patient registration genders");
  return body.message.items.map((item: unknown) => {
    if (
      !record(item) ||
      Object.keys(item).some((key) => key !== "value" && key !== "label") ||
      !text(item.value, 140) ||
      !text(item.label, 140)
    )
      throw new Error("Invalid patient registration gender");
    return { value: item.value, label: item.label };
  });
}

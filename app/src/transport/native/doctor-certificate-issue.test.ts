import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { CertificateConfig } from "./certificate-formats";
import { issueDoctorCertificate } from "./doctor-certificate-issue";
import { setClinicRequestContext } from "./frappe";

const session = vi.hoisted(() => ({ token: "doctor-csrf" as string | null }));
vi.mock("./session", () => ({ nativeCsrfToken: () => session.token }));

const config: CertificateConfig = {
  title: "Visit confirmation", language: "en", kind: "visit", clinicName: "Clinic",
  heading: "Medical certificate", statement: "Visit confirmed",
};
const context = { appointment: "APT-1", encounter: "ENC-1", format: "Clinic MC - Visit confirmation" };
const payload = { ...context, config, license: "12345", opinion: "Visit confirmed", leaveFrom: "", leaveTo: "" };
const message = { ...context, certificate: "0123456789abcdef0123456789abcdef", issued: true };
const issue = () => issueDoctorCertificate(payload, new AbortController().signal);

beforeEach(() => {
  session.token = "doctor-csrf";
  setClinicRequestContext({ workspace: "DOC", sessionEpoch: "doctor-epoch" });
});

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.restoreAllMocks();
});

it("posts the exact form with DOC and CSRF headers and accepts the exact receipt", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  const signal = new AbortController().signal;

  expect(await issueDoctorCertificate(payload, signal)).toEqual({ kind: "ready", value: message });
  expect(fetch).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.doctor_certificates.issue", expect.objectContaining({
    method: "POST",
    body: JSON.stringify({
      appointment: "APT-1", encounter: "ENC-1", format: "Clinic MC - Visit confirmation",
      config, license: "12345", opinion: "Visit confirmed", leaveFrom: "", leaveTo: "",
    }),
    signal,
    headers: expect.objectContaining({
      "Content-Type": "application/json",
      "X-Clinic-Workspace": "DOC",
      "X-Clinic-Session-Epoch": "doctor-epoch",
      "X-Frappe-CSRF-Token": "doctor-csrf",
    }),
  }));
});

it("does not issue without CSRF", async () => {
  session.token = null;
  const fetch = vi.spyOn(globalThis, "fetch");

  expect(await issue()).toEqual({ kind: "denied" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  [401, {}, "expired"],
  [403, {}, "forbidden"],
  [409, { code: "OPERATION_CONFLICT" }, "conflict"],
  [409, { message: { code: "OPERATION_CONFLICT" } }, "conflict"],
  [409, { code: "WRITE_UNCERTAIN" }, "uncertain"],
  [422, { code: "VALIDATION" }, "invalid"],
  [422, { message: { code: "VALIDATION" } }, "invalid"],
  [422, { code: "UNKNOWN" }, "uncertain"],
  [500, {}, "uncertain"],
] as const)("maps HTTP %i with %j to %s without retry", async (status, body, kind) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json(body, { status }));

  expect(await issue()).toEqual({ kind });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([
  { appointment: "APT-2" },
  { encounter: "ENC-2" },
  { format: "Clinic MC - Another format" },
  { certificate: message.certificate.toUpperCase() },
  { certificate: message.certificate.slice(1) },
  { certificate: `g${message.certificate.slice(1)}` },
  { issued: false },
  { extra: true },
])("does not confirm or repeat a write with non-exact receipt %j", async (overrides) => {
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValue(Response.json({ message: { ...message, ...overrides } }));

  expect(await issue()).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("returns uncertain after a network failure without retry", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Network failure"));

  expect(await issue()).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

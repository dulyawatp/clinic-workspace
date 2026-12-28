import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { CertificateConfig } from "./certificate-formats";
import { issueDoctorCertificate, previewDoctorCertificate } from "./doctor-certificate-issue";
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
const visual = {
  ...context, kind: "layout" as const, modified: "2026-12-27 08:00:00.000001",
  license: "12345", opinion: "มาตรวจ", leaveFrom: "", leaveTo: "",
};
const encounterModified = "2026-12-28 08:00:00.000002";
const reviewToken = "a1".repeat(32);
const headers = {
  "Content-Type": "application/pdf",
  "Cache-Control": "no-store, private",
  "X-Clinic-Encounter-Modified": encounterModified,
  "X-Clinic-Certificate-Review": reviewToken,
};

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

it("posts only approved preview inputs and binds the exact private response to issue", async () => {
  const bytes = "%PDF-1.7\nwatermarked preview";
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(new Response(bytes, { headers }))
    .mockResolvedValueOnce(Response.json({ message }));
  const signal = new AbortController().signal;

  const preview = await previewDoctorCertificate(visual, signal);
  expect(preview).toMatchObject({ kind: "ready", encounterModified, reviewToken });
  if (preview.kind !== "ready") throw new Error("Expected a reviewed PDF");
  expect(preview.pdf.size).toBe(bytes.length);
  expect(preview.pdf.type).toBe("application/pdf");
  expect(fetch).toHaveBeenNthCalledWith(1, "/api/method/clinic_ui.api.doctor_certificates.preview", expect.objectContaining({
    method: "POST", cache: "no-store", credentials: "same-origin", redirect: "error", signal,
    headers: expect.objectContaining({ "X-Frappe-CSRF-Token": "doctor-csrf", "X-Clinic-Workspace": "DOC" }),
  }));
  expect(JSON.parse(String(fetch.mock.calls[0]?.[1]?.body))).toEqual(visual);

  const reviewed = { ...visual, encounterModified: preview.encounterModified, reviewToken: preview.reviewToken };
  expect(await issueDoctorCertificate(reviewed, signal)).toEqual({ kind: "ready", value: message });
  expect(JSON.parse(String(fetch.mock.calls[1]?.[1]?.body))).toEqual(reviewed);
  expect(fetch).toHaveBeenCalledTimes(2);
});

it.each([
  ["X-Clinic-Certificate-Review", ""],
  ["X-Clinic-Certificate-Review", reviewToken.toUpperCase()],
  ["X-Clinic-Certificate-Review", reviewToken.slice(1)],
  ["X-Clinic-Encounter-Modified", ""],
  ["Content-Type", "text/html"],
  ["Cache-Control", "private"],
])("rejects a PDF preview with bad %s (%s)", async (key, value) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("%PDF-1.7\n", { headers: { ...headers, [key]: value } }));
  expect(await previewDoctorCertificate(visual, new AbortController().signal)).toEqual({ kind: "unavailable" });
});

it("rejects non-PDF bytes even with the approved headers", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("<html>not a PDF</html>", { headers }));
  expect(await previewDoctorCertificate(visual, new AbortController().signal)).toEqual({ kind: "unavailable" });
});

it.each([
  { code: "WRITE_UNCERTAIN", message: { code: "OPERATION_CONFLICT" } },
  { code: "OPERATION_CONFLICT", message: { code: "WRITE_UNCERTAIN" } },
  { code: "OPERATION_CONFLICT", message: { code: 409 } },
  { code: [], message: { code: "OPERATION_CONFLICT" } },
])("never allows a fresh issue on an ambiguous visual 409 (%j)", async (body) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json(body, { status: 409 }));
  expect(await issueDoctorCertificate({
    ...visual, encounterModified, reviewToken,
  }, new AbortController().signal)).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

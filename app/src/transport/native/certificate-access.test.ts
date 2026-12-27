import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { createCashierGroup, shareCertificateFormat } from "./certificate-access";
import type { CertificateFormat } from "./certificate-formats";
import { setClinicRequestContext } from "./frappe";

const session = vi.hoisted(() => ({ token: "access-csrf" as string | null }));
vi.mock("./session", () => ({ nativeCsrfToken: () => session.token }));

const rpc = "/api/method/clinic_ui.api.certificate_access.";
const doctor = "doc@example.test";
const format: CertificateFormat = {
  name: "Clinic MC - Visit",
  config: {
    title: "Visit", language: "en", kind: "visit", clinicName: "Clinic",
    heading: "Medical certificate", statement: "Seen today",
  },
};
const shareReceipt = { doctor, format: format.name, shared: true };
const members = ["z@example.test", "a@example.test"];
const groupReceipt = { group: "Clinic Cashier", members: ["a@example.test", "z@example.test"] };

beforeEach(() => {
  session.token = "access-csrf";
  setClinicRequestContext({ workspace: "ADM", sessionEpoch: "access-epoch" });
});

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.restoreAllMocks();
});

function post(body: unknown, signal: AbortSignal) {
  return expect.objectContaining({
    method: "POST", body: JSON.stringify(body), signal,
    headers: expect.objectContaining({
      "Content-Type": "application/json",
      "X-Clinic-Workspace": "ADM",
      "X-Clinic-Session-Epoch": "access-epoch",
      "X-Frappe-CSRF-Token": "access-csrf",
    }),
  });
}

it("shares the exact listed format in one scoped POST", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: shareReceipt }));
  const signal = new AbortController().signal;

  expect(await shareCertificateFormat(doctor, format, signal)).toEqual({ kind: "ready", value: shareReceipt });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}share_format`,
    post({ doctor, format: format.name, config: format.config }, signal));
});
it("shares a published layout by name and revision, without config or permission flags", async () => {
  const layout = { name: "Clinic MC Layout - Visit", kind: "layout" as const, modified: "r1", canDisable: false };
  const receipt = { ...shareReceipt, format: layout.name };
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: receipt }));
  const signal = new AbortController().signal;
  expect(await shareCertificateFormat(doctor, layout, signal)).toEqual({ kind: "ready", value: receipt });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}share_format`,
    post({ doctor, format: layout.name, kind: "layout", modified: "r1" }, signal));
});

it("creates the fixed group in one scoped POST and accepts a sorted receipt", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: groupReceipt }));
  const signal = new AbortController().signal;

  expect(await createCashierGroup(members, signal)).toEqual({ kind: "ready", value: groupReceipt });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}create_cashier_group`, post({ members }, signal));
});

it("does not dispatch either mutation without CSRF", async () => {
  session.token = null;
  const fetch = vi.spyOn(globalThis, "fetch");
  const signal = new AbortController().signal;

  expect(await shareCertificateFormat(doctor, format, signal)).toEqual({ kind: "denied" });
  expect(await createCashierGroup(members, signal)).toEqual({ kind: "denied" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  [401, {}, "expired"],
  [403, {}, "forbidden"],
  [409, { message: { code: "OPERATION_CONFLICT" } }, "conflict"],
  [422, { code: "VALIDATION" }, "invalid"],
  [409, { code: "WRITE_UNCERTAIN" }, "uncertain"],
  [422, { message: { code: "UNKNOWN" } }, "uncertain"],
  [409, { code: "VALIDATION" }, "uncertain"],
  [422, { code: "OPERATION_CONFLICT" }, "uncertain"],
  [500, {}, "uncertain"],
] as const)("classifies HTTP %i with %j as %s without retry", async (status, body, kind) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async () => Response.json(body, { status }));
  const signal = new AbortController().signal;

  expect(await shareCertificateFormat(doctor, format, signal)).toEqual({ kind });
  expect(await createCashierGroup(members, signal)).toEqual({ kind });
  expect(fetch).toHaveBeenCalledTimes(2);
});

it.each([
  { ...shareReceipt, doctor: "other@example.test" },
  { ...shareReceipt, format: "Clinic MC - Other" },
  { ...shareReceipt, shared: false },
  { ...shareReceipt, extra: true },
])("rejects a mismatched share receipt: %j", async (message) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

  expect(await shareCertificateFormat(doctor, format, new AbortController().signal)).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([
  { ...groupReceipt, group: "Other Group" },
  { ...groupReceipt, members },
  { ...groupReceipt, members: ["a@example.test"] },
  { ...groupReceipt, members: ["a@example.test", "other@example.test"] },
  { ...groupReceipt, extra: true },
])("rejects a mismatched group receipt: %j", async (message) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

  expect(await createCashierGroup(members, new AbortController().signal)).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("treats transport failure and unreadable responses as uncertain without retry", async () => {
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockRejectedValueOnce(new TypeError("Network failure"))
    .mockResolvedValueOnce(new Response("not JSON"));
  const signal = new AbortController().signal;

  expect(await shareCertificateFormat(doctor, format, signal)).toEqual({ kind: "uncertain" });
  expect(await createCashierGroup(members, signal)).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("does not accept a successful write receipt from a stale clinic context", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async () => {
    setClinicRequestContext({ workspace: "ADM", sessionEpoch: "changed" });
    return Response.json({ message: shareReceipt });
  });

  expect(await shareCertificateFormat(doctor, format, new AbortController().signal)).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

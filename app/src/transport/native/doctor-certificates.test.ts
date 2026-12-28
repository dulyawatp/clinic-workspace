import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { listDoctorCertificateOptions } from "./doctor-certificates";
import { setClinicRequestContext } from "./frappe";

const session = vi.hoisted(() => ({ token: "doctor-csrf" as string | null }));
vi.mock("./session", () => ({ nativeCsrfToken: () => session.token }));

const item = {
  name: "Clinic MC - Fit to work",
  config: {
    title: "Fit to work", language: "en", kind: "health", clinicName: "Clinic",
    heading: "Medical certificate", statement: "First line\nSecond line",
  },
};
const message = { appointment: "APT-1", encounter: "ENC-1", page: 1, items: [item], hasNext: true };
const list = (page = 1) => listDoctorCertificateOptions("APT-1", "ENC-1", page, "", new AbortController().signal);

it("accepts only name, kind and revision for visual options alongside legacy options", async () => {
  const layout = { name: `Clinic MC Layout - ${item.config.title}`, kind: "layout", modified: "2026-12-27 08:00:00.000001" };
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(Response.json({
    message: { ...message, items: [item, layout] },
  })).mockResolvedValueOnce(Response.json({
    message: { ...message, items: [{ ...layout, config: item.config }] },
  }));
  expect(await list()).toEqual({ kind: "ready", value: { ...message, items: [item, layout] } });
  expect(await list()).toEqual({ kind: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(2);
});

it.each([
  { name: "Fit to work" },
  { name: "Clinic MC Layout - " },
  { name: "Clinic MC Layout - <unsafe>" },
  { modified: " " },
  { modified: " revision" },
])("rejects a malformed published visual option (%j)", async (change) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: { ...message, items: [{ name: "Clinic MC Layout - Fit to work", kind: "layout", modified: "revision", ...change }] },
  }));
  expect(await list()).toEqual({ kind: "unavailable" });
});

beforeEach(() => {
  session.token = "doctor-csrf";
  setClinicRequestContext({ workspace: "DOC", sessionEpoch: "doctor-epoch" });
});

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.restoreAllMocks();
});

it.each([
  ["", {}],
  ["  ", {}],
  ["รับรอง %_", { query: "รับรอง %_" }],
])("posts visit context and optional query %j with DOC and CSRF headers", async (query, filter) => {
  const reply = { ...message, page: 2, items: Array.from({ length: 20 }, () => item) };
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: reply }));
  const signal = new AbortController().signal;

  expect(await listDoctorCertificateOptions("APT-1", "ENC-1", 2, query, signal))
    .toEqual({ kind: "ready", value: reply });
  expect(fetch).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.doctor_certificates.options", expect.objectContaining({
    method: "POST",
    body: JSON.stringify({ appointment: "APT-1", encounter: "ENC-1", page: 2, ...filter }),
    signal,
    headers: expect.objectContaining({
      "Content-Type": "application/json",
      "X-Clinic-Workspace": "DOC",
      "X-Clinic-Session-Epoch": "doctor-epoch",
      "X-Frappe-CSRF-Token": "doctor-csrf",
    }),
  }));
});

it.each([
  { appointment: "APT-2" },
  { encounter: "ENC-2" },
  { page: 2 },
  { page: 0 },
  { items: Array.from({ length: 21 }, () => item) },
  { items: [{ ...item, name: "Wrong format name" }] },
  { hasNext: "true" },
  { extra: true },
])("rejects a malformed or mismatched reply: %j", async (overrides) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: { ...message, ...overrides } }));

  expect(await list()).toEqual({ kind: "unavailable" });
});

it.each([0, 1.5, Number.POSITIVE_INFINITY])("rejects invalid page %s without posting", async (page) => {
  const fetch = vi.spyOn(globalThis, "fetch");

  expect(await list(page)).toEqual({ kind: "invalid" });
  expect(fetch).not.toHaveBeenCalled();
});

it("does not post without CSRF", async () => {
  session.token = null;
  const fetch = vi.spyOn(globalThis, "fetch");

  expect(await list()).toEqual({ kind: "denied" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  [401, {}, "expired"],
  [403, {}, "forbidden"],
  [422, { code: "VALIDATION" }, "invalid"],
  [422, { message: { code: "VALIDATION" } }, "invalid"],
  [422, { code: "UNKNOWN" }, "unavailable"],
  [500, {}, "unavailable"],
])("maps HTTP %i with %j to %s without retry", async (status, body, kind) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json(body, { status }));

  expect(await list()).toEqual({ kind });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("returns unavailable after a network failure without retry", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Network failure"));

  expect(await list()).toEqual({ kind: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

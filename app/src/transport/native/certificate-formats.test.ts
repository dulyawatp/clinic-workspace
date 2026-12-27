import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { type CertificateConfig, createCertificateFormat, listCertificateFormats } from "./certificate-formats";
import { setClinicRequestContext } from "./frappe";

const session = vi.hoisted(() => ({ token: "cert-csrf" as string | null }));
vi.mock("./session", () => ({ nativeCsrfToken: () => session.token }));

const rpc = "/api/method/clinic_ui.api.certificate_formats.";
const config: CertificateConfig = {
  title: "Fit to work",
  language: "en",
  kind: "health",
  clinicName: "Clinic",
  heading: "Medical certificate",
  statement: "First line\nSecond line",
};
const item = { name: "Clinic MC - Fit to work", config };

beforeEach(() => {
  session.token = "cert-csrf";
  setClinicRequestContext({ workspace: "ADM", sessionEpoch: "cert-epoch" });
});

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.restoreAllMocks();
});

it.each([
  [undefined, { page: 2 }],
  ["  ", { page: 2 }],
  ["รับรอง %_\\", { page: 2, query: "รับรอง %_\\" }],
])("lists a scoped, CSRF-protected page for query %j", async (query, body) => {
  const message = { items: [item], canCreate: false, hasNext: true };
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  const signal = new AbortController().signal;

  expect(await listCertificateFormats(2, signal, query)).toEqual({ kind: "ready", value: message });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}list_formats`, expect.objectContaining({
    method: "POST", body: JSON.stringify(body), signal,
    headers: expect.objectContaining({
      "Content-Type": "application/json",
      "X-Clinic-Workspace": "ADM",
      "X-Clinic-Session-Epoch": "cert-epoch",
      "X-Frappe-CSRF-Token": "cert-csrf",
    }),
  }));
});

it.each([
  { reason: "21 rows", items: Array.from({ length: 21 }, () => item) },
  { reason: "incorrect native name", items: [{ ...item, name: "Other format" }] },
  { reason: "oversized statement", items: [{ ...item, config: { ...config, statement: "x".repeat(1001) } }] },
  { reason: "unknown kind", items: [{ ...item, config: { ...config, kind: "unknown" } }] },
  { reason: "extra config field", items: [{ ...item, config: { ...config, raw_html: "" } }] },
])("rejects a list with $reason", async ({ items }) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: { items, canCreate: true, hasNext: false },
  }));

  expect(await listCertificateFormats(1, new AbortController().signal)).toEqual({ kind: "unavailable" });
});

it("sends only config and confirms an exact native receipt", async () => {
  const { statement, ...fields } = config;
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({
    message: { name: item.name, config: { statement, ...fields } },
  }));
  const signal = new AbortController().signal;

  expect(await createCertificateFormat(config, signal)).toEqual({ kind: "ready", value: item });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}create_format`, expect.objectContaining({
    method: "POST", body: JSON.stringify({ config }), signal,
    headers: expect.objectContaining({
      "X-Clinic-Workspace": "ADM",
      "X-Clinic-Session-Epoch": "cert-epoch",
      "X-Frappe-CSRF-Token": "cert-csrf",
    }),
  }));
});

it.each([
  { title: "" },
  { title: "x".repeat(91) },
  { clinicName: "x".repeat(141) },
  { heading: "x".repeat(141) },
  { statement: "x".repeat(1001) },
  { extra: true },
])("does not post invalid create config: %j", async (overrides) => {
  const fetch = vi.spyOn(globalThis, "fetch");
  expect(await createCertificateFormat({ ...config, ...overrides }, new AbortController().signal))
    .toEqual({ kind: "invalid" });
  expect(fetch).not.toHaveBeenCalled();
});

it("does not send either POST without CSRF", async () => {
  session.token = null;
  const fetch = vi.spyOn(globalThis, "fetch");
  const signal = new AbortController().signal;

  expect(await listCertificateFormats(1, signal)).toEqual({ kind: "denied" });
  expect(await createCertificateFormat(config, signal)).toEqual({ kind: "denied" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  [401, "expired"],
  [403, "forbidden"],
] as const)("maps HTTP %i for both requests to %s", async (status, kind) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(null, { status }));
  const signal = new AbortController().signal;

  expect(await listCertificateFormats(1, signal)).toEqual({ kind });
  expect(await createCertificateFormat(config, signal)).toEqual({ kind });
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("recognizes validation errors for both list and create", async () => {
  vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ code: "VALIDATION" }, { status: 422 }))
    .mockResolvedValueOnce(Response.json({ message: { code: "VALIDATION" } }, { status: 422 }))
    .mockResolvedValueOnce(Response.json({ code: "UNKNOWN" }, { status: 422 }));
  const signal = new AbortController().signal;

  expect(await listCertificateFormats(1, signal)).toEqual({ kind: "invalid" });
  expect(await createCertificateFormat(config, signal)).toEqual({ kind: "invalid" });
  expect(await listCertificateFormats(1, signal)).toEqual({ kind: "unavailable" });
});

it.each([
  [409, { message: { code: "OPERATION_CONFLICT" } }, "conflict"],
  [409, { code: "WRITE_UNCERTAIN" }, "uncertain"],
  [422, { code: "UNKNOWN" }, "uncertain"],
  [422, {}, "uncertain"],
  [500, {}, "uncertain"],
] as const)("classifies create HTTP %i with %j as %s without retry", async (status, body, kind) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json(body, { status }));

  expect(await createCertificateFormat(config, new AbortController().signal)).toEqual({ kind });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([
  { ...item, name: "Clinic MC - Wrong" },
  { ...item, config: { ...config, statement: "Changed" } },
  { ...item, config: { ...config, extra: true } },
  { name: item.name },
])("treats a non-exact create receipt as uncertain without retry", async (message) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

  expect(await createCertificateFormat(config, new AbortController().signal)).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("returns uncertain and does not retry after a network failure", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Network failure"));

  expect(await createCertificateFormat(config, new AbortController().signal)).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});
it("lists strict published layouts alongside unchanged certificate configs", async () => {
  const layout = { name: "Clinic MC Layout - ใบรับรอง", kind: "layout", modified: "r1", canDisable: true };
  const message = { items: [item, layout], hasNext: false, canCreate: false };
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(Response.json({ message }));
  expect(await listCertificateFormats(1, new AbortController().signal)).toEqual({ kind: "ready", value: message });
  for (const row of [{ ...layout, config }, { ...layout, name: "Clinic Layout - Draft" }, { ...layout, modified: "" }]) {
    fetch.mockResolvedValueOnce(Response.json({ message: { ...message, items: [item, row] } }));
    expect(await listCertificateFormats(1, new AbortController().signal)).toEqual({ kind: "unavailable" });
  }
});

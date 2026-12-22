import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { listCertificateQueue, openCertificatePdf } from "./certificate-queue";
import { setClinicRequestContext } from "./frappe";

const session = vi.hoisted(() => ({ token: "cashier-csrf" as string | null }));
vi.mock("./session", () => ({ nativeCsrfToken: () => session.token }));

const rpc = "/api/method/clinic_ui.api.certificate_queue.";
const certificate = "0123456789abcdef0123456789abcdef";
const item = { certificate, releasedAt: "2026-12-23 09:05:01" };
const message = { page: 2, items: [item], hasNext: false };
const signal = () => new AbortController().signal;
const list = () => listCertificateQueue(2, "", "", signal());
const open = () => openCertificatePdf(certificate, signal());
const headers = expect.objectContaining({
  "Content-Type": "application/json",
  "X-Frappe-CSRF-Token": "cashier-csrf",
  "X-Clinic-Workspace": "CAS",
  "X-Clinic-Session-Epoch": "cashier-epoch",
});

beforeEach(() => {
  session.token = "cashier-csrf";
  setClinicRequestContext({ workspace: "CAS", sessionEpoch: "cashier-epoch" });
});

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.restoreAllMocks();
});

it.each([
  ["", "", { page: 2 }],
  ["  ", "  ", { page: 2 }],
  [" AB09 ", "", { page: 2, query: "ab09" }],
  ["", "2026-12-23", { page: 2, date: "2026-12-23" }],
  ["abc", "2026-12-23", { page: 2, query: "abc", date: "2026-12-23" }],
] as const)("posts a scoped page for query %j and date %j", async (query, date, body) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  const active = signal();

  expect(await listCertificateQueue(2, query, date, active)).toEqual({ kind: "ready", value: message });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}list_queue`, expect.objectContaining({
    method: "POST", headers, body: JSON.stringify(body), signal: active,
  }));
});

it.each([
  [0, "", ""],
  [1.5, "", ""],
  [1, "abc%", ""],
  [1, "a".repeat(33), ""],
  [1, "", "2026-2-03"],
  [1, "", "2026-02-30"],
] as const)("does not post invalid page %j, query %j or date %j", async (page, query, date) => {
  const fetch = vi.spyOn(globalThis, "fetch");

  expect(await listCertificateQueue(page, query, date, signal())).toEqual({ kind: "invalid" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  { page: 1 },
  { items: Array.from({ length: 21 }, () => item) },
  { items: [{ ...item, certificate: certificate.toUpperCase() }] },
  { items: [{ ...item, certificate: certificate.slice(1) }] },
  { items: [{ ...item, releasedAt: "2026-12-23T09:05:01Z" }] },
  { items: [{ ...item, releasedAt: "2026-02-30 09:05:01" }] },
  { items: [{ ...item, releasedAt: "2026-12-23 24:05:01" }] },
  { items: [{ ...item, patient: "Not part of the queue" }] },
  { hasNext: "false" },
  { extra: true },
])("rejects malformed queue receipt %j", async (overrides) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: { ...message, ...overrides } }));

  expect(await list()).toEqual({ kind: "unavailable" });
});

it("returns a PDF Blob after a scoped request with matching MIME and magic bytes", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("%PDF-1.7\n", {
    headers: { "Content-Type": "application/pdf" },
  }));
  const active = signal();

  const result = await openCertificatePdf(certificate, active);
  expect(result).toEqual({ kind: "ready", value: expect.any(Blob) });
  if (result.kind === "ready") {
    expect(result.value.type).toBe("application/pdf");
    expect(result.value.size).toBe(9);
  }
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}open_pdf`, expect.objectContaining({
    method: "POST", headers, body: JSON.stringify({ certificate }), signal: active,
  }));
});

it.each([
  ["text/html", "%PDF-1.7", 200],
  ["application/pdf", "<html>", 200],
  ["application/pdf", "x%PDF-1.7", 200],
  ["application/pdf", "%PDF", 200],
  ["application/pdf", "%PDF-1.7", 206],
] as const)("rejects PDF response type %j, bytes %j, status %i", async (type, content, status) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(content, {
    headers: { "Content-Type": type }, status,
  }));

  expect(await open()).toEqual({ kind: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("rejects a noncanonical certificate ID without posting", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");

  expect(await openCertificatePdf(certificate.toUpperCase(), signal())).toEqual({ kind: "invalid" });
  expect(fetch).not.toHaveBeenCalled();
});

it("does not post either request without CSRF", async () => {
  session.token = null;
  const fetch = vi.spyOn(globalThis, "fetch");

  expect(await list()).toEqual({ kind: "denied" });
  expect(await open()).toEqual({ kind: "denied" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  [401, {}, "expired"],
  [403, {}, "forbidden"],
  [422, { code: "VALIDATION" }, "invalid"],
  [422, { message: { code: "VALIDATION" } }, "invalid"],
  [422, { code: "UNKNOWN" }, "unavailable"],
  [500, {}, "unavailable"],
] as const)("maps HTTP %i with %j to %s without retry", async (status, body, kind) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async () => Response.json(body, { status }));

  expect(await list()).toEqual({ kind });
  expect(await open()).toEqual({ kind });
  expect(fetch).toHaveBeenCalledTimes(2);
});

it.each([
  { code: "NARROW_SEARCH" },
  { message: { code: "NARROW_SEARCH" } },
])("does not map 422 with %j to narrow", async (body) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async () => Response.json(body, { status: 422 }));

  expect(await list()).toEqual({ kind: "unavailable" });
  expect(await open()).toEqual({ kind: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("only maps the exact HTTP 200 narrow-search list receipt to narrow", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
    Response.json({ message: { page: 2, narrowSearch: true } }));

  expect(await list()).toEqual({ kind: "narrow" });
  expect(await open()).toEqual({ kind: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(2);
});

it.each([
  [200, { page: 1, narrowSearch: true }],
  [200, { page: 2, narrowSearch: false }],
  [200, { page: 2, narrowSearch: true, items: [item] }],
  [200, { page: 2, narrowSearch: true, hasNext: false }],
  [201, { page: 2, narrowSearch: true }],
] as const)("rejects a non-exact HTTP %i narrow-search receipt %j", async (status, message) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }, { status }));

  expect(await list()).toEqual({ kind: "unavailable" });
});

it("returns unavailable after network failure without retrying either request", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Network failure"));

  expect(await list()).toEqual({ kind: "unavailable" });
  expect(await open()).toEqual({ kind: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(2);
});

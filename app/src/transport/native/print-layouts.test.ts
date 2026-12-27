import fixture from "@clinic/contracts/fixtures/clinical-note-layout.json";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { setClinicRequestContext } from "./frappe";
import {
  applyPrintLayoutDraft, createPrintLayout, disablePrintLayout, listPrintLayouts, loadAppliedPrintLayout, loadPrintLayout, previewPrintLayout, publishPrintLayout, savePrintLayoutDraft,
} from "./print-layouts";

const session = vi.hoisted(() => ({ token: "print-csrf" as string | null }));
vi.mock("./session", () => ({ nativeCsrfToken: () => session.token }));

const rpc = "/api/method/clinic_ui.api.print_layouts.";
const title = "Clinical Note ไทย";
const name = `Clinic Layout - ${title}`;
const modified = "2026-12-23 10:00:00.000001";
const format_data = JSON.stringify(fixture);
const record = { name, modified, format_data, hasDraft: false, canWrite: true, canApply: false };
const draft = { ...record, modified: "2026-12-23 10:00:00.000002", hasDraft: true, canApply: true };
const published = { ...record, modified: "2026-12-23 10:00:00.000003" };
const page = { items: [{ name, hasDraft: true }], hasNext: true, canCreate: false };
const signal = () => new AbortController().signal;
const certificateName = `Clinic MC Layout - ${title}`;

const operations = [
  { endpoint: "list_layouts", call: (s: AbortSignal) => listPrintLayouts(2, s, "ไทย %_"), body: { page: 2, query: "ไทย %_" }, message: page, fallback: "unavailable" },
  { endpoint: "load_layout", call: (s: AbortSignal) => loadPrintLayout(name, s), body: { name }, message: draft, fallback: "unavailable" },
  { endpoint: "load_applied_layout", call: (s: AbortSignal) => loadAppliedPrintLayout(name, s), body: { name }, message: { name, format_data }, fallback: "unavailable" },
  { endpoint: "create_layout", call: (s: AbortSignal) => createPrintLayout(` ${title} `, format_data, s), body: { title, format_data }, message: record, fallback: "uncertain" },
  { endpoint: "save_draft", call: (s: AbortSignal) => savePrintLayoutDraft(name, modified, format_data, s), body: { name, modified, format_data }, message: draft, fallback: "uncertain" },
  { endpoint: "apply_draft", call: (s: AbortSignal) => applyPrintLayoutDraft(name, draft.modified, format_data, s), body: { name, modified: draft.modified }, message: published, fallback: "uncertain" },
  { endpoint: "publish_layout", call: (s: AbortSignal) => publishPrintLayout(name, modified, ` ${title} `, s), body: { name, modified, title }, message: { name: certificateName, modified, disabled: false }, fallback: "uncertain" },
  { endpoint: "disable_layout", call: (s: AbortSignal) => disablePrintLayout(certificateName, modified, s), body: { name: certificateName, modified }, message: { name: certificateName, modified: draft.modified, disabled: true }, fallback: "uncertain" },
] as const;

beforeEach(() => {
  session.token = "print-csrf";
  setClinicRequestContext({ workspace: "ADM", sessionEpoch: "print-epoch" });
});

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.restoreAllMocks();
});

it.each(operations)("posts only $endpoint inputs with scope, CSRF and caller signal", async ({ endpoint, call, body, message }) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  const s = signal();

  expect(await call(s)).toEqual({ kind: "ready", value: message });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}${endpoint}`, expect.objectContaining({
    method: "POST", body: JSON.stringify(body), signal: s,
    headers: expect.objectContaining({
      "Content-Type": "application/json",
      "X-Clinic-Workspace": "ADM",
      "X-Clinic-Session-Epoch": "print-epoch",
      "X-Frappe-CSRF-Token": "print-csrf",
    }),
  }));
});

it("omits a blank search query", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: page }));

  expect(await listPrintLayouts(1, signal(), "  ")).toEqual({ kind: "ready", value: page });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}list_layouts`, expect.objectContaining({ body: '{"page":1}' }));
});
it.each([true, false, "true"])("accepts only boolean certificate field availability: %s", async (certificateFields) => {
  const message = { ...page, certificateFields };
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  expect(await listPrintLayouts(1, signal())).toEqual(typeof certificateFields === "boolean"
    ? { kind: "ready", value: message } : { kind: "unavailable" });
});

it.each(operations)("$endpoint never dispatches without CSRF", async ({ call }) => {
  session.token = null;
  const fetch = vi.spyOn(globalThis, "fetch");

  expect(await call(signal())).toEqual({ kind: "denied" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  [401, {}, "expired"],
  [403, {}, "forbidden"],
  [409, { message: { code: "OPERATION_CONFLICT" } }, "conflict"],
  [422, { code: "VALIDATION" }, "invalid"],
  [503, { code: "UNAVAILABLE" }, "unavailable"],
  [503, { message: { code: "UNAVAILABLE" } }, "unavailable"],
] as const)("maps HTTP %i with %j to %s without retry", async (status, body, kind) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async () => Response.json(body, { status }));

  for (const { call } of operations) expect(await call(signal())).toEqual({ kind });
  expect(fetch).toHaveBeenCalledTimes(operations.length);
});

it.each([
  [409, { code: "UNKNOWN" }],
  [422, { message: { code: "UNKNOWN" } }],
  [500, {}],
  [500, { code: "UNAVAILABLE" }],
  [503, { code: "UNKNOWN" }],
  [503, {}],
] as const)("does not replay writes after inconclusive HTTP %i", async (status, body) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async () => Response.json(body, { status }));
  const writes = operations.filter(({ fallback }) => fallback === "uncertain");

  for (const { call } of writes) expect(await call(signal())).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(writes.length);
});

it.each(operations)("$endpoint does not retry a network failure", async ({ call, fallback }) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Network failure"));

  expect(await call(signal())).toEqual({ kind: fallback });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("does not confirm publication or disable from mismatched receipts", async () => {
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ message: { name, modified, disabled: false } }))
    .mockResolvedValueOnce(Response.json({ message: { name: certificateName, modified, disabled: false } }))
    .mockResolvedValueOnce(Response.json({ message: { name: certificateName, modified, disabled: true } }));
  expect(await publishPrintLayout(name, modified, title, signal())).toEqual({ kind: "uncertain" });
  expect(await disablePrintLayout(certificateName, modified, signal())).toEqual({ kind: "uncertain" });
  expect(await disablePrintLayout(certificateName, modified, signal())).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(3);
});

it("rejects source-only names, missing revisions, and titles longer than 90 before writing", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  expect(await disablePrintLayout(name, modified, signal())).toEqual({ kind: "invalid" });
  expect(await publishPrintLayout(name, "", title, signal())).toEqual({ kind: "invalid" });
  expect(await publishPrintLayout(name, modified, "ใ".repeat(91), signal())).toEqual({ kind: "invalid" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  { name },
  { name, format_data: fixture },
  { name, format_data: "" },
  { name, format_data: "{}" },
  { name, format_data, draft_data: format_data },
  draft,
  { name: "Clinic Layout - Different", format_data },
])("rejects unusable or mismatched applied-layout receipts without loading a draft: %j", async (message) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  expect(await loadAppliedPrintLayout(name, signal())).toEqual({ kind: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("rejects an invalid source name before dispatching the applied-layout read", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  expect(await loadAppliedPrintLayout("Outside the Clinic Layout namespace", signal())).toEqual({ kind: "invalid" });
  expect(fetch).not.toHaveBeenCalled();
});

const pdf = "%PDF-1.7\nSynthetic preview";
const pdfResponse = () => new Response(pdf, { headers: { "Content-Type": "application/pdf" } });

it.each([undefined, { name, modified }])("posts the current preview with an optional paired revision: %j", async (source) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(pdfResponse());
  const s = signal();
  const result = await previewPrintLayout(format_data, source, s);

  expect(result.kind).toBe("ready");
  if (result.kind !== "ready") throw new Error("Expected PDF");
  expect(result.value.type).toBe("application/pdf");
  expect(await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reject;
    reader.readAsText(result.value);
  })).toBe(pdf);
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}preview_pdf`, expect.objectContaining({
    method: "POST", signal: s, body: JSON.stringify({ format_data, ...source }),
    headers: expect.objectContaining({
      "Content-Type": "application/json",
      "X-Clinic-Workspace": "ADM",
      "X-Clinic-Session-Epoch": "print-epoch",
      "X-Frappe-CSRF-Token": "print-csrf",
    }),
  }));
});

it.each([
  [200, "text/html", "<html>Sign in</html>"],
  [200, "application/pdf", '{"message":{"code":"UNAVAILABLE"}}'],
  [200, "application/pdf", "%PDF"],
  [206, "application/pdf", pdf],
  [503, "application/pdf", pdf],
] as const)("rejects non-PDF success or error bytes: %i %s %s", async (status, mime, body) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(body, { status, headers: { "Content-Type": mime } }));

  expect(await previewPrintLayout(format_data, undefined, signal())).toEqual({ kind: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("rejects redirected PDF bytes", async () => {
  const response = pdfResponse();
  vi.spyOn(response, "redirected", "get").mockReturnValue(true);
  vi.spyOn(globalThis, "fetch").mockResolvedValue(response);

  expect(await previewPrintLayout(format_data, undefined, signal())).toEqual({ kind: "unavailable" });
});

it.each([
  [401, {}, "expired"],
  [403, {}, "forbidden"],
  [409, { message: { code: "OPERATION_CONFLICT" } }, "conflict"],
  [422, { code: "VALIDATION" }, "invalid"],
  [503, { code: "UNAVAILABLE" }, "unavailable"],
] as const)("reports preview HTTP %i with %j as %s without retry", async (status, body, kind) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json(body, { status }));

  expect(await previewPrintLayout(format_data, { name, modified }, signal())).toEqual({ kind });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("does not dispatch a preview with malformed layout, incomplete revision or missing CSRF", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const s = signal();

  expect(await previewPrintLayout("{}", undefined, s)).toEqual({ kind: "invalid" });
  expect(await previewPrintLayout(format_data, { name, modified: "" }, s)).toEqual({ kind: "invalid" });
  session.token = null;
  expect(await previewPrintLayout(format_data, undefined, s)).toEqual({ kind: "denied" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each(["abort", "context"] as const)("ignores a PDF after %s during binary body read", async (cause) => {
  const controller = new AbortController();
  const response = pdfResponse();
  const read = response.arrayBuffer.bind(response);
  vi.spyOn(response, "arrayBuffer").mockImplementation(async () => {
    if (cause === "abort") controller.abort();
    else setClinicRequestContext({ workspace: "ADM", sessionEpoch: "new-epoch" });
    return read();
  });
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(response);

  expect(await previewPrintLayout(format_data, undefined, controller.signal)).toEqual({ kind: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("rejects invalid payloads locally", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const s = signal();

  expect(await listPrintLayouts(0, s)).toEqual({ kind: "invalid" });
  expect(await createPrintLayout("<unsafe>", format_data, s)).toEqual({ kind: "invalid" });
  expect(await createPrintLayout("x".repeat(91), format_data, s)).toEqual({ kind: "invalid" });
  expect(await createPrintLayout(title, "{}", s)).toEqual({ kind: "invalid" });
  expect(await savePrintLayoutDraft(name, modified, "{}", s)).toEqual({ kind: "invalid" });
  expect(await applyPrintLayoutDraft(name, "", format_data, s)).toEqual({ kind: "invalid" });
  expect(await applyPrintLayoutDraft(name, modified, "{}", s)).toEqual({ kind: "invalid" });
  expect(await loadPrintLayout("Legacy format", s)).toEqual({ kind: "invalid" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  { ...page, items: Array.from({ length: 21 }, () => page.items[0]) },
  { ...page, items: [{ name: "Clinic MC - Visit", hasDraft: false }] },
  { ...page, items: [{ ...page.items[0], html: "<p>not native layout data</p>" }] },
])("rejects a malformed or overbroad list", async (message) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

  expect(await listPrintLayouts(1, signal())).toEqual({ kind: "unavailable" });
});

it.each([
  { ...draft, name: "Clinic Layout - Other" },
  { ...draft, format_data: "{}" },
  { ...draft, format_data: "{not-json" },
  { ...draft, html: "<p>not native layout data</p>" },
  { ...draft, canWrite: 1 },
  { ...draft, canApply: 1 },
  { ...draft, canApply: undefined },
])("rejects wrong identity, unsupported effective layout or extra fields on load", async (message) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

  expect(await loadPrintLayout(name, signal())).toEqual({ kind: "unavailable" });
});

it("allows equivalent JSON despite object order and whitespace differences", async () => {
  const message = {
    ...record, format_data: JSON.stringify({ sections: fixture.sections, footer: fixture.footer, header: fixture.header }, null, 2),
  };
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

  expect(await createPrintLayout(title, format_data, signal())).toEqual({ kind: "ready", value: message });
});

it("applies the expected saved draft even when object keys or whitespace differ", async () => {
  const message = {
    ...published, format_data: JSON.stringify({ sections: fixture.sections, footer: fixture.footer, header: fixture.header }, null, 2),
  };
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

  expect(await applyPrintLayoutDraft(name, draft.modified, format_data, signal())).toEqual({ kind: "ready", value: message });
});

it.each([
  ["create_layout", { ...record, name: "Clinic Layout - Other" }],
  ["create_layout", { ...record, hasDraft: true }],
  ["save_draft", { ...draft, format_data: JSON.stringify({ ...fixture, sections: [...fixture.sections].reverse() }) }],
  ["save_draft", { ...draft, modified }],
  ["save_draft", { ...draft, hasDraft: false }],
  ["apply_draft", { ...published, hasDraft: true }],
  ["apply_draft", { ...published, format_data: "{}" }],
  ["apply_draft", { ...published, format_data: JSON.stringify({ ...fixture, sections: [...fixture.sections].reverse() }) }],
] as const)("%s treats a mismatched receipt as uncertain without retry", async (endpoint, message) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  const operation = operations.find((operation) => operation.endpoint === endpoint)!;

  expect(await operation.call(signal())).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("does not dispatch a pre-aborted write", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const controller = new AbortController();
  controller.abort();

  expect(await applyPrintLayoutDraft(name, modified, format_data, controller.signal)).toEqual({ kind: "unavailable" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each(["abort", "context"] as const)("ignores a write receipt after %s during body read", async (cause) => {
  const controller = new AbortController();
  const response = Response.json({ message: draft });
  const json = response.json.bind(response);
  vi.spyOn(response, "json").mockImplementation(async () => {
    if (cause === "abort") controller.abort();
    else setClinicRequestContext({ workspace: "ADM", sessionEpoch: "new-epoch" });
    return json();
  });
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(response);

  expect(await savePrintLayoutDraft(name, modified, format_data, controller.signal)).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

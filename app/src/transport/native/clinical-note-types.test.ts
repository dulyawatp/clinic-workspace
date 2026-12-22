import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { createNoteType, listNoteTypes } from "./clinical-note-types";
import { setClinicRequestContext } from "./frappe";

const session = vi.hoisted(() => ({ token: "note-csrf" as string | null }));
vi.mock("./session", () => ({ nativeCsrfToken: () => session.token }));

const rpc = "/api/method/clinic_ui.api.clinical_master_forms.";

beforeEach(() => {
  session.token = "note-csrf";
  setClinicRequestContext({ workspace: "ADM", sessionEpoch: "note-epoch" });
});

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.restoreAllMocks();
});

it("returns the requested page through the scoped, CSRF-protected native POST", async () => {
  const message = { items: ["Progress Note", "บันทึก"], hasNext: true, canCreate: false };
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  const signal = new AbortController().signal;

  expect(await listNoteTypes(2, signal)).toEqual({ kind: "ready", value: message });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}list_note_types`, expect.objectContaining({
    method: "POST",
    body: '{"page":2}',
    signal,
    headers: expect.objectContaining({
      "Content-Type": "application/json",
      "X-Clinic-Workspace": "ADM",
      "X-Clinic-Session-Epoch": "note-epoch",
      "X-Frappe-CSRF-Token": "note-csrf",
    }),
  }));
});

it.each([
  ["บันทึก %_\\", '{"page":2,"query":"บันทึก %_\\\\"}'],
  ["", '{"page":2}'],
  ["  ", '{"page":2}'],
])("serializes optional list query %j in the native POST", async (query, body) => {
  const message = { items: [], hasNext: false, canCreate: false };
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  const signal = new AbortController().signal;
  expect(await listNoteTypes(2, signal, query)).toEqual({ kind: "ready", value: message });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}list_note_types`, expect.objectContaining({
    method: "POST", body, signal,
  }));
});

it("rejects an oversized or unwrapped list response", async () => {
  const message = {
    items: Array.from({ length: 21 }, (_, i) => `Type ${i}`),
    hasNext: true,
    canCreate: true,
  };
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ message }))
    .mockResolvedValueOnce(Response.json({ ...message, items: [] }));
  const signal = new AbortController().signal;

  expect(await listNoteTypes(1, signal)).toEqual({ kind: "unavailable" });
  expect(await listNoteTypes(1, signal)).toEqual({ kind: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("confirms the exact name sent in one native create POST", async () => {
  const message = { name: "Follow-up บันทึก" };
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));
  const signal = new AbortController().signal;

  expect(await createNoteType(message.name, signal)).toEqual({ kind: "ready", value: message });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}create_note_type`, expect.objectContaining({
    method: "POST",
    body: '{"name":"Follow-up บันทึก"}',
    signal,
    headers: expect.objectContaining({ "X-Frappe-CSRF-Token": "note-csrf" }),
  }));
});

it("does not send either POST without CSRF", async () => {
  session.token = null;
  const fetch = vi.spyOn(globalThis, "fetch");
  const signal = new AbortController().signal;

  expect(await listNoteTypes(1, signal)).toEqual({ kind: "denied" });
  expect(await createNoteType("Progress Note", signal)).toEqual({ kind: "denied" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  [401, "expired"],
  [403, "forbidden"],
  [409, "uncertain"],
  [500, "uncertain"],
] as const)("maps create HTTP %i to %s without retrying", async (status, kind) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(null, { status }));

  expect(await createNoteType("Progress Note", new AbortController().signal)).toEqual({ kind });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([
  [409, { code: "OPERATION_CONFLICT" }, "conflict"],
  [409, { message: { code: "OPERATION_CONFLICT" } }, "conflict"],
  [409, { code: "WRITE_UNCERTAIN" }, "uncertain"],
  [409, { code: "UNRECOGNIZED" }, "uncertain"],
  [422, { code: "VALIDATION" }, "invalid"],
] as const)("classifies create HTTP %i with %j as %s", async (status, body, kind) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json(body, { status }));

  expect(await createNoteType("Progress Note", new AbortController().signal)).toEqual({ kind });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([
  { name: "Different name" },
  { name: "Progress Note", extra: true },
])("treats a non-exact create receipt as uncertain without retrying: %j", async (message) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

  expect(await createNoteType("Progress Note", new AbortController().signal)).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("does not retry create when the network fails", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Network failure"));

  expect(await createNoteType("Progress Note", new AbortController().signal)).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

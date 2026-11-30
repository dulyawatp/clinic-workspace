import { afterEach, expect, it, vi } from "vitest";
import { readVisitPhotoAppointment, readVisitPhotoPair } from "./visit-photos";
import { listHistoryNotes } from "./history-notes";

vi.mock("./session", () => ({
  nativeCsrfToken: () => "csrf",
  classifyNativeForbidden: async () => ({ code: "FORBIDDEN", retryable: false }),
}));
afterEach(() => vi.restoreAllMocks());

it.each([[undefined, false], [true, true]] as const)("decodes capability %s", async (flag, expected) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ message: {
    appointment: "APT", before: null, after: null, ...(flag && { drawings_enabled: flag }),
  } }), { status: 200 }));
  expect(await readVisitPhotoPair("APT", new AbortController().signal)).toMatchObject({ drawingsEnabled: expected });
});

it("rejects non-true capability", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ message: {
    appointment: "APT", before: null, after: null, drawings_enabled: false,
  } }), { status: 200 }));
  expect(await readVisitPhotoPair("APT", new AbortController().signal)).toBeNull();
});

it("binds opaque history photos on the server without raw resource fallback", async () => {
  const ref = `cpr1_${"a".repeat(803)}`;
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(
    JSON.stringify({ message: { appointment: "APT-1" } }), { status: 200 },
  ));
  expect(await readVisitPhotoAppointment("ENC-1", ref, new AbortController().signal)).toBe("APT-1");
  expect(fetcher).toHaveBeenCalledTimes(1);
  expect(String(fetcher.mock.calls[0]?.[0])).toContain("clinic_ui.api.encounters.history_photo_appointment");
  expect(String(fetcher.mock.calls[0]?.[1]?.body)).toContain(ref);
});

it("reads opaque history notes via a single body-bound request", async () => {
  const ref = `cpr1_${"a".repeat(803)}`;
  const page = { items: [{ id: "note-1", text: "<p><strong>Follow-up</strong></p>" }], nextOffset: null };
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(
    JSON.stringify({ message: page }), { status: 200 },
  ));
  const signal = new AbortController().signal;
  await expect(listHistoryNotes("ENC-1", ref, 10, signal)).resolves.toEqual(page);
  expect(fetcher).toHaveBeenCalledTimes(1);
  const [url, init] = fetcher.mock.calls[0]!;
  expect(String(url)).toBe("/api/method/clinic_ui.api.encounters.history_notes");
  expect(init).toMatchObject({
    method: "POST", redirect: "error", signal,
    headers: { "Content-Type": "application/json", "X-Frappe-CSRF-Token": "csrf" },
    body: JSON.stringify({ encounter_id: "ENC-1", patient_ref: ref, offset: 10 }),
  });
});

it("distinguishes denied opaque notes from an authorized empty page without falling back", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(new Response(null, { status: 403 }))
    .mockResolvedValueOnce(new Response(JSON.stringify({ message: { items: [], nextOffset: null } })));
  const signal = new AbortController().signal;
  await expect(listHistoryNotes("ENC-1", "cpr1_valid", 0, signal)).rejects.toEqual({
    code: "FORBIDDEN", retryable: false,
  });
  await expect(listHistoryNotes("ENC-1", "cpr1_valid", 0, signal)).resolves.toEqual({ items: [], nextOffset: null });
  expect(fetcher.mock.calls.map(([url]) => String(url))).toEqual(
    Array<string>(2).fill("/api/method/clinic_ui.api.encounters.history_notes"),
  );
});

it.each([
  { items: [{ id: "note-1", text: "XXXXXXXX" }], nextOffset: null },
  { items: [{ id: "note-1", text: "Note", patient: "PAT-1" }], nextOffset: null },
  { items: [{ id: "note-1", text: "Note" }, { id: "note-1", text: "Another" }], nextOffset: null },
  { items: [], nextOffset: 10 },
])("rejects malformed projected note pages", async (message) => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ message })));
  await expect(listHistoryNotes("ENC-1", "cpr1_valid", 0, new AbortController().signal)).rejects.toMatchObject({
    code: "MALFORMED",
  });
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it("never falls back to generic encounter reads after opaque binding denial", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(null, { status: 403 }));
  expect(await readVisitPhotoAppointment("ENC-1", "cpr1_valid", new AbortController().signal)).toBeNull();
  expect(fetcher).toHaveBeenCalledTimes(1);
  expect(String(fetcher.mock.calls[0]?.[0])).toContain("clinic_ui.api.encounters.history_photo_appointment");
});

it("preserves legacy encounter binding", async () => {
  const fetcher = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify({ message: {
    doctype: "Patient Encounter", name: "ENC-1", patient: "PAT-1", appointment: "APT-1",
  } }), { status: 200 }));
  expect(await readVisitPhotoAppointment("ENC-1", "PAT-1", new AbortController().signal)).toBe("APT-1");
  expect(String(fetcher.mock.calls[0]?.[0])).toContain("frappe.client.get");
});

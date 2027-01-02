import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  addActiveSlot,
  readActiveHours,
  searchActiveDoctors,
  type ActiveHours,
  type ActiveSlot,
} from "./active-doctor-hours";
import { setClinicRequestContext } from "./frappe";
import { clearNativeCsrfToken, fetchNativeSession } from "./session";

const session = vi.hoisted(() => ({ token: "active-csrf" as string | null }));
vi.mock("./session", async (importOriginal) => ({
  ...await importOriginal<typeof import("./session")>(),
  nativeCsrfToken: () => session.token,
}));

const rpc = "/api/method/clinic_ui.api.active_doctor_hours.";
const existingSlot: ActiveSlot = {
  day: "Friday",
  from_time: "17:00",
  to_time: "18:00",
  duration: 30,
  maximum_appointments: 2,
};
const newSlot: ActiveSlot = {
  day: "Wednesday",
  from_time: "10:00",
  to_time: "12:00",
  duration: 30,
  maximum_appointments: 4,
};
const timedSlots: readonly ActiveSlot[] = [
  { day: "Wednesday", from_time: "10:00", to_time: "10:15", duration: 0, maximum_appointments: 0 },
  { day: "Thursday", from_time: "11:00", to_time: "11:30", duration: 0, maximum_appointments: 0 },
  { day: "Thursday", from_time: "11:30", to_time: "12:00", duration: 0, maximum_appointments: 0 },
];
const [firstTimed, secondTimed, thirdTimed] = timedSlots as [
  ActiveSlot,
  ActiveSlot,
  ActiveSlot,
];
const queueSlots: readonly ActiveSlot[] = [
  { day: "Tuesday", from_time: "09:00", to_time: "10:00", duration: 20, maximum_appointments: 3 },
  { day: "Wednesday", from_time: "14:00", to_time: "15:00", duration: 30, maximum_appointments: 2 },
];
const zeroMaximumSlot: ActiveSlot = {
  day: "Monday",
  from_time: "09:00",
  to_time: "10:00",
  duration: 15,
  maximum_appointments: 0,
};
const hours: ActiveHours = {
  practitioner: "HP-2",
  name: "Dr. Ari",
  schedules: [{
    schedule: "Existing schedule",
    unit: "Appointment room",
    version: "v1",
    slots: [existingSlot],
  }],
};
const updated: ActiveHours = {
  ...hours,
  schedules: [{ ...hours.schedules[0]!, version: "v2", slots: [existingSlot, newSlot] }],
};
const addPayload = {
  practitioner: hours.practitioner,
  schedule: hours.schedules[0]!.schedule,
  unit: hours.schedules[0]!.unit,
  version: hours.schedules[0]!.version,
  slot: newSlot,
};
const timedPayload = {
  practitioner: hours.practitioner,
  schedule: hours.schedules[0]!.schedule,
  unit: hours.schedules[0]!.unit,
  version: hours.schedules[0]!.version,
  slots: [...timedSlots],
};
const queuePayload = {
  practitioner: hours.practitioner,
  schedule: hours.schedules[0]!.schedule,
  unit: hours.schedules[0]!.unit,
  version: hours.schedules[0]!.version,
  slots: [...queueSlots],
};
const priorSlots: readonly ActiveSlot[] = [existingSlot];
const otherSlot: ActiveSlot = { ...existingSlot, day: "Monday" };
const timedPriorSlots: readonly ActiveSlot[] = [existingSlot, otherSlot];
const timedReceipt: ActiveHours = {
  ...hours,
  schedules: [{ ...hours.schedules[0]!, version: "v2", slots: [existingSlot, otherSlot, ...timedSlots] }],
};
const queueReceipt: ActiveHours = {
  ...hours,
  schedules: [{ ...hours.schedules[0]!, version: "v2", slots: [existingSlot, otherSlot, ...queueSlots] }],
};
const readTimedHours: ActiveHours = {
  ...hours,
  schedules: [{ ...hours.schedules[0]!, slots: [existingSlot, zeroMaximumSlot, firstTimed] }],
};
const manyPriorSlots: ActiveSlot[] = Array.from({ length: 56 }, (_, i) => {
  const hour = String(Math.floor(i / 4)).padStart(2, "0");
  const minute = (i % 4) * 15;
  return {
    day: "Monday",
    from_time: `${hour}:${String(minute).padStart(2, "0")}`,
    to_time: `${hour}:${minute + 10}`,
    duration: 10,
    maximum_appointments: 1,
  };
});
const manySlotReceipt: ActiveHours = {
  ...updated,
  schedules: updated.schedules.map((schedule) => ({
    ...schedule,
    slots: [...manyPriorSlots, newSlot],
  })),
};

beforeEach(() => {
  session.token = "active-csrf";
  setClinicRequestContext({ workspace: "ADM", sessionEpoch: "active-epoch" });
});

afterEach(() => {
  setClinicRequestContext(undefined);
  clearNativeCsrfToken();
  vi.restoreAllMocks();
});

it.each(["ADM", "MGR", "REC"] as const)("admits active schedule discovery only in staff workspaces: %s", async (role) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: {
    mode: "live",
    sessionEpoch: "active-epoch",
    user: { id: "staff@example.test", displayName: "Staff", roles: [role] },
    eligibleWorkspaces: [role],
    capabilities: {},
    csrfToken: "active-csrf",
    staffActions: ["schedule", "activeSchedule"],
  } }));
  expect((await fetchNativeSession(role))?.staffActions).toEqual(
    role === "REC" ? ["schedule"] : ["schedule", "activeSchedule"],
  );
});

it.each([
  [1, undefined, { page: 1 }],
  [2, "   ", { page: 2 }],
  [3, "  สมใจ %_  ", { page: 3, query: "สมใจ %_" }],
] as const)("searches active doctors page %i with query %j", async (page, query, body) => {
  const value = { page, items: [{ id: "HP-1", name: "Dr. Ari" }], hasNext: false };
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: value }));
  const signal = new AbortController().signal;

  expect(await searchActiveDoctors(page, query, signal)).toEqual({ kind: "ready", value });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}search`, expect.objectContaining({
    method: "POST",
    body: JSON.stringify(body),
    signal,
    headers: expect.objectContaining({
      "Content-Type": "application/json",
      "X-Clinic-Workspace": "ADM",
      "X-Clinic-Session-Epoch": "active-epoch",
      "X-Frappe-CSRF-Token": "active-csrf",
    }),
  }));
});

it.each([
  { page: 0, query: undefined },
  { page: 1.5, query: undefined },
  { page: Number.NaN, query: undefined },
  { page: 1, query: "x".repeat(141) },
  { page: 1, query: "line\nbreak" },
  { page: 1, query: 42 as unknown as string },
])("does not search with invalid input %j", async ({ page, query }) => {
  const fetch = vi.spyOn(globalThis, "fetch");
  expect(await searchActiveDoctors(page, query, new AbortController().signal)).toEqual({ kind: "invalid" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  { reason: "wrong page", value: { page: 2, items: [], hasNext: false } },
  { reason: "too many rows", value: { page: 1, items: Array.from({ length: 21 }, (_, i) => ({ id: `HP-${i}`, name: "Dr. Ari" })), hasNext: false } },
  { reason: "duplicate id", value: { page: 1, items: [{ id: "HP-1", name: "Dr. Ari" }, { id: "HP-1", name: "Dr. Other" }], hasNext: false } },
  { reason: "blank name", value: { page: 1, items: [{ id: "HP-1", name: " " }], hasNext: false } },
  { reason: "extra field", value: { page: 1, items: [{ id: "HP-1", name: "Dr. Ari", role: "DOC" }], hasNext: false } },
])("rejects an invalid search page: $reason", async ({ value }) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: value }));
  expect(await searchActiveDoctors(1, undefined, new AbortController().signal)).toEqual({ kind: "unavailable" });
});

it("reads active hours with exact practitioner and CSRF-protected POST", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: hours }));
  const signal = new AbortController().signal;

  expect(await readActiveHours("HP-2", signal)).toEqual({ kind: "ready", value: hours });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}detail`, expect.objectContaining({
    method: "POST",
    body: JSON.stringify({ practitioner: "HP-2" }),
    signal,
    headers: expect.objectContaining({
      "Content-Type": "application/json",
      "X-Clinic-Workspace": "ADM",
      "X-Clinic-Session-Epoch": "active-epoch",
      "X-Frappe-CSRF-Token": "active-csrf",
    }),
  }));
});

it("reads active hours with 57 valid slots in order", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: manySlotReceipt }));

  expect(await readActiveHours("HP-2", new AbortController().signal))
    .toEqual({ kind: "ready", value: manySlotReceipt });
});

it("reads timed rows and existing positive-duration zero-maximum rows", async () => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: readTimedHours }));

  expect(await readActiveHours("HP-2", new AbortController().signal))
    .toEqual({ kind: "ready", value: readTimedHours });
});

it.each(["", " HP-2", "HP-2 ", "x".repeat(141), "HP\n2"])(
  "does not read active hours for invalid practitioner %j",
  async (practitioner) => {
    const fetch = vi.spyOn(globalThis, "fetch");
    expect(await readActiveHours(practitioner, new AbortController().signal)).toEqual({ kind: "invalid" });
    expect(fetch).not.toHaveBeenCalled();
  },
);

it.each([
  { reason: "wrong practitioner", value: { ...hours, practitioner: "HP-1" } },
  { reason: "invalid weekday", value: { ...hours, schedules: [{ ...hours.schedules[0]!, slots: [{ ...existingSlot, day: "Friday " }] }] } },
  { reason: "seconds in time", value: { ...hours, schedules: [{ ...hours.schedules[0]!, slots: [{ ...existingSlot, from_time: "17:00:00" }] }] } },
  { reason: "string duration", value: { ...hours, schedules: [{ ...hours.schedules[0]!, slots: [{ ...existingSlot, duration: "30" }] }] } },
  { reason: "negative maximum", value: { ...hours, schedules: [{ ...hours.schedules[0]!, slots: [{ ...existingSlot, maximum_appointments: -1 }] }] } },
  { reason: "negative duration", value: { ...hours, schedules: [{ ...hours.schedules[0]!, slots: [{ ...existingSlot, duration: -1 }] }] } },
  { reason: "zero duration with capacity", value: { ...hours, schedules: [{ ...hours.schedules[0]!, slots: [{ ...existingSlot, duration: 0, maximum_appointments: 1 }] }] } },
  { reason: "extra field", value: { ...hours, schedules: [{ ...hours.schedules[0]!, slots: [{ ...existingSlot, label: "Friday" }] }] } },
])("treats a malformed detail receipt as unavailable: $reason", async ({ value }) => {
  vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: value }));
  expect(await readActiveHours("HP-2", new AbortController().signal)).toEqual({ kind: "unavailable" });
});

it("adds one slot with exact payload and verifies the updated active hours receipt", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: updated }));
  const signal = new AbortController().signal;

  expect(await addActiveSlot(addPayload, signal, priorSlots)).toEqual({ kind: "ready", value: updated });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}add_slot`, expect.objectContaining({
    method: "POST",
    body: JSON.stringify(addPayload),
    signal,
    headers: expect.objectContaining({
      "Content-Type": "application/json",
      "X-Clinic-Workspace": "ADM",
      "X-Clinic-Session-Epoch": "active-epoch",
      "X-Frappe-CSRF-Token": "active-csrf",
    }),
  }));
});

it("adds timed slots in order with exact payload and verifies the updated active hours receipt", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: timedReceipt }));
  const signal = new AbortController().signal;

  expect(await addActiveSlot(timedPayload, signal, timedPriorSlots)).toEqual({
    kind: "ready",
    value: timedReceipt,
  });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}add_slot`, expect.objectContaining({
    method: "POST",
    body: JSON.stringify(timedPayload),
    signal,
    headers: expect.objectContaining({
      "Content-Type": "application/json",
      "X-Clinic-Workspace": "ADM",
      "X-Clinic-Session-Epoch": "active-epoch",
      "X-Frappe-CSRF-Token": "active-csrf",
    }),
  }));
});

it("adds queue slots across multiple days with exact payload and verifies the updated active hours receipt", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: queueReceipt }));
  const signal = new AbortController().signal;

  expect(await addActiveSlot(queuePayload, signal, timedPriorSlots)).toEqual({
    kind: "ready",
    value: queueReceipt,
  });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`${rpc}add_slot`, expect.objectContaining({
    method: "POST",
    body: JSON.stringify(queuePayload),
    signal,
    headers: expect.objectContaining({
      "Content-Type": "application/json",
      "X-Clinic-Workspace": "ADM",
      "X-Clinic-Session-Epoch": "active-epoch",
      "X-Frappe-CSRF-Token": "active-csrf",
    }),
  }));
});

it("confirms the 57th slot receipt without retry", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: manySlotReceipt }));

  expect(await addActiveSlot(addPayload, new AbortController().signal, manyPriorSlots))
    .toEqual({ kind: "ready", value: manySlotReceipt });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([
  { ...addPayload, extra: true },
  { ...addPayload, practitioner: " HP-2" },
  { ...addPayload, schedule: "" },
  { ...addPayload, unit: " " },
  { ...addPayload, version: "" },
  { ...addPayload, slot: { ...newSlot, day: "Humpday" } },
  { ...addPayload, slot: { ...newSlot, from_time: "9:00" } },
  { ...addPayload, slot: { ...newSlot, duration: 0 } },
  { ...addPayload, slot: { ...newSlot, duration: 31 } },
  { ...addPayload, slot: { ...newSlot, maximum_appointments: 0 } },
  { ...addPayload, slot: { ...newSlot, maximum_appointments: -1 } },
  { ...addPayload, slot: { ...newSlot, maximum_appointments: "4" } },
  { ...addPayload, slot: firstTimed },
  { ...timedPayload, slot: newSlot },
  {
    practitioner: hours.practitioner,
    schedule: hours.schedules[0]!.schedule,
    unit: hours.schedules[0]!.unit,
    version: hours.schedules[0]!.version,
  },
  { ...timedPayload, slots: [] },
  { ...timedPayload, slots: [newSlot, firstTimed] },
  { ...timedPayload, slots: [firstTimed, newSlot] },
  { ...timedPayload, slots: [{ ...firstTimed, duration: 15 }] },
  { ...timedPayload, slots: [{ ...firstTimed, maximum_appointments: 1 }] },
  { ...timedPayload, slots: [{ ...firstTimed, from_time: "10:15" }] },
  { ...timedPayload, slots: [{ ...firstTimed, label: "Wednesday" }] },
  { ...timedPayload, slots: "Wednesday" },
  { ...timedPayload, extra: true },
])("does not POST invalid add slot payload %j", async (payload) => {
  const fetch = vi.spyOn(globalThis, "fetch");
  expect(await addActiveSlot(
    payload as Parameters<typeof addActiveSlot>[0],
    new AbortController().signal,
    priorSlots,
  )).toEqual({ kind: "invalid" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  { reason: "wrong practitioner", value: { ...updated, practitioner: "HP-1" } },
  { reason: "missing schedule", value: { ...updated, schedules: [{ ...updated.schedules[0]!, schedule: "Other" }] } },
  { reason: "wrong unit", value: { ...updated, schedules: [{ ...updated.schedules[0]!, unit: "Other unit" }] } },
  { reason: "unchanged version", value: { ...updated, schedules: [{ ...updated.schedules[0]!, version: "v1" }] } },
  { reason: "duplicate added slot", value: { ...updated, schedules: [{ ...updated.schedules[0]!, slots: [existingSlot, newSlot, newSlot] }] } },
  { reason: "slot not present", value: hours },
  { reason: "slot differs", value: { ...updated, schedules: [{ ...updated.schedules[0]!, slots: [existingSlot, { ...newSlot, to_time: "12:30" }] }] } },
  { reason: "extra field", value: { ...updated, extra: true } },
])("treats a non-exact added receipt as uncertain without retry: $reason", async ({ value }) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message: value }));
  expect(await addActiveSlot(addPayload, new AbortController().signal, priorSlots)).toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([
  { reason: "missing Friday", slots: [otherSlot, newSlot] },
  { reason: "Wednesday alone", slots: [newSlot] },
  { reason: "changed Friday", slots: [otherSlot, { ...existingSlot, maximum_appointments: 1 }, newSlot] },
  { reason: "extra row", slots: [otherSlot, existingSlot, { ...existingSlot, day: "Tuesday" as const }, newSlot] },
  { reason: "reordered previous rows", slots: [existingSlot, otherSlot, newSlot] },
  { reason: "new slot not appended", slots: [otherSlot, newSlot, existingSlot] },
])("does not accept or retry a receipt with $reason", async ({ slots }) => {
  const message = { ...updated, schedules: [{ ...updated.schedules[0]!, slots }] };
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

  expect(await addActiveSlot(addPayload, new AbortController().signal, [otherSlot, existingSlot]))
    .toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([
  { reason: "missing appended row", slots: [existingSlot, otherSlot, firstTimed, secondTimed] },
  { reason: "extra appended row", slots: [existingSlot, otherSlot, firstTimed, secondTimed, thirdTimed, { ...thirdTimed, day: "Friday" as const, from_time: "18:00", to_time: "18:15" }] },
  { reason: "reordered appended rows", slots: [existingSlot, otherSlot, secondTimed, firstTimed, thirdTimed] },
  { reason: "wrong appended suffix", slots: [existingSlot, otherSlot, firstTimed, secondTimed, { ...thirdTimed, to_time: "12:15" }] },
  { reason: "missing prior row", slots: [otherSlot, firstTimed, secondTimed, thirdTimed] },
  { reason: "changed prior row", slots: [{ ...existingSlot, maximum_appointments: 1 }, otherSlot, firstTimed, secondTimed, thirdTimed] },
  { reason: "reordered prior rows", slots: [otherSlot, existingSlot, firstTimed, secondTimed, thirdTimed] },
])("treats a non-exact timed receipt as uncertain without retry: $reason", async ({ slots }) => {
  const message = { ...timedReceipt, schedules: [{ ...timedReceipt.schedules[0]!, slots }] };
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json({ message }));

  expect(await addActiveSlot(timedPayload, new AbortController().signal, timedPriorSlots))
    .toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("treats a timed receipt carrying both slot and slots as uncertain without retry", async () => {
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValue(Response.json({ message: { ...timedReceipt, slot: newSlot } }));

  expect(await addActiveSlot(timedPayload, new AbortController().signal, timedPriorSlots))
    .toEqual({ kind: "uncertain" });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("does not send any POST without CSRF", async () => {
  session.token = null;
  const fetch = vi.spyOn(globalThis, "fetch");
  const signal = new AbortController().signal;

  expect(await searchActiveDoctors(1, undefined, signal)).toEqual({ kind: "denied" });
  expect(await readActiveHours("HP-2", signal)).toEqual({ kind: "denied" });
  expect(await addActiveSlot(addPayload, signal, priorSlots)).toEqual({ kind: "denied" });
  expect(fetch).not.toHaveBeenCalled();
});

it.each([
  { status: 401, read: "expired" },
  { status: 403, read: "forbidden" },
] as const)("maps HTTP %i for reads and writes to $read", async ({ status, read }) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(null, { status }));
  const signal = new AbortController().signal;

  expect(await searchActiveDoctors(1, undefined, signal)).toEqual({ kind: read });
  expect(await readActiveHours("HP-2", signal)).toEqual({ kind: read });
  expect(await addActiveSlot(addPayload, signal, priorSlots)).toEqual({ kind: read });
  expect(fetch).toHaveBeenCalledTimes(3);
});

it("classifies validation errors and keeps ambiguous read failures unavailable", async () => {
  vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(Response.json({ code: "VALIDATION" }, { status: 422 }))
    .mockResolvedValueOnce(Response.json({ message: { code: "VALIDATION" } }, { status: 422 }))
    .mockResolvedValueOnce(Response.json({ message: { code: "UNKNOWN" } }, { status: 422 }))
    .mockResolvedValueOnce(Response.json({ message: { code: "VALIDATION" } }, { status: 422 }))
    .mockResolvedValueOnce(Response.json({ message: { code: "UNKNOWN" } }, { status: 422 }));
  const signal = new AbortController().signal;

  expect(await searchActiveDoctors(1, undefined, signal)).toEqual({ kind: "invalid" });
  expect(await readActiveHours("HP-2", signal)).toEqual({ kind: "invalid" });
  expect(await searchActiveDoctors(1, undefined, signal)).toEqual({ kind: "unavailable" });
  expect(await addActiveSlot(addPayload, signal, priorSlots)).toEqual({ kind: "invalid" });
  expect(await addActiveSlot(addPayload, signal, priorSlots)).toEqual({ kind: "uncertain" });
});

it.each([
  [409, { message: { code: "OPERATION_CONFLICT" } }, "conflict"],
  [409, { code: "STALE_VERSION" }, "conflict"],
  [409, { message: { code: "WRITE_UNCERTAIN" } }, "uncertain"],
  [409, { message: { code: "UNKNOWN" } }, "uncertain"],
  [422, { message: { code: "UNKNOWN" } }, "uncertain"],
  [500, {}, "uncertain"],
  [503, { message: { code: "UNAVAILABLE" } }, "uncertain"],
] as const)("classifies add slot HTTP %i with %j as %s without retry", async (status, body, kind) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json(body, { status }));

  expect(await addActiveSlot(addPayload, new AbortController().signal, priorSlots)).toEqual({ kind });
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("returns unavailable for read HTTP failures and does not retry", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(null, { status: 503 }));

  expect(await searchActiveDoctors(1, undefined, new AbortController().signal)).toEqual({ kind: "unavailable" });
  expect(await readActiveHours("HP-2", new AbortController().signal)).toEqual({ kind: "unavailable" });
  expect(fetch).toHaveBeenCalledTimes(2);
});

it.each(["read", "add"] as const)("returns failure without retry after a network error on %s", async (operation) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Network failure"));
  const signal = new AbortController().signal;

  if (operation === "read") {
    expect(await readActiveHours("HP-2", signal)).toEqual({ kind: "unavailable" });
  } else {
    expect(await addActiveSlot(addPayload, signal, priorSlots)).toEqual({ kind: "uncertain" });
  }
  expect(fetch).toHaveBeenCalledTimes(1);
});

import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const text = z.string().refine((value) =>
  value.length > 0 && [...value].length <= 140 &&
  value === value.trim() && !/[\x00-\x1f\x7f]/.test(value));
const pageNumber = z.number().int().min(1).max(50);
const pageSchema = z.strictObject({
  page: pageNumber,
  items: z.array(z.strictObject({ id: text, name: text })).max(20),
  hasNext: z.boolean(),
}).refine(({ items }) => new Set(items.map(({ id }) => id)).size === items.length);

const time = z.string().regex(/^(?:[01]\d|2[0-3]):[0-5]\d$/);
function minutes(value: string) {
  return Number(value.slice(0, 2)) * 60 + Number(value.slice(3));
}

const slotSchema = z.strictObject({
  day: z.enum(["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]),
  from_time: time,
  to_time: time,
  duration: z.number().nonnegative(),
  maximum_appointments: z.number().int().nonnegative(),
}).refine(({ from_time, to_time, duration, maximum_appointments }) =>
  from_time < to_time &&
  (maximum_appointments === 0 || duration > 0) &&
  duration * maximum_appointments <= minutes(to_time) - minutes(from_time));

const selection = { schedule: text, unit: text, version: text };
const hoursSchema = z.strictObject({
  practitioner: text,
  name: text,
  schedules: z.array(z.strictObject({ ...selection, slots: z.array(slotSchema) })).max(32),
}).refine(({ schedules }) =>
  new Set(schedules.map(({ schedule, unit }) => JSON.stringify([schedule, unit]))).size === schedules.length);
const queueSlotSchema = slotSchema.refine(({ duration, maximum_appointments }) =>
  duration > 0 && maximum_appointments > 0);
const timedSlotSchema = slotSchema.refine(({ duration, maximum_appointments }) =>
  duration === 0 && maximum_appointments === 0);
const additionSchema = z.union([
  z.strictObject({
    practitioner: text,
    ...selection,
    slot: queueSlotSchema,
  }),
  z.strictObject({
    practitioner: text,
    ...selection,
    slots: z.union([
      z.array(queueSlotSchema).min(1),
      z.array(timedSlotSchema).min(1),
    ]),
  }),
]);
const errorEnvelope = z.object({
  code: z.string().optional(),
  message: z.object({ code: z.string() }).optional(),
});

export type ActiveDoctorPage = z.infer<typeof pageSchema>;
export type ActiveHours = z.infer<typeof hoursSchema>;
export type ActiveSlot = z.infer<typeof slotSchema>;
type ActiveSlotAddition = z.infer<typeof additionSchema>;
type Outcome<T> = { kind: "ready"; value: T } |
  { kind: "denied" | "expired" | "forbidden" | "invalid" | "conflict" | "unavailable" | "uncertain" };

async function request<T>(
  method: "search" | "detail" | "add_slot",
  body: { page: number; query?: string } | { practitioner: string } | ActiveSlotAddition,
  schema: z.ZodType<T>,
  signal: AbortSignal,
): Promise<Outcome<T>> {
  const token = nativeCsrfToken();
  if (!token) return { kind: "denied" };
  if (signal.aborted) return { kind: "unavailable" };
  const write = method === "add_slot";
  try {
    const response = await frappeRequest(`clinic_ui.api.active_doctor_hours.${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify(body),
      signal,
    });
    if (response.status === 401) return { kind: "expired" };
    if (response.status === 403) return { kind: "forbidden" };
    if (response.status === 422 || (write && response.status === 409)) {
      const parsed = errorEnvelope.safeParse(await response.json());
      const code = parsed.data?.message?.code ?? parsed.data?.code;
      if (response.status === 422 && code === "VALIDATION") return { kind: "invalid" };
      if (response.status === 409 && (code === "STALE_VERSION" || code === "OPERATION_CONFLICT"))
        return { kind: "conflict" };
    }
    if (response.ok) {
      const parsed = z.strictObject({ message: schema }).safeParse(await response.json());
      if (parsed.success && !signal.aborted) return { kind: "ready", value: parsed.data.message };
    }
  } catch {
    // An unreadable or lost write response cannot prove whether the slot was saved.
  }
  return { kind: write ? "uncertain" : "unavailable" };
}

export async function searchActiveDoctors(page: number, query: string | undefined, signal: AbortSignal): Promise<Outcome<ActiveDoctorPage>> {
  if (!pageNumber.safeParse(page).success || (query !== undefined && typeof query !== "string"))
    return { kind: "invalid" };
  const term = query?.trim();
  if (term && !text.safeParse(term).success) return { kind: "invalid" };
  return request("search", term ? { page, query: term } : { page },
    pageSchema.refine((value) => value.page === page), signal);
}

export async function readActiveHours(practitioner: string, signal: AbortSignal): Promise<Outcome<ActiveHours>> {
  if (!text.safeParse(practitioner).success) return { kind: "invalid" };
  return request("detail", { practitioner }, hoursSchema.refine((value) => value.practitioner === practitioner), signal);
}

export async function addActiveSlot(
  payload: ActiveSlotAddition,
  signal: AbortSignal,
  priorSlots: readonly ActiveSlot[],
): Promise<Outcome<ActiveHours>> {
  const parsed = additionSchema.safeParse(payload);
  if (!parsed.success) return { kind: "invalid" };
  const addition = parsed.data;
  const { practitioner, schedule, unit, version } = addition;
  const addedSlots = "slot" in addition ? [addition.slot] : addition.slots;
  const expectedSlots = [...priorSlots.map((row) => ({ ...row })), ...addedSlots];
  const receipt = hoursSchema.refine((value) => {
    if (value.practitioner !== practitioner) return false;
    const updated = value.schedules.find((entry) => entry.schedule === schedule && entry.unit === unit);
    return updated && updated.version !== version && updated.slots.length === expectedSlots.length &&
      updated.slots.every((row, index) => {
        const expected = expectedSlots[index]!;
        return row.day === expected.day && row.from_time === expected.from_time &&
          row.to_time === expected.to_time && row.duration === expected.duration &&
          row.maximum_appointments === expected.maximum_appointments;
      });
  });
  return request("add_slot", addition, receipt, signal);
}

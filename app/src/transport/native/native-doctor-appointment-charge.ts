import { z } from "zod";
import { frappeRequest } from "./frappe";
import { isAppointmentRef } from "./linked-encounter";

const appointmentFields = {
  appointment: z.string().refine(isAppointmentRef),
  date: z.iso.date().refine((date) => date.length === 10 && !date.startsWith("0000")),
  status: z.enum(["Checked In", "Closed"]),
};
const message = z.discriminatedUnion("state", [
  z.strictObject({
    ...appointmentFields,
    state: z.literal("billable"),
    service: z.string().min(1).max(256).refine((value) => value.trim() === value && !/[\u0000-\u001f\u007f]/u.test(value)),
    amount: z.number().finite().positive(),
    currency: z.string().length(3).regex(/^[A-Z]{3}$/),
  }),
  z.strictObject({
    ...appointmentFields,
    state: z.literal("not_billable"),
    service: z.null(),
    amount: z.null(),
    currency: z.null(),
  }),
]);
const projection = z.strictObject({ message });

export async function readDoctorAppointmentCharge(appointment: string, signal: AbortSignal) {
  if (!isAppointmentRef(appointment)) throw new Error("Invalid appointment reference");
  const params = new URLSearchParams({ appointment_ref: appointment });
  const response = await frappeRequest(`clinic_ui.api.encounters.billing_preview_for_appointment?${params}`, { signal });
  if (response.status === 401 || response.status === 403) return { state: "denied" } as const;
  if (!response.ok) throw new Error("Appointment charge unavailable");
  const result = projection.safeParse(await response.json());
  if (!result.success || result.data.message.appointment !== appointment)
    throw new Error("Invalid appointment charge");
  return result.data.message;
}

const rowId = z.string().min(1).max(256).refine((value) =>
  value.trim() === value && !/[\u0000-\u001f\u007f]/u.test(value));
const label = z.string().refine((value) => value.trim() !== "" && !/[\u0000-\u001f\u007f]/u.test(value)).nullable();
const medicationLine = z.strictObject({
  id: rowId, medication: label, item: label, state: z.enum(["unpriced", "unsupported"]),
});
const restrictedMedicationLine = z.strictObject({
  id: rowId, medication: rowId, item: rowId, state: z.literal("unpriced"),
});
const restrictedMedications = z.strictObject({
  state: z.literal("available"),
  complete: z.literal(false),
  source: z.literal("restricted_identity"),
  items: z.array(restrictedMedicationLine).min(1).max(100),
});
const procedureLine = z.strictObject({ id: rowId, procedure: label, state: z.literal("unpriced") });
function section<T extends z.ZodType>(line: T) {
  return z.discriminatedUnion("state", [
    z.strictObject({ state: z.literal("available"), complete: z.boolean(), items: z.array(line).max(100) }),
    z.strictObject({ state: z.literal("unavailable"), complete: z.literal(false), items: z.tuple([]) }),
  ]);
}
const detailProjection = z.strictObject({ message: z.strictObject({
  appointment: appointmentFields.appointment,
  encounter: rowId.nullable(),
  medications: z.union([section(medicationLine), restrictedMedications]),
  procedures: section(procedureLine),
  posted_details: z.strictObject({ state: z.literal("unavailable") }),
}) });

export async function readDoctorVisitChargeDetail(appointment: string, signal: AbortSignal) {
  if (!isAppointmentRef(appointment)) throw new Error("Invalid appointment reference");
  const params = new URLSearchParams({ appointment_ref: appointment });
  const response = await frappeRequest(`clinic_ui.api.encounters.charge_detail_for_appointment?${params}`, { signal, redirect: "error" });
  if (response.status === 401 || response.status === 403) return { state: "denied" } as const;
  if (!response.ok) throw new Error("Saved plan details unavailable");
  const result = detailProjection.safeParse(await response.json());
  if (!result.success || result.data.message.appointment !== appointment) throw new Error("Invalid saved plan details");
  const detail = result.data.message;
  const parts = [detail.medications, detail.procedures];
  if (parts.some(({ items }) => new Set(items.map(({ id }) => id)).size !== items.length) ||
      (detail.encounter === null && parts.some((part) => part.state !== "available" || !part.complete || part.items.length > 0)))
    throw new Error("Invalid saved plan detail rows");
  return { state: "available", detail } as const;
}

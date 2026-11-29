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

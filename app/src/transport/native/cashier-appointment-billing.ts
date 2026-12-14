import { z } from "zod";
import { frappeRequest, FRAPPE_CSRF_HEADER } from "./frappe";
import { nativeCsrfToken } from "./session";

const method = "clinic_ui.api.cashier_appointment_billing.";
const appointmentRef = z.string().min(1).max(140);
const queue = z.object({
  rows: z.array(z.object({
    appointment_ref: appointmentRef,
    appointment_date: z.string().regex(/^\d{4}-\d{2}-\d{2}$/),
    appointment_time: z.string().regex(/^\d{2}:\d{2}$/),
    patient_label: z.string().min(1).max(140).nullable(),
  })).max(25),
  next_offset: z.number().int().positive().max(1_000_000).nullable(),
});

const amount = z.number().finite().nonnegative();
const lineValues = { qty: z.number().finite().positive(), rate: amount, amount };
const line = z.discriminatedUnion("kind", [
  z.object({ kind: z.literal("consultation"), label: z.literal("Consultation"), ...lineValues }),
  z.object({ kind: z.literal("lab"), label: z.literal("Laboratory"), ...lineValues }),
]);
const review = z.discriminatedUnion("state", [
  z.object({ state: z.literal("unavailable"), appointment_ref: appointmentRef }),
  z.object({
    state: z.literal("ready"),
    appointment_ref: appointmentRef,
    currency: z.string().regex(/^[A-Z]{3}$/),
    lines: z.array(line).min(1),
    net_total: amount,
    taxes_and_charges: amount,
    grand_total: amount,
  }),
]);

export type CashierAppointmentQueue = z.infer<typeof queue>;
export type CashierAppointmentReview = z.infer<typeof review>;

async function message(response: Response): Promise<unknown> {
  if (!response.ok) throw new Error("Appointment billing unavailable");
  return z.object({ message: z.unknown() }).parse(await response.json()).message;
}

export async function readCashierAppointmentQueue(offset: number, signal: AbortSignal) {
  const page = queue.parse(await message(
    await frappeRequest(`${method}queue?offset=${offset}`, { signal }),
  ));
  if (page.next_offset !== null && page.next_offset <= offset) {
    throw new Error("Appointment billing queue unavailable");
  }
  return page;
}

export async function reviewCashierAppointment(ref: string, signal: AbortSignal) {
  const csrf = nativeCsrfToken();
  if (!csrf) throw new Error("Appointment billing unavailable");
  // This POST requests an in-memory review only; it never creates an invoice.
  const result = review.parse(await message(await frappeRequest(`${method}review`, {
    method: "POST",
    signal,
    headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: csrf },
    body: JSON.stringify({ appointment_ref: ref }),
  })));
  if (result.appointment_ref !== ref) throw new Error("Appointment billing unavailable");
  return result;
}

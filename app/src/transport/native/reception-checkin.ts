import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

type Eligibility =
  | { eligible: false }
  | { eligible: true; confirmation: string };
function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
function exact(value: Record<string, unknown>, keys: string[]) {
  return (
    Object.keys(value).length === keys.length &&
    keys.every((key) => Object.hasOwn(value, key))
  );
}
function message(body: unknown): Record<string, unknown> {
  if (!record(body) || !record(body.message))
    throw new Error("invalid response");
  return body.message;
}
export function parseEligibility(body: unknown): Eligibility {
  const value = message(body);
  if (exact(value, ["eligible"]) && value.eligible === false)
    return { eligible: false };
  if (
    exact(value, ["eligible", "confirmation"]) &&
    value.eligible === true &&
    typeof value.confirmation === "string" &&
    value.confirmation.trim() !== ""
  )
    return { eligible: true, confirmation: value.confirmation };
  throw new Error("invalid response");
}
export function parseCheckinResult(body: unknown, id: string): void {
  const value = message(body);
  if (
    !exact(value, ["appointment_id", "status"]) ||
    value.appointment_id !== id ||
    value.status !== "Checked In"
  )
    throw new Error("invalid response");
}
export async function fetchReceptionEligibility(
  id: string,
  modified: string,
): Promise<Eligibility> {
  const query = new URLSearchParams({
    appointment_id: id,
    base_modified: modified,
  });
  const response = await frappeRequest(
    `clinic_ui.api.reception_checkin.eligibility?${query}`,
    { method: "GET" },
  );
  if (!response.ok) throw new Error("unavailable");
  return parseEligibility(await response.json());
}
export function canSubmitReceptionCheckin(): boolean {
  return Boolean(nativeCsrfToken());
}
export async function submitReceptionCheckin(
  id: string,
  confirmation: string,
): Promise<void> {
  const csrf = nativeCsrfToken();
  if (!csrf) throw new Error("unavailable");
  const response = await frappeRequest(
    "clinic_ui.api.reception_checkin.submit",
    {
      method: "POST",
      headers: {
        "content-type": "application/json",
        [FRAPPE_CSRF_HEADER]: csrf,
      },
      body: JSON.stringify({ appointment_id: id, confirmation }),
    },
  );
  if (!response.ok) throw new Error("unavailable");
  parseCheckinResult(await response.json(), id);
}

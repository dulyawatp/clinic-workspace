import { z } from "zod";
import { captureClinicRequestContext, frappeRequest, FRAPPE_CSRF_HEADER } from "./frappe";
import { nativeCsrfToken } from "./session";

export const AUTHORIZED_ORDER_PAGE_SIZE = 20;
const exactText = z.string().refine((value) =>
  value.length > 0 && Array.from(value).length <= 140 &&
  !/[\u0000-\u001f\u007f]/u.test(value) && !/^\p{White_Space}|\p{White_Space}$/u.test(value));
const summaryFields = {
  request: exactText, version: exactText, company: exactText, medication: exactText, item_code: exactText,
};
const summary = z.strictObject(summaryFields);
export type AuthorizedOrderRow = z.infer<typeof summary>;
const listResponse = z.object({
  message: z.strictObject({
    items: z.array(summary).max(AUTHORIZED_ORDER_PAGE_SIZE)
      .refine((rows) => new Set(rows.map(({ request }) => request)).size === rows.length),
    has_more: z.boolean(),
    manual_review: z.boolean(),
  }),
});
const detailResponse = z.object({
  message: z.strictObject({
    ...summaryFields,
    patient: exactText, patient_name: exactText, quantity: z.number().int().positive(),
    dosage: exactText, dosage_form: exactText, period: exactText, comment: z.union([z.string(), z.null()]),
    stock_uom: exactText,
  }),
});
const preparationResponse = z.object({
  message: z.strictObject({
    request: exactText, version: exactText, company: exactText, item_code: exactText,
    quantity: z.number().int().positive(), stock_uom: exactText,
    state: z.enum(["unpicked", "draft", "submitted", "manual_review"]),
    balances: z.array(z.strictObject({ warehouse: exactText, actual_qty: z.number().finite().positive() }))
      .max(20).refine((rows) => new Set(rows.map(({ warehouse }) => warehouse)).size === rows.length),
  }).refine(({ state, balances }) => state === "unpicked" || balances.length === 0),
});
type PreparationReview = z.infer<typeof preparationResponse>["message"];

type Failure = { state: "denied" | "expired" | "unavailable" | "lost" | "stale" };
type Wire = Failure | { state: "response"; body: unknown };

async function postOrderRead(
  method: "authorized_orders" | "review_order" | "review_preparation",
  body: { offset: number } | { request: string; version: string },
  signal: AbortSignal,
): Promise<Wire> {
  const csrf = nativeCsrfToken();
  const isCurrent = captureClinicRequestContext();
  if (signal.aborted) return { state: "unavailable" };
  if (!csrf) return { state: "expired" };
  let response: Response;
  try {
    response = await frappeRequest(`clinic_ui.api.dispensing.${method}`, {
      method: "POST", signal,
      headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: csrf },
      body: JSON.stringify(body),
    });
  } catch {
    return { state: signal.aborted || !isCurrent() ? "unavailable" : "lost" };
  }
  if (signal.aborted || !isCurrent()) return { state: "unavailable" };
  if (response.status === 401) return { state: "expired" };
  if (response.status === 403) return { state: "denied" };
  if (method !== "authorized_orders" && (response.status === 404 || response.status === 409)) return { state: "stale" };
  if (!response.ok) return { state: "unavailable" };
  try {
    const payload: unknown = await response.json();
    if (!signal.aborted && isCurrent()) return { state: "response", body: payload };
  } catch {
    // Do not surface raw errors or unvalidated data.
  }
  return { state: "unavailable" };
}

export async function readAuthorizedOrders(offset: number, signal: AbortSignal): Promise<
  Failure | { state: "ready"; page: z.infer<typeof listResponse>["message"] }
> {
  if (!Number.isSafeInteger(offset) || offset < 0) return { state: "unavailable" };
  const result = await postOrderRead("authorized_orders", { offset }, signal);
  if (result.state !== "response") return result;
  const parsed = listResponse.safeParse(result.body);
  return parsed.success ? { state: "ready", page: parsed.data.message } : { state: "unavailable" };
}

export async function reviewAuthorizedOrder(row: AuthorizedOrderRow, signal: AbortSignal): Promise<
  Failure | { state: "ready"; order: z.infer<typeof detailResponse>["message"] }
> {
  const { request, version, company, medication, item_code } = row;
  if (!exactText.safeParse(request).success || !exactText.safeParse(version).success) return { state: "unavailable" };
  const result = await postOrderRead("review_order", { request, version }, signal);
  if (result.state !== "response") return result;
  const parsed = detailResponse.safeParse(result.body);
  if (!parsed.success) return { state: "unavailable" };
  const order = parsed.data.message;
  if (order.request !== request || order.version !== version || order.company !== company ||
      order.medication !== medication || order.item_code !== item_code) return { state: "stale" };
  return { state: "ready", order };
}

export async function reviewPreparation(order: z.infer<typeof detailResponse>["message"], signal: AbortSignal): Promise<
  Failure | { state: "ready"; preparation: PreparationReview }
> {
  const { request, version, company, item_code, quantity, stock_uom } = order;
  if (!exactText.safeParse(request).success || !exactText.safeParse(version).success) return { state: "unavailable" };
  const result = await postOrderRead("review_preparation", { request, version }, signal);
  if (result.state !== "response") return result;
  const parsed = preparationResponse.safeParse(result.body);
  if (!parsed.success) return { state: "unavailable" };
  const preparation = parsed.data.message;
  if (preparation.request !== request || preparation.version !== version || preparation.company !== company ||
      preparation.item_code !== item_code || preparation.quantity !== quantity || preparation.stock_uom !== stock_uom) {
    return { state: "stale" };
  }
  return { state: "ready", preparation };
}

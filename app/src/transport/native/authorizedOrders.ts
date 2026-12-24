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
const stockIdentity = {
  request: exactText, version: exactText, company: exactText, item_code: exactText,
  quantity: z.number().int().positive(), stock_uom: exactText,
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
const opaqueToken = z.string().refine((value) => value.length === 64 && /^[a-f0-9]+$/u.test(value));
const detailResponse = z.object({
  message: z.strictObject({
    ...summaryFields,
    patient: exactText, patient_name: exactText, quantity: z.number().int().positive(),
    dosage: exactText, dosage_form: exactText, period: exactText, comment: z.union([z.string(), z.null()]),
    stock_uom: exactText,
    visit_group: opaqueToken.optional(),
  }),
});
const lotQuantity = z.number().finite().nonnegative();
const lotExpiry = z.iso.date().refine((value) => value.length === 10 && !value.startsWith("0000")).nullable();
const optionalLot = { batch_no: exactText.optional(), expiry_date: lotExpiry.optional() };
const preparationLot = z.strictObject({
  batch_no: exactText,
  expiry_date: lotExpiry,
  available_qty: lotQuantity, outstanding_qty: lotQuantity, pickable_qty: lotQuantity,
});

function decimalParts(quantity: number) {
  const [mantissa = "", exponent = "0"] = quantity.toString().split("e");
  const places = mantissa.split(".")[1]?.length ?? 0;
  return { digits: BigInt(mantissa.replace(".", "")), exponent: Number(exponent) - places };
}

function withinLotRemainder(available: number, outstanding: number, pickable: number) {
  if (pickable === 0) return true;
  // Compare on a common decimal scale without binary subtraction or a tolerance.
  const a = decimalParts(available);
  const o = decimalParts(outstanding);
  const p = decimalParts(pickable);
  const exponent = Math.min(a.exponent, o.exponent, p.exponent);
  const scaled = (part: ReturnType<typeof decimalParts>) => part.digits * 10n ** BigInt(part.exponent - exponent);
  return scaled(p) + scaled(o) <= scaled(a);
}

const preparationBalance = z.strictObject({
  warehouse: exactText, actual_qty: z.number().finite().positive(),
  lots: z.array(preparationLot).nullable().optional(),
}).refine(({ lots, actual_qty }) => !lots || (
  new Set(lots.map(({ batch_no }) => batch_no)).size === lots.length &&
  lots.every(({ pickable_qty, available_qty, outstanding_qty }) =>
    pickable_qty <= Math.min(available_qty, actual_qty) &&
    withinLotRemainder(available_qty, outstanding_qty, pickable_qty))
));
const preparationResponse = z.object({
  message: z.strictObject({
    ...stockIdentity,
    state: z.enum(["unpicked", "draft", "submitted", "manual_review"]),
    ...optionalLot,
    balances: z.array(preparationBalance).max(20).refine((rows) =>
      new Set(rows.map(({ warehouse }) => warehouse)).size === rows.length &&
      rows.every(({ lots }) => (lots !== undefined) === (rows[0]?.lots !== undefined))),
  }).refine(({ state, balances, batch_no, expiry_date }) =>
    (state === "unpicked" || balances.length === 0) &&
    (batch_no === undefined) === (expiry_date === undefined) &&
    (batch_no === undefined || state === "draft" || state === "submitted")),
});
type PreparationReview = z.infer<typeof preparationResponse>["message"];
const pickProposal = z.strictObject({
  ...stockIdentity,
  warehouse: exactText, state: z.enum(["unpicked", "draft", "submitted"]),
  pick: z.union([exactText, z.null()]), pick_version: z.union([exactText, z.null()]),
  review_token: z.union([opaqueToken, z.null()]),
  ...optionalLot,
}).refine(({ state, pick, pick_version, review_token, batch_no, expiry_date }) =>
  (state === "unpicked" ? pick === null && pick_version === null : pick !== null && pick_version !== null) &&
  (state === "submitted" ? review_token === null : review_token !== null) &&
  (batch_no === undefined) === (expiry_date === undefined));
const pickResponse = z.object({ message: pickProposal });
const recoveryAction = z.enum(["delete", "cancel"]);
const recoveryProposal = z.strictObject({
  ...stockIdentity,
  warehouse: exactText, pick: exactText, pick_version: exactText,
  batch_no: exactText.nullable(), action: recoveryAction, review_token: opaqueToken,
});
export type PickRecovery = z.infer<typeof recoveryProposal>;
const recoveryResponse = z.object({ message: recoveryProposal });
const recoveryAcknowledgement = z.object({
  message: z.strictObject({
    request: exactText, version: exactText, action: recoveryAction, status: z.literal("acknowledged"),
  }),
});
const pickAction = z.enum(["create", "submit"]);
const acknowledgement = z.object({
  message: z.strictObject({
    request: exactText, version: exactText, action: pickAction,
    status: exactText.refine((value) => value === "acknowledged"),
  }),
});
const batchAcknowledgement = z.object({
  message: z.strictObject({
    requests: z.array(exactText).min(2).max(AUTHORIZED_ORDER_PAGE_SIZE), action: pickAction,
    status: exactText.refine((value) => value === "acknowledged"),
  }),
});
export type PickProposal = z.infer<typeof pickProposal>;
export type PickAction = z.infer<typeof pickAction>;

type Failure = { state: "denied" | "expired" | "unavailable" | "lost" | "stale" };
type Wire = Failure | { state: "response"; body: unknown };
type Confirmation = { request: string; version: string; warehouse: string; action: PickAction; review_token: string; batch_no?: string };

async function postOrder(
  method: "authorized_orders" | "review_order" | "review_preparation" | "review_pick" | "confirm_pick" |
    "review_pick_recovery" | "confirm_pick_recovery",
  body: { offset: number } | { request: string; version: string; warehouse?: string | null; batch_no?: string } |
    Confirmation | { selections: Confirmation[] },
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
  const result = await postOrder("authorized_orders", { offset }, signal);
  if (result.state !== "response") return result;
  const parsed = listResponse.safeParse(result.body);
  return parsed.success ? { state: "ready", page: parsed.data.message } : { state: "unavailable" };
}

export async function reviewAuthorizedOrder(row: AuthorizedOrderRow, signal: AbortSignal): Promise<
  Failure | { state: "ready"; order: z.infer<typeof detailResponse>["message"] }
> {
  const { request, version, company, medication, item_code } = row;
  if (!exactText.safeParse(request).success || !exactText.safeParse(version).success) return { state: "unavailable" };
  const result = await postOrder("review_order", { request, version }, signal);
  if (result.state !== "response") return result;
  const parsed = detailResponse.safeParse(result.body);
  if (!parsed.success) return { state: "unavailable" };
  const order = parsed.data.message;
  if (order.request !== request || order.version !== version || order.company !== company ||
      order.medication !== medication || order.item_code !== item_code) return { state: "stale" };
  return { state: "ready", order };
}

/** Verified shortcut entry: only the exact request/version recorded by the Doctor. */
export async function reviewTargetOrder(
  target: { request: string; version: string }, signal: AbortSignal,
): Promise<Failure | { state: "ready"; order: z.infer<typeof detailResponse>["message"] }> {
  const { request, version } = target;
  if (!exactText.safeParse(request).success || !exactText.safeParse(version).success) return { state: "unavailable" };
  const result = await postOrder("review_order", { request, version }, signal);
  if (result.state !== "response") return result;
  const parsed = detailResponse.safeParse(result.body);
  if (!parsed.success) return { state: "unavailable" };
  const order = parsed.data.message;
  if (order.request !== request || order.version !== version) return { state: "stale" };
  return { state: "ready", order };
}

type OrderIdentity = Pick<PickProposal, keyof typeof stockIdentity>;

function matchesOrder(review: OrderIdentity, order: OrderIdentity) {
  return review.request === order.request && review.version === order.version && review.company === order.company &&
    review.item_code === order.item_code && review.quantity === order.quantity && review.stock_uom === order.stock_uom;
}

export async function reviewPreparation(order: OrderIdentity, signal: AbortSignal): Promise<
  Failure | { state: "ready"; preparation: PreparationReview }
> {
  const { request, version } = order;
  if (!exactText.safeParse(request).success || !exactText.safeParse(version).success) return { state: "unavailable" };
  const result = await postOrder("review_preparation", { request, version }, signal);
  if (result.state !== "response") return result;
  const parsed = preparationResponse.safeParse(result.body);
  if (!parsed.success) return { state: "unavailable" };
  const preparation = parsed.data.message;
  if (!matchesOrder(preparation, order)) return { state: "stale" };
  return { state: "ready", preparation };
}

export async function reviewPick(order: OrderIdentity, warehouse: string | null, signal: AbortSignal, batchNo?: string): Promise<
  Failure | { state: "ready"; proposal: PickProposal }
> {
  const { request, version } = order;
  if (!exactText.safeParse(request).success || !exactText.safeParse(version).success ||
      (warehouse !== null && !exactText.safeParse(warehouse).success) ||
      (batchNo !== undefined && !exactText.safeParse(batchNo).success)) return { state: "unavailable" };
  const result = await postOrder("review_pick", {
    request, version, warehouse, ...(batchNo === undefined ? {} : { batch_no: batchNo }),
  }, signal);
  if (result.state !== "response") return result;
  const parsed = pickResponse.safeParse(result.body);
  if (!parsed.success) return { state: "unavailable" };
  const proposal = parsed.data.message;
  if (!matchesOrder(proposal, order) || proposal.batch_no !== batchNo ||
      (warehouse === null ? proposal.state === "unpicked" : proposal.state !== "unpicked" || proposal.warehouse !== warehouse)) {
    return { state: "stale" };
  }
  return { state: "ready", proposal };
}

export async function reviewPickRecovery(order: OrderIdentity, signal: AbortSignal): Promise<
  Failure | { state: "ready"; proposal: PickRecovery }
> {
  const { request, version } = order;
  if (!exactText.safeParse(request).success || !exactText.safeParse(version).success) return { state: "unavailable" };
  const result = await postOrder("review_pick_recovery", { request, version }, signal);
  if (result.state !== "response") return result;
  const parsed = recoveryResponse.safeParse(result.body);
  if (!parsed.success) return { state: "unavailable" };
  if (!matchesOrder(parsed.data.message, order)) return { state: "stale" };
  return { state: "ready", proposal: parsed.data.message };
}

export async function confirmPickRecovery(proposal: PickRecovery, signal: AbortSignal): Promise<
  Failure | { state: "acknowledged" }
> {
  const parsed = recoveryProposal.safeParse(proposal);
  if (!parsed.success) return { state: "unavailable" };
  const { request, version, pick, pick_version, action, review_token } = parsed.data;
  const body = { request, version, pick, pick_version, action, review_token };
  const result = await postOrder("confirm_pick_recovery", body, signal);
  if (result.state !== "response") return result;
  const reply = recoveryAcknowledgement.safeParse(result.body);
  if (!reply.success) return { state: "unavailable" };
  const ack = reply.data.message;
  if (ack.request !== request || ack.version !== version || ack.action !== action) return { state: "stale" };
  return { state: "acknowledged" };
}

function confirmation(proposal: PickProposal, action: PickAction): Confirmation | null {
  const parsedProposal = pickProposal.safeParse(proposal);
  if (!parsedProposal.success || !pickAction.safeParse(action).success) return null;
  const { request, version, warehouse, review_token, state, batch_no } = parsedProposal.data;
  if (review_token === null || (action === "create" ? state !== "unpicked" : state !== "draft")) {
    return null;
  }
  return { request, version, warehouse, action, review_token, ...(batch_no === undefined ? {} : { batch_no }) };
}

export async function confirmPick(proposal: PickProposal, action: PickAction, signal: AbortSignal): Promise<
  Failure | { state: "acknowledged" }
> {
  const body = confirmation(proposal, action);
  if (!body) return { state: "unavailable" };
  const result = await postOrder("confirm_pick", body, signal);
  if (result.state !== "response") return result;
  const parsed = acknowledgement.safeParse(result.body);
  if (!parsed.success) return { state: "unavailable" };
  const ack = parsed.data.message;
  if (ack.request !== body.request || ack.version !== body.version || ack.action !== action) return { state: "stale" };
  return { state: "acknowledged" };
}

export async function confirmPickBatch(proposals: readonly PickProposal[], action: PickAction, signal: AbortSignal): Promise<
  Failure | { state: "acknowledged" }
> {
  const [first] = proposals;
  if (!first || proposals.length < 2 || proposals.length > AUTHORIZED_ORDER_PAGE_SIZE) return { state: "unavailable" };
  const selections: Confirmation[] = [];
  const requests = new Set<string>();
  for (const proposal of proposals) {
    const selection = confirmation(proposal, action);
    if (!selection || requests.has(selection.request) || proposal.company !== first.company) {
      return { state: "unavailable" };
    }
    selections.push(selection);
    requests.add(selection.request);
  }
  const result = await postOrder("confirm_pick", { selections }, signal);
  if (result.state !== "response") return result;
  const parsed = batchAcknowledgement.safeParse(result.body);
  if (!parsed.success) return { state: "unavailable" };
  const ack = parsed.data.message;
  if (ack.action !== action || ack.requests.length !== selections.length ||
      selections.some((selection, index) => ack.requests[index] !== selection.request)) return { state: "stale" };
  return { state: "acknowledged" };
}

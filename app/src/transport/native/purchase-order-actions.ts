import {
  captureClinicRequestContext,
  FRAPPE_CSRF_HEADER,
  frappeRequest,
} from "./frappe";
import { nativeCsrfToken } from "./session";

export interface PurchaseOrderDraftLine {
  line_id: string;
  item_code: string;
  qty: number;
  rate: number;
}

export interface PurchaseOrderDraft {
  purchase_order: string;
  modified: string;
  docstatus: 0;
  supplier: string;
  items: PurchaseOrderDraftLine[];
}

export interface PurchaseOrderDraftChanges {
  purchase_order: string;
  modified: string;
  items: Array<{ line_id: string; qty: number; rate: number }>;
}

export interface SubmittedPurchaseOrderDraft {
  purchase_order: string;
  modified: string;
  docstatus: 1;
}

export type PurchaseOrderActionsFailure =
  | "forbidden"
  | "conflict"
  | "validation"
  | "uncertain"
  | "unavailable"
  | "auth";

export class NativePurchaseOrderActionsError extends Error {
  readonly kind: PurchaseOrderActionsFailure;

  constructor(kind: PurchaseOrderActionsFailure) {
    super(kind);
    this.name = "NativePurchaseOrderActionsError";
    this.kind = kind;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function exactKeys(value: Record<string, unknown>, keys: string[]): boolean {
  return Object.keys(value).length === keys.length && keys.every((key) => Object.hasOwn(value, key));
}

function text(value: unknown): value is string {
  return typeof value === "string" && value.trim() !== "";
}

function parseDraft(value: unknown, expectedId: string): PurchaseOrderDraft {
  if (
    !isRecord(value) ||
    !exactKeys(value, ["purchase_order", "modified", "docstatus", "supplier", "items"]) ||
    value.purchase_order !== expectedId ||
    !text(value.modified) ||
    value.docstatus !== 0 ||
    !text(value.supplier) ||
    !Array.isArray(value.items)
  ) throw new NativePurchaseOrderActionsError("uncertain");

  const ids = new Set<string>();
  const items = value.items.map((line) => {
    if (
      !isRecord(line) ||
      !exactKeys(line, ["line_id", "item_code", "qty", "rate"]) ||
      !text(line.line_id) ||
      ids.has(line.line_id) ||
      !text(line.item_code) ||
      typeof line.qty !== "number" || !Number.isFinite(line.qty) ||
      typeof line.rate !== "number" || !Number.isFinite(line.rate)
    ) throw new NativePurchaseOrderActionsError("uncertain");
    ids.add(line.line_id);
    return { line_id: line.line_id, item_code: line.item_code, qty: line.qty, rate: line.rate };
  });
  return {
    purchase_order: value.purchase_order,
    modified: value.modified,
    docstatus: 0,
    supplier: value.supplier,
    items,
  };
}

function message(body: unknown): unknown {
  return isRecord(body) ? body.message : undefined;
}

function httpFailure(status: number, body: unknown): NativePurchaseOrderActionsError {
  if (status === 401) return new NativePurchaseOrderActionsError("auth");
  if (status === 403) return new NativePurchaseOrderActionsError("forbidden");
  if (status === 422) return new NativePurchaseOrderActionsError("validation");
  if (status === 409 && isRecord(body) && body.code === "STALE_VERSION")
    return new NativePurchaseOrderActionsError("conflict");
  return new NativePurchaseOrderActionsError("uncertain");
}

function begin(): { token: string; isCurrent: () => boolean } {
  const token = nativeCsrfToken();
  if (!token) throw new NativePurchaseOrderActionsError("auth");
  return { token, isCurrent: captureClinicRequestContext() };
}

async function send(
  endpoint: string,
  method: "GET" | "POST",
  token: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<{ response: Response; result: unknown }> {
  let response: Response;
  try {
    response = await frappeRequest(endpoint, {
      method,
      mode: "same-origin",
      redirect: "error",
      signal,
      headers: {
        ...(method === "POST" ? { "content-type": "application/json" } : {}),
        [FRAPPE_CSRF_HEADER]: token,
      },
      ...(method === "POST" ? {
        body: JSON.stringify(body),
      } : {}),
    });
  } catch {
    throw new NativePurchaseOrderActionsError("uncertain");
  }
  let result: unknown;
  try { result = await response.json(); } catch {
    throw new NativePurchaseOrderActionsError("uncertain");
  }
  return { response, result };
}

export async function readPurchaseOrderDraft(
  purchaseOrder: string,
  signal?: AbortSignal,
): Promise<PurchaseOrderDraft> {
  if (!text(purchaseOrder)) throw new NativePurchaseOrderActionsError("validation");
  const { token, isCurrent } = begin();
  if (!isCurrent()) throw new NativePurchaseOrderActionsError("unavailable");
  const { response, result } = await send(
    `clinic_ui.api.purchase_order_actions.form?purchase_order=${encodeURIComponent(purchaseOrder)}`,
    "GET",
    token,
    undefined,
    signal,
  );
  if (response.status !== 200) throw httpFailure(response.status, result);
  if (!isCurrent()) throw new NativePurchaseOrderActionsError("uncertain");
  return parseDraft(message(result), purchaseOrder);
}

export async function savePurchaseOrderDraftChanges(
  input: PurchaseOrderDraftChanges,
  signal?: AbortSignal,
): Promise<PurchaseOrderDraft> {
  if (!text(input.purchase_order) || !text(input.modified) || !Array.isArray(input.items))
    throw new NativePurchaseOrderActionsError("validation");
  const ids = new Set<string>();
  for (const item of input.items) {
    if (!text(item.line_id) || ids.has(item.line_id) ||
      typeof item.qty !== "number" || !Number.isFinite(item.qty) ||
      typeof item.rate !== "number" || !Number.isFinite(item.rate))
      throw new NativePurchaseOrderActionsError("validation");
    ids.add(item.line_id);
  }
  const { token, isCurrent } = begin();
  if (!isCurrent()) throw new NativePurchaseOrderActionsError("unavailable");
  const { response, result } = await send("clinic_ui.api.purchase_order_actions.save", "POST", token, {
    purchase_order: input.purchase_order,
    modified: input.modified,
    items: input.items.map(({ line_id, qty, rate }) => ({ line_id, qty, rate })),
  }, signal);
  if (response.status !== 200) throw httpFailure(response.status, result);
  if (!isCurrent()) throw new NativePurchaseOrderActionsError("uncertain");
  return parseDraft(message(result), input.purchase_order);
}

export async function submitExistingPurchaseOrderDraft(
  input: { purchase_order: string; modified: string },
  signal?: AbortSignal,
): Promise<SubmittedPurchaseOrderDraft> {
  if (!text(input.purchase_order) || !text(input.modified))
    throw new NativePurchaseOrderActionsError("validation");
  const { token, isCurrent } = begin();
  if (!isCurrent()) throw new NativePurchaseOrderActionsError("unavailable");
  const { response, result } = await send("clinic_ui.api.purchase_order_actions.submit", "POST", token, {
    purchase_order: input.purchase_order,
    modified: input.modified,
  }, signal);
  if (response.status !== 200) throw httpFailure(response.status, result);
  const receipt = message(result);
  if (!isCurrent() || !isRecord(receipt) ||
    !exactKeys(receipt, ["purchase_order", "modified", "docstatus"]) ||
    receipt.purchase_order !== input.purchase_order || !text(receipt.modified) || receipt.docstatus !== 1)
    throw new NativePurchaseOrderActionsError("uncertain");
  return { purchase_order: receipt.purchase_order, modified: receipt.modified, docstatus: 1 };
}

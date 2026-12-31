import { FRAPPE_CSRF_HEADER, frappeRequest, captureClinicRequestContext } from "./frappe";
import { readReceiptRejectionReason, type ReceiptRejectionReason } from "./receipt-rejection";
import { nativeCsrfToken } from "./session";

export interface PoReceiptBase {
  purchase_order: string;
  purchase_order_item: string;
  po_modified: string;
  company: string;
  supplier: string;
  item_code: string;
}

export interface PoReceiptInput extends PoReceiptBase {
  supplier_delivery_note: string;
  qty: number;
  warehouse: string;
}

export interface PoReceipt extends PoReceiptBase {
  supplier_delivery_note: string | null;
  name: string | null;
  modified: string | null;
  docstatus: 0 | 1;
  qty: number;
  warehouse: string;
  uom: string;
  can_submit: boolean;
}

export type ManualPoReceiptPreview = PoReceipt & {
  batch_mode: "manual";
  rate: number;
  currency: string;
};

export type PoReceiptPreview = ManualPoReceiptPreview | (PoReceipt & { batch_mode?: never });

export type PoReceiptDelivery = PoReceiptBase & { supplier_delivery_note: string };

export type PoReceiptSubmitInput = PoReceiptInput & { name: string; modified: string };

export class PoReceiptError extends Error {
  constructor(readonly kind: "denied" | "rejected" | "uncertain" | "unavailable",
    readonly reason?: ReceiptRejectionReason) {
    super(kind);
    this.name = "PoReceiptError";
  }
}

const BASE_KEYS = [
  "purchase_order",
  "purchase_order_item",
  "po_modified",
  "company",
  "supplier",
  "item_code",
] as const;

const RECEIPT_KEYS = [
  ...BASE_KEYS,
  "supplier_delivery_note",
  "name",
  "modified",
  "docstatus",
  "qty",
  "warehouse",
  "uom",
  "can_submit",
];

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function identity(value: string): boolean {
  return value.length > 0 && value.length <= 140 && value.trim() === value &&
    !/[\u0000-\u001f\u007f]/.test(value);
}

function isIdentity(value: unknown): value is string {
  return typeof value === "string" && identity(value);
}

function exactKeys(value: Record<string, unknown>, keys: readonly string[]): boolean {
  return Object.keys(value).length === keys.length &&
    keys.every((key) => Object.hasOwn(value, key));
}

function validBase(base: PoReceiptBase): boolean {
  return BASE_KEYS.every((key) => isIdentity(base[key]));
}

function validInput(input: PoReceiptInput): boolean {
  return validBase(input) &&
    isIdentity(input.supplier_delivery_note) &&
    isIdentity(input.warehouse) &&
    typeof input.qty === "number" && Number.isFinite(input.qty) && input.qty > 0;
}

function validSavedName(name: unknown): name is string {
  return isIdentity(name) && !name.startsWith("new-");
}

const CONFLICT_CODES: readonly unknown[] = ["STALE_VERSION", "OPERATION_CONFLICT"];

/**
 * Only the gateway's exact sanitized 409 body confirms a stale or conflicting
 * write: a top-level object with the single key `code` set to one of the two
 * write codes. Anything else is ambiguous.
 */
function confirmedConflictBody(value: unknown): boolean {
  return record(value) &&
    Object.keys(value).length === 1 &&
    Object.hasOwn(value, "code") &&
    CONFLICT_CODES.includes(value.code);
}

async function call(
  kind: "read" | "write",
  endpoint: "preview" | "save" | "status" | "submit",
  body: unknown,
  signal?: AbortSignal,
): Promise<unknown> {
  const isCurrent = captureClinicRequestContext();
  const token = nativeCsrfToken();
  const current = () => isCurrent() && token !== null && nativeCsrfToken() === token;
  if (!current()) throw new PoReceiptError("denied");
  const fallback: PoReceiptError["kind"] = kind === "write" ? "uncertain" : "unavailable";

  let response: Response;
  try {
    response = await frappeRequest(`clinic_ui.api.po_receipts.${endpoint}`, {
      method: "POST",
      mode: "same-origin",
      redirect: "error",
      signal,
      headers: {
        "content-type": "application/json",
        [FRAPPE_CSRF_HEADER]: token!,
      },
      body: JSON.stringify(body),
    });
  } catch {
    throw new PoReceiptError(fallback);
  }
  if (!current()) throw new PoReceiptError(fallback);
  if (response.status === 401 || response.status === 403) throw new PoReceiptError("denied");
  if (response.status === 417 && endpoint === "submit") {
    const reason = await readReceiptRejectionReason(response);
    if (!current()) throw new PoReceiptError(fallback);
    throw new PoReceiptError("rejected", reason);
  }
  if (response.status === 400 || response.status === 417 || response.status === 422)
    throw new PoReceiptError("rejected");
  if (response.status === 409) {
    let conflictBody: unknown;
    try {
      conflictBody = await response.json();
    } catch {
      throw new PoReceiptError(fallback);
    }
    if (!current()) throw new PoReceiptError(fallback);
    if (confirmedConflictBody(conflictBody)) throw new PoReceiptError("rejected");
    throw new PoReceiptError(fallback);
  }
  if (!response.ok) throw new PoReceiptError(fallback);

  let responseBody: unknown;
  try {
    responseBody = await response.json();
  } catch {
    throw new PoReceiptError(fallback);
  }
  if (!current()) throw new PoReceiptError(fallback);
  return record(responseBody) ? responseBody.message : undefined;
}

function receiptShape(value: unknown): PoReceipt | null {
  if (!record(value) || !exactKeys(value, RECEIPT_KEYS)) return null;
  const base = value as Record<string, unknown>;
  if (!BASE_KEYS.every((key) => isIdentity(base[key]))) return null;
  const supplierDeliveryNote = base.supplier_delivery_note;
  const name = base.name;
  const modified = base.modified;
  if (
    (supplierDeliveryNote !== null && !isIdentity(supplierDeliveryNote)) ||
    (name !== null && !validSavedName(name)) ||
    (modified !== null && !isIdentity(modified)) ||
    (base.docstatus !== 0 && base.docstatus !== 1) ||
    typeof base.qty !== "number" || !Number.isFinite(base.qty) || base.qty <= 0 ||
    !isIdentity(base.warehouse) ||
    !isIdentity(base.uom) ||
    typeof base.can_submit !== "boolean"
  ) return null;
  return {
    purchase_order: base.purchase_order as string,
    purchase_order_item: base.purchase_order_item as string,
    po_modified: base.po_modified as string,
    company: base.company as string,
    supplier: base.supplier as string,
    item_code: base.item_code as string,
    supplier_delivery_note: supplierDeliveryNote,
    name,
    modified,
    docstatus: base.docstatus,
    qty: base.qty,
    warehouse: base.warehouse,
    uom: base.uom,
    can_submit: base.can_submit,
  };
}

function previewShape(value: unknown): PoReceiptPreview | null {
  if (!record(value) || !Object.hasOwn(value, "batch_mode")) return receiptShape(value);
  const { batch_mode, rate, currency, ...fields } = value;
  if (batch_mode !== "manual" || typeof rate !== "number" || !Number.isFinite(rate) || rate <= 0 ||
      typeof currency !== "string" || !/^[A-Z]{3}$/.test(currency)) return null;
  const receipt = receiptShape(fields);
  return receipt ? { ...receipt, batch_mode, rate, currency } : null;
}

function sameBase(receipt: PoReceipt, base: PoReceiptBase): boolean {
  return BASE_KEYS.every((key) => receipt[key] === base[key]);
}

function sameDeliveryFields(receipt: PoReceipt, input: PoReceiptInput): boolean {
  return receipt.supplier_delivery_note === input.supplier_delivery_note &&
    receipt.qty === input.qty &&
    receipt.warehouse === input.warehouse;
}

/** Read the server-mapped remaining receipt quantity for one reviewed PO line. */
export async function previewPoReceipt(
  base: PoReceiptBase,
  signal?: AbortSignal,
): Promise<PoReceiptPreview> {
  if (!validBase(base)) throw new PoReceiptError("rejected");
  const message = await call("read", "preview", base, signal);
  const receipt = previewShape(message);
  if (
    !receipt ||
    !sameBase(receipt, base) ||
    receipt.supplier_delivery_note !== null ||
    receipt.name !== null ||
    receipt.modified !== null ||
    receipt.docstatus !== 0 ||
    receipt.can_submit !== false
  ) throw new PoReceiptError("unavailable");
  return receipt;
}

/** Save one previewed receipt once; an unknown outcome is uncertain and never retried. */
export async function savePoReceipt(
  input: PoReceiptInput,
  signal?: AbortSignal,
): Promise<PoReceipt> {
  if (!validInput(input)) throw new PoReceiptError("rejected");
  const body: PoReceiptInput = {
    purchase_order: input.purchase_order,
    purchase_order_item: input.purchase_order_item,
    po_modified: input.po_modified,
    company: input.company,
    supplier: input.supplier,
    item_code: input.item_code,
    supplier_delivery_note: input.supplier_delivery_note,
    qty: input.qty,
    warehouse: input.warehouse,
  };
  const message = await call("write", "save", body, signal);
  const receipt = receiptShape(message);
  if (
    !receipt ||
    !sameBase(receipt, input) ||
    !sameDeliveryFields(receipt, input) ||
    receipt.name === null ||
    receipt.modified === null ||
    receipt.docstatus !== 0
  ) throw new PoReceiptError("uncertain");
  return receipt;
}

/** Submit one saved receipt from its exact name and version; unknown outcome is uncertain. */
export async function submitPoReceipt(
  input: PoReceiptSubmitInput,
  signal?: AbortSignal,
): Promise<PoReceipt> {
  if (
    !validInput(input) ||
    !validSavedName(input.name) ||
    !isIdentity(input.modified)
  ) throw new PoReceiptError("rejected");
  const body: PoReceiptSubmitInput = {
    purchase_order: input.purchase_order,
    purchase_order_item: input.purchase_order_item,
    po_modified: input.po_modified,
    company: input.company,
    supplier: input.supplier,
    item_code: input.item_code,
    supplier_delivery_note: input.supplier_delivery_note,
    qty: input.qty,
    warehouse: input.warehouse,
    name: input.name,
    modified: input.modified,
  };
  const message = await call("write", "submit", body, signal);
  const receipt = receiptShape(message);
  if (
    !receipt ||
    !sameBase(receipt, input) ||
    !sameDeliveryFields(receipt, input) ||
    receipt.name !== input.name ||
    receipt.modified === null ||
    receipt.modified === input.modified ||
    receipt.docstatus !== 1 ||
    receipt.can_submit !== false
  ) throw new PoReceiptError("uncertain");
  return receipt;
}

/**
 * Read one receipt by exact delivery identity. The purchase-order version may
 * have moved on after submission; every other identity field stays exact.
 */
export async function readPoReceipt(
  query: PoReceiptDelivery,
  signal?: AbortSignal,
): Promise<PoReceipt | null> {
  if (!validBase(query) || !isIdentity(query.supplier_delivery_note))
    throw new PoReceiptError("rejected");
  const body: PoReceiptDelivery = {
    purchase_order: query.purchase_order,
    purchase_order_item: query.purchase_order_item,
    po_modified: query.po_modified,
    company: query.company,
    supplier: query.supplier,
    item_code: query.item_code,
    supplier_delivery_note: query.supplier_delivery_note,
  };
  const message = await call("read", "status", body, signal);
  if (message === null) return null;
  const receipt = receiptShape(message);
  if (
    !receipt ||
    receipt.purchase_order !== query.purchase_order ||
    receipt.purchase_order_item !== query.purchase_order_item ||
    receipt.company !== query.company ||
    receipt.supplier !== query.supplier ||
    receipt.item_code !== query.item_code ||
    receipt.supplier_delivery_note !== query.supplier_delivery_note ||
    receipt.name === null ||
    receipt.modified === null
  ) throw new PoReceiptError("unavailable");
  return receipt;
}

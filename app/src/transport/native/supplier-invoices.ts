import { FRAPPE_CSRF_HEADER, frappeRequest, captureClinicRequestContext } from "./frappe";
import { nativeCsrfToken } from "./session";

export interface SupplierInvoiceSource {
  receipt: string;
  receipt_modified: string;
}

export interface SupplierInvoiceInput extends SupplierInvoiceSource {
  receipt_item: string;
  company: string;
  supplier: string;
  item_code: string;
  currency: string;
  qty: number;
  rate: number;
  grand_total: number;
  bill_no: string;
  bill_date: string;
}

export interface SupplierInvoice extends Omit<SupplierInvoiceInput, "bill_no" | "bill_date"> {
  bill_no: string | null;
  bill_date: string | null;
  uom: string;
  name: string | null;
  modified: string | null;
  docstatus: 0 | 1;
}

export class SupplierInvoiceError extends Error {
  constructor(readonly kind: "denied" | "rejected" | "uncertain" | "unavailable") {
    super(kind);
    this.name = "SupplierInvoiceError";
  }
}

const SOURCE_KEYS = ["receipt", "receipt_modified"] as const;

const INPUT_KEYS = [
  ...SOURCE_KEYS,
  "receipt_item",
  "company",
  "supplier",
  "item_code",
  "currency",
  "qty",
  "rate",
  "grand_total",
  "bill_no",
  "bill_date",
] as const;

const INVOICE_KEYS = [
  ...INPUT_KEYS,
  "uom",
  "name",
  "modified",
  "docstatus",
] as const;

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

function isDate(value: unknown): value is string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(date.valueOf()) && date.toISOString().slice(0, 10) === value;
}

function positive(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}

function exactKeys(value: Record<string, unknown>, keys: readonly string[]): boolean {
  return Object.keys(value).length === keys.length &&
    keys.every((key) => Object.hasOwn(value, key));
}

function validSource(source: SupplierInvoiceSource): boolean {
  return SOURCE_KEYS.every((key) => isIdentity(source[key]));
}

function validInput(input: SupplierInvoiceInput): boolean {
  return validSource(input) &&
    isIdentity(input.receipt_item) &&
    isIdentity(input.company) &&
    isIdentity(input.supplier) &&
    isIdentity(input.item_code) &&
    isIdentity(input.currency) &&
    positive(input.qty) &&
    positive(input.rate) &&
    positive(input.grand_total) &&
    isIdentity(input.bill_no) &&
    isDate(input.bill_date);
}

function invoiceRequest(input: SupplierInvoiceInput): SupplierInvoiceInput {
  const body = {
    receipt: input.receipt,
    receipt_modified: input.receipt_modified,
    receipt_item: input.receipt_item,
    company: input.company,
    supplier: input.supplier,
    item_code: input.item_code,
    currency: input.currency,
    qty: input.qty,
    rate: input.rate,
    grand_total: input.grand_total,
    bill_no: input.bill_no,
    bill_date: input.bill_date,
  };
  if (!validInput(body)) throw new SupplierInvoiceError("rejected");
  return body;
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

export async function requestSupplierDocument(
  kind: "read" | "write",
  method: string,
  body: unknown,
  signal?: AbortSignal,
): Promise<unknown> {
  const isCurrent = captureClinicRequestContext();
  const token = nativeCsrfToken();
  const current = () => isCurrent() && token !== null && nativeCsrfToken() === token;
  if (!current()) throw new SupplierInvoiceError("denied");
  const fallback: SupplierInvoiceError["kind"] = kind === "write" ? "uncertain" : "unavailable";

  let response: Response;
  try {
    response = await frappeRequest(method, {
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
    throw new SupplierInvoiceError(fallback);
  }
  if (!current()) throw new SupplierInvoiceError(fallback);
  if (response.status === 401 || response.status === 403) throw new SupplierInvoiceError("denied");
  if (response.status === 400 || response.status === 417 || response.status === 422)
    throw new SupplierInvoiceError("rejected");
  if (response.status === 409) {
    let conflictBody: unknown;
    try {
      conflictBody = await response.json();
    } catch {
      throw new SupplierInvoiceError(fallback);
    }
    if (!current()) throw new SupplierInvoiceError(fallback);
    if (confirmedConflictBody(conflictBody)) throw new SupplierInvoiceError("rejected");
    throw new SupplierInvoiceError(fallback);
  }
  if (!response.ok) throw new SupplierInvoiceError(fallback);

  let responseBody: unknown;
  try {
    responseBody = await response.json();
  } catch {
    throw new SupplierInvoiceError(fallback);
  }
  if (!current()) throw new SupplierInvoiceError(fallback);
  return record(responseBody) ? responseBody.message : undefined;
}

function invoiceShape(raw: unknown): SupplierInvoice | null {
  if (!record(raw) || !exactKeys(raw, INVOICE_KEYS)) return null;
  if (
    !SOURCE_KEYS.every((key) => isIdentity(raw[key])) ||
    !isIdentity(raw.receipt_item) ||
    !isIdentity(raw.company) ||
    !isIdentity(raw.supplier) ||
    !isIdentity(raw.item_code) ||
    !isIdentity(raw.currency) ||
    !positive(raw.qty) ||
    !positive(raw.rate) ||
    !positive(raw.grand_total) ||
    (raw.bill_no !== null && !isIdentity(raw.bill_no)) ||
    (raw.bill_date !== null && !isDate(raw.bill_date)) ||
    !isIdentity(raw.uom) ||
    (raw.name !== null && !validSavedName(raw.name)) ||
    (raw.modified !== null && !isIdentity(raw.modified)) ||
    (raw.docstatus !== 0 && raw.docstatus !== 1)
  ) return null;
  return {
    receipt: raw.receipt as string,
    receipt_modified: raw.receipt_modified as string,
    receipt_item: raw.receipt_item,
    company: raw.company,
    supplier: raw.supplier,
    item_code: raw.item_code,
    currency: raw.currency,
    qty: raw.qty,
    rate: raw.rate,
    grand_total: raw.grand_total,
    bill_no: raw.bill_no,
    bill_date: raw.bill_date,
    uom: raw.uom,
    name: raw.name,
    modified: raw.modified,
    docstatus: raw.docstatus,
  };
}

function sameSource(invoice: SupplierInvoice, source: SupplierInvoiceSource): boolean {
  return SOURCE_KEYS.every((key) => invoice[key] === source[key]);
}

function sameInput(invoice: SupplierInvoice, input: SupplierInvoiceInput): boolean {
  return INPUT_KEYS.every((key) => invoice[key] === input[key]);
}

/** Read the server-mapped draft values for one submitted receipt source. */
export async function previewSupplierInvoice(
  source: SupplierInvoiceSource,
  signal?: AbortSignal,
): Promise<SupplierInvoice> {
  const body: SupplierInvoiceSource = {
    receipt: source.receipt,
    receipt_modified: source.receipt_modified,
  };
  if (!validSource(body)) throw new SupplierInvoiceError("rejected");
  const message = await requestSupplierDocument("read", "clinic_ui.api.supplier_invoices.preview", body, signal);
  const invoice = invoiceShape(message);
  if (
    !invoice ||
    !sameSource(invoice, body) ||
    invoice.bill_no !== null ||
    invoice.bill_date !== null ||
    invoice.name !== null ||
    invoice.modified !== null ||
    invoice.docstatus !== 0
  ) throw new SupplierInvoiceError("unavailable");
  return invoice;
}

/** Save one previewed supplier invoice once; an unknown outcome is uncertain and never retried. */
export async function saveSupplierInvoice(
  input: SupplierInvoiceInput,
): Promise<SupplierInvoice> {
  const body = invoiceRequest(input);
  const message = await requestSupplierDocument("write", "clinic_ui.api.supplier_invoices.save", body);
  const invoice = invoiceShape(message);
  if (
    !invoice ||
    !sameInput(invoice, body) ||
    invoice.name === null ||
    invoice.modified === null ||
    invoice.docstatus !== 0
  ) throw new SupplierInvoiceError("uncertain");
  return invoice;
}

/** Read one supplier invoice by exact request fields; an absent invoice is null. */
export async function readSupplierInvoice(
  input: SupplierInvoiceInput,
  signal?: AbortSignal,
): Promise<SupplierInvoice | null> {
  const body = invoiceRequest(input);
  const message = await requestSupplierDocument("read", "clinic_ui.api.supplier_invoices.status", body, signal);
  if (message === null) return null;
  const invoice = invoiceShape(message);
  if (
    !invoice ||
    !sameInput(invoice, body) ||
    invoice.name === null ||
    invoice.modified === null
  ) throw new SupplierInvoiceError("unavailable");
  return invoice;
}

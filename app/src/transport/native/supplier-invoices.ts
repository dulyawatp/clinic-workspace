import { z } from "zod";
import { FRAPPE_CSRF_HEADER, captureClinicRequestContext, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

export interface SupplierInvoiceSource {
  receipt: string;
  receipt_modified: string;
}

export class SupplierInvoiceError extends Error {
  constructor(readonly kind: "denied" | "rejected" | "uncertain" | "unavailable") {
    super(kind);
    this.name = "SupplierInvoiceError";
  }
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function identity(value: string): boolean {
  return value.length > 0 && value.length <= 140 && value.trim() === value &&
    !/[\u0000-\u001f\u007f]/.test(value);
}

const id = z.string().refine(identity);
const positive = z.number().finite().positive();
const sourceShape = z.strictObject({ receipt: id, receipt_modified: id });
const lineShape = z.strictObject({ receipt_item: id, item_code: id, uom: id, qty: positive, rate: positive });
export const supplierInvoiceItems = z.array(lineShape).min(2).refine(
  (items) => new Set(items.map((item) => item.receipt_item)).size === items.length,
);
const inputHeader = sourceShape.extend({
  company: id, supplier: id, currency: id, grand_total: positive, bill_no: id, bill_date: z.iso.date(),
});
const inputShape = z.union([
  inputHeader.extend(lineShape.omit({ uom: true }).shape),
  inputHeader.extend({ items: supplierInvoiceItems }),
]);
const invoiceHeader = inputHeader.extend({
  bill_no: id.nullable(),
  bill_date: z.iso.date().nullable(),
  name: id.refine((value) => !value.startsWith("new-")).nullable(),
  modified: id.nullable(),
  docstatus: z.union([z.literal(0), z.literal(1)]),
});
const invoiceShape = z.union([
  invoiceHeader.extend(lineShape.shape),
  invoiceHeader.extend({ items: supplierInvoiceItems }),
]);

export type SupplierInvoiceLine = z.infer<typeof lineShape>;
export type SupplierInvoiceInput = z.infer<typeof inputShape>;
export type SupplierInvoice = z.infer<typeof invoiceShape>;

export function sameSupplierInvoiceRows(a: SupplierInvoiceLine[], b: SupplierInvoiceLine[]) {
  return a.length === b.length && a.every((line, index) => {
    const other = b[index];
    return other && line.receipt_item === other.receipt_item && line.item_code === other.item_code &&
      line.uom === other.uom && line.qty === other.qty && line.rate === other.rate;
  });
}

function invoiceRequest(input: SupplierInvoiceInput): SupplierInvoiceInput {
  const body = inputShape.safeParse(input);
  if (!body.success) throw new SupplierInvoiceError("rejected");
  return body.data;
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

function sameSource(invoice: SupplierInvoice, source: SupplierInvoiceSource): boolean {
  return invoice.receipt === source.receipt && invoice.receipt_modified === source.receipt_modified;
}

export function matchesSupplierInvoiceInput(invoice: SupplierInvoice, input: SupplierInvoiceInput): boolean {
  return sameSource(invoice, input) &&
    invoice.company === input.company && invoice.supplier === input.supplier && invoice.currency === input.currency &&
    invoice.grand_total === input.grand_total && invoice.bill_no === input.bill_no && invoice.bill_date === input.bill_date &&
    ("items" in input
      ? "items" in invoice && sameSupplierInvoiceRows(invoice.items, input.items)
      : !("items" in invoice) && invoice.receipt_item === input.receipt_item && invoice.item_code === input.item_code &&
        invoice.qty === input.qty && invoice.rate === input.rate);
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
  if (!sourceShape.safeParse(body).success) throw new SupplierInvoiceError("rejected");
  const message = await requestSupplierDocument("read", "clinic_ui.api.supplier_invoices.preview", body, signal);
  const invoice = invoiceShape.safeParse(message).data;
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
  const invoice = invoiceShape.safeParse(message).data;
  if (
    !invoice ||
    !matchesSupplierInvoiceInput(invoice, body) ||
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
  const invoice = invoiceShape.safeParse(message).data;
  if (
    !invoice ||
    !matchesSupplierInvoiceInput(invoice, body) ||
    invoice.name === null ||
    invoice.modified === null
  ) throw new SupplierInvoiceError("unavailable");
  return invoice;
}

import { FRAPPE_CSRF_HEADER, frappeRequest, captureClinicRequestContext } from "./frappe";
import { nativeCsrfToken } from "./session";

export type NativeProcurementDocType =
  | "Purchase Receipt"
  | "Purchase Invoice"
  | "Payment Entry";

/** Public identity only; the ERPNext document stays in a module-private WeakMap. */
export interface NativeProcurementDraft {
  readonly doctype: NativeProcurementDocType;
  readonly docstatus: 0;
}

export interface PurchaseOrderReceiptSource {
  purchaseOrder: string;
  supplier: string;
  company?: string;
  modified?: string;
  items: readonly {
    lineId: string;
    itemCode: string;
    label?: string;
  }[];
}

export class NativeProcurementMappingError extends Error {
  constructor(readonly kind: "unavailable" | "denied" | "rejected") {
    super(kind);
    this.name = "NativeProcurementMappingError";
  }
}

const drafts = new WeakMap<
  NativeProcurementDraft,
  { document: Record<string, unknown>; isCurrent: () => boolean }
>();

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function identity(value: string): boolean {
  return value.length > 0 && value.length <= 140 && value.trim() === value &&
    !/[\u0000-\u001f\u007f]/.test(value);
}

function linkedRows(
  value: unknown,
  childField: string,
  parentField: string,
  parent: string,
  exactChild?: string,
): boolean {
  return Array.isArray(value) && value.length > 0 && value.every((row) =>
    record(row) &&
    row[parentField] === parent &&
    identity(typeof row[childField] === "string" ? row[childField] : "") &&
    (exactChild === undefined || row[childField] === exactChild)
  ) && (exactChild === undefined || value.length === 1);
}

function isTargetDocument(
  value: unknown,
  doctype: NativeProcurementDocType,
): value is Record<string, unknown> {
  return record(value) && value.doctype === doctype && value.docstatus === 0;
}

function remember(
  document: Record<string, unknown>,
  doctype: NativeProcurementDocType,
  isCurrent: () => boolean,
): NativeProcurementDraft {
  const draft = Object.freeze({ doctype, docstatus: 0 as const });
  drafts.set(draft, { document, isCurrent });
  return draft;
}

async function mapNativeDraft(
  method: string,
  body: Record<string, unknown>,
  doctype: NativeProcurementDocType,
  validate: (document: Record<string, unknown>) => boolean,
  signal?: AbortSignal,
): Promise<NativeProcurementDraft> {
  const isCurrent = captureClinicRequestContext();
  const token = nativeCsrfToken();
  const current = () => isCurrent() && token !== null && nativeCsrfToken() === token;
  if (!current()) throw new NativeProcurementMappingError("denied");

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
    throw new NativeProcurementMappingError("unavailable");
  }
  if (!current()) throw new NativeProcurementMappingError("unavailable");
  if (response.status === 401 || response.status === 403)
    throw new NativeProcurementMappingError("denied");
  if (response.status === 400 || response.status === 417 || response.status === 422)
    throw new NativeProcurementMappingError("rejected");
  if (!response.ok) throw new NativeProcurementMappingError("unavailable");

  let bodyValue: unknown;
  try {
    bodyValue = await response.json();
  } catch {
    throw new NativeProcurementMappingError("unavailable");
  }
  if (!current()) throw new NativeProcurementMappingError("unavailable");
  const message = record(bodyValue) ? bodyValue.message : undefined;
  if (!isTargetDocument(message, doctype) || !validate(message))
    throw new NativeProcurementMappingError("unavailable");
  return remember(message, doctype, current);
}

export function readNativeProcurementDraft(
  draft: NativeProcurementDraft,
): Readonly<Record<string, unknown>> {
  const entry = drafts.get(draft);
  if (!entry || !entry.isCurrent()) throw new NativeProcurementMappingError("unavailable");
  try {
    const snapshot = structuredClone(entry.document);
    if (!entry.isCurrent()) throw new NativeProcurementMappingError("unavailable");
    return snapshot;
  } catch {
    throw new NativeProcurementMappingError("unavailable");
  }
}

/** Read only the safe identity and line choices needed to map a native receipt. */
export async function readPurchaseOrderReceiptSource(
  purchaseOrder: string,
  signal?: AbortSignal,
): Promise<PurchaseOrderReceiptSource> {
  if (!identity(purchaseOrder))
    throw new NativeProcurementMappingError("rejected");

  const isCurrent = captureClinicRequestContext();
  const token = nativeCsrfToken();
  const current = () => isCurrent() && token !== null && nativeCsrfToken() === token;
  if (!current()) throw new NativeProcurementMappingError("denied");

  const params = new URLSearchParams({
    doctype: "Purchase Order",
    name: purchaseOrder,
  });
  let response: Response;
  try {
    response = await frappeRequest(`frappe.client.get?${params.toString()}`, {
      method: "GET",
      mode: "same-origin",
      redirect: "error",
      signal,
      headers: {
        accept: "application/json",
        [FRAPPE_CSRF_HEADER]: token!,
      },
    });
  } catch {
    throw new NativeProcurementMappingError("unavailable");
  }
  if (!current()) throw new NativeProcurementMappingError("unavailable");
  if (response.status === 401 || response.status === 403)
    throw new NativeProcurementMappingError("denied");
  if (!response.ok) throw new NativeProcurementMappingError("unavailable");

  let responseBody: unknown;
  try {
    responseBody = await response.json();
  } catch {
    throw new NativeProcurementMappingError("unavailable");
  }
  if (!current()) throw new NativeProcurementMappingError("unavailable");
  const document = record(responseBody) ? responseBody.message : undefined;
  const supplier = record(document) ? document.supplier : undefined;
  const company = record(document) ? document.company : undefined;
  const modified = record(document) ? document.modified : undefined;
  if (
    !record(document) ||
    document.doctype !== "Purchase Order" ||
    document.name !== purchaseOrder ||
    document.docstatus !== 1 ||
    typeof supplier !== "string" ||
    !identity(supplier) ||
    (company !== undefined && (typeof company !== "string" || !identity(company))) ||
    (modified !== undefined && (typeof modified !== "string" || !identity(modified))) ||
    !Array.isArray(document.items) ||
    document.items.length === 0
  ) {
    throw new NativeProcurementMappingError("unavailable");
  }

  const items: PurchaseOrderReceiptSource["items"][number][] = [];
  const lineIds = new Set<string>();
  for (const row of document.items) {
    if (
      !record(row) ||
      !identity(typeof row.name === "string" ? row.name : "") ||
      !identity(typeof row.item_code === "string" ? row.item_code : "") ||
      lineIds.has(row.name as string)
    ) {
      throw new NativeProcurementMappingError("unavailable");
    }
    lineIds.add(row.name as string);
    const item = {
      lineId: row.name as string,
      itemCode: row.item_code as string,
      ...(typeof row.item_name === "string" && identity(row.item_name)
        ? { label: row.item_name }
        : {}),
    };
    items.push(item);
  }
  if (!current()) throw new NativeProcurementMappingError("unavailable");
  return {
    purchaseOrder,
    supplier,
    ...(typeof company === "string" ? { company } : {}),
    ...(typeof modified === "string" ? { modified } : {}),
    items,
  };
}

export function mapPurchaseReceiptFromOrder(
  purchaseOrder: string,
  purchaseOrderItem: string,
  signal?: AbortSignal,
): Promise<NativeProcurementDraft> {
  if (!identity(purchaseOrder) || !identity(purchaseOrderItem))
    return Promise.reject(new NativeProcurementMappingError("rejected"));
  return mapNativeDraft(
    "erpnext.buying.doctype.purchase_order.purchase_order.make_purchase_receipt",
    { source_name: purchaseOrder, args: { filtered_children: [purchaseOrderItem] } },
    "Purchase Receipt",
    (document) => linkedRows(
      document.items, "purchase_order_item", "purchase_order", purchaseOrder, purchaseOrderItem,
    ),
    signal,
  );
}

export function mapPurchaseInvoiceFromReceipt(
  purchaseReceipt: string,
  signal?: AbortSignal,
): Promise<NativeProcurementDraft> {
  if (!identity(purchaseReceipt))
    return Promise.reject(new NativeProcurementMappingError("rejected"));
  return mapNativeDraft(
    "erpnext.stock.doctype.purchase_receipt.purchase_receipt.make_purchase_invoice",
    { source_name: purchaseReceipt },
    "Purchase Invoice",
    (document) => linkedRows(document.items, "pr_detail", "purchase_receipt", purchaseReceipt),
    signal,
  );
}

export function mapSupplierPaymentFromInvoice(
  purchaseInvoice: string,
  signal?: AbortSignal,
): Promise<NativeProcurementDraft> {
  if (!identity(purchaseInvoice))
    return Promise.reject(new NativeProcurementMappingError("rejected"));
  return mapNativeDraft(
    "erpnext.accounts.doctype.payment_entry.payment_entry.get_payment_entry",
    { dt: "Purchase Invoice", dn: purchaseInvoice },
    "Payment Entry",
    (document) =>
      document.payment_type === "Pay" &&
      document.party_type === "Supplier" &&
      Array.isArray(document.references) &&
      document.references.length === 1 &&
      record(document.references[0]) &&
      document.references[0].reference_doctype === "Purchase Invoice" &&
      document.references[0].reference_name === purchaseInvoice,
    signal,
  );
}

import {
  captureClinicRequestContext,
  frappeRequest,
  FRAPPE_CSRF_HEADER,
} from "./frappe";
import {
  readNativeProcurementDraft,
  type NativeProcurementDraft,
} from "./native-procurement-mapping";
import { readPurchasePermission } from "./purchase-permission";
import { nativeCsrfToken } from "./session";

export interface SaveNativePoReceiptDraftInput {
  quantity: number;
  warehouse: string;
  batch: string;
}

export interface SavedNativePoReceiptDraft {
  purchaseReceipt: string;
  modified: string;
  docstatus: 0;
}

export class NativePoReceiptDraftError extends Error {
  constructor(readonly kind: "denied" | "validation" | "rejected" | "uncertain") {
    super(kind);
    this.name = "NativePoReceiptDraftError";
  }
}

const dispatched = new WeakSet<NativeProcurementDraft>();

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function exactId(value: string): boolean {
  return value.length > 0 && value.length <= 140 && value.trim() === value &&
    !/[\u0000-\u001f\u007f]/.test(value);
}

function isEmpty(value: unknown): boolean {
  return value === undefined || value === null || value === "";
}

function validInput(input: SaveNativePoReceiptDraftInput): boolean {
  return Number.isFinite(input.quantity) && input.quantity > 0 &&
    exactId(input.warehouse) && exactId(input.batch);
}

function originalMappedReceipt(
  document: Readonly<Record<string, unknown>>,
): { row: Record<string, unknown>; purchaseOrder: string; purchaseOrderItem: string } | null {
  if (
    document.doctype !== "Purchase Receipt" ||
    document.docstatus !== 0 ||
    (document.name !== undefined && document.name !== null &&
      (typeof document.name !== "string" || !document.name.startsWith("new-"))) ||
    (document.is_return !== undefined && document.is_return !== null &&
      document.is_return !== false && document.is_return !== 0) ||
    !isEmpty(document.return_against) ||
    (document.is_subcontracted !== undefined && document.is_subcontracted !== null &&
      document.is_subcontracted !== false && document.is_subcontracted !== 0) ||
    (!isEmpty(document.supplied_items) &&
      (!Array.isArray(document.supplied_items) || document.supplied_items.length > 0)) ||
    !Array.isArray(document.items) ||
    document.items.length !== 1 ||
    !record(document.items[0])
  ) return null;

  const row = document.items[0];
  const purchaseOrder = row.purchase_order;
  const purchaseOrderItem = row.purchase_order_item;
  const itemCode = row.item_code;
  if (
    row.use_serial_batch_fields !== 1 ||
    !isEmpty(row.serial_and_batch_bundle) ||
    !isEmpty(row.serial_no) ||
    !isEmpty(row.serial_nos) ||
    typeof purchaseOrder !== "string" ||
    !exactId(purchaseOrder) ||
    typeof purchaseOrderItem !== "string" ||
    !exactId(purchaseOrderItem) ||
    typeof itemCode !== "string" ||
    !exactId(itemCode)
  ) return null;

  return {
    row,
    purchaseOrder,
    purchaseOrderItem,
  };
}

function savedResult(
  message: unknown,
  source: { purchaseOrder: string; purchaseOrderItem: string },
  input: SaveNativePoReceiptDraftInput,
): SavedNativePoReceiptDraft | null {
  const name = record(message) ? message.name : undefined;
  const modified = record(message) ? message.modified : undefined;
  if (
    !record(message) ||
    message.doctype !== "Purchase Receipt" ||
    typeof name !== "string" ||
    !exactId(name) ||
    name.startsWith("new-") ||
    typeof modified !== "string" ||
    !exactId(modified) ||
    message.docstatus !== 0 ||
    !Array.isArray(message.items) ||
    message.items.length !== 1 ||
    !record(message.items[0])
  ) return null;

  const row = message.items[0];
  if (
    row.purchase_order !== source.purchaseOrder ||
    row.purchase_order_item !== source.purchaseOrderItem ||
    row.qty !== input.quantity ||
    row.warehouse !== input.warehouse ||
    row.batch_no !== input.batch
  ) return null;

  return {
    purchaseReceipt: name,
    modified,
    docstatus: 0,
  };
}

/**
 * Saves one reviewed, ERPNext-mapped Purchase Receipt as an unposted native
 * draft. ERPNext owns document validation and save effects; this transport
 * sends the mapped document once and never submits or retries it.
 */
export async function saveNativePoReceiptDraft(
  draft: NativeProcurementDraft,
  input: SaveNativePoReceiptDraftInput,
  signal?: AbortSignal,
): Promise<SavedNativePoReceiptDraft> {
  const reviewed = Object.freeze({
    quantity: input.quantity,
    warehouse: input.warehouse,
    batch: input.batch,
  });
  if (!validInput(reviewed))
    throw new NativePoReceiptDraftError("validation");
  if (dispatched.has(draft))
    throw new NativePoReceiptDraftError("uncertain");

  const isCurrent = captureClinicRequestContext();
  const token = nativeCsrfToken();
  if (token === null) throw new NativePoReceiptDraftError("denied");
  const current = () => isCurrent() && nativeCsrfToken() === token;
  if (!current()) throw new NativePoReceiptDraftError("denied");

  let sourceDocument: Readonly<Record<string, unknown>>;
  try {
    sourceDocument = readNativeProcurementDraft(draft);
  } catch {
    throw new NativePoReceiptDraftError("denied");
  }
  const source = originalMappedReceipt(sourceDocument);
  if (!source) throw new NativePoReceiptDraftError("validation");

  const permitted = await readPurchasePermission(
    "Purchase Receipt", "create", undefined, signal,
  );
  if (!current()) throw new NativePoReceiptDraftError("denied");
  if (permitted !== true) throw new NativePoReceiptDraftError("denied");

  // Re-read through the mapper's captured-context guard after the async ACL call.
  try {
    readNativeProcurementDraft(draft);
  } catch {
    throw new NativePoReceiptDraftError("denied");
  }
  if (dispatched.has(draft)) throw new NativePoReceiptDraftError("uncertain");

  const doc = {
    ...sourceDocument,
    items: [{
      ...source.row,
      qty: reviewed.quantity,
      warehouse: reviewed.warehouse,
      batch_no: reviewed.batch,
    }],
  };
  dispatched.add(draft);

  let response: Response;
  try {
    response = await frappeRequest("frappe.client.save", {
      method: "POST",
      mode: "same-origin",
      redirect: "error",
      signal,
      headers: {
        "content-type": "application/json",
        [FRAPPE_CSRF_HEADER]: token,
      },
      body: JSON.stringify({ doc }),
    });
  } catch {
    throw new NativePoReceiptDraftError("uncertain");
  }
  if (!current()) throw new NativePoReceiptDraftError("uncertain");
  if (response.status === 401 || response.status === 403)
    throw new NativePoReceiptDraftError("denied");
  if (response.status === 400 || response.status === 417 || response.status === 422)
    throw new NativePoReceiptDraftError("rejected");
  if (!response.ok) throw new NativePoReceiptDraftError("uncertain");

  let responseBody: unknown;
  try {
    responseBody = await response.json();
  } catch {
    throw new NativePoReceiptDraftError("uncertain");
  }
  if (!current()) throw new NativePoReceiptDraftError("uncertain");
  const message = record(responseBody) ? responseBody.message : undefined;
  const result = savedResult(message, source, reviewed);
  if (!result) throw new NativePoReceiptDraftError("uncertain");
  return result;
}

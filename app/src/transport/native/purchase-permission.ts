import { captureClinicRequestContext, frappeRequest } from "./frappe";

export type PurchasePermissionDocType =
  | "Purchase Order"
  | "Purchase Receipt"
  | "Stock Entry"
  | "Purchase Invoice"
  | "Payment Entry";

export type PurchasePermissionAction = "read" | "create" | "write" | "submit";

export async function readPurchasePermission(
  doctype: PurchasePermissionDocType,
  action: PurchasePermissionAction,
  docname?: string,
  signal?: AbortSignal,
): Promise<boolean> {
  const isCurrent = captureClinicRequestContext();
  const params = new URLSearchParams({
    doctype,
    docname: docname ?? "",
    perm_type: action,
  });

  try {
    const response = await frappeRequest(
      `frappe.client.has_permission?${params.toString()}`,
      { mode: "same-origin", redirect: "error", signal },
    );
    if (!response.ok || !isCurrent()) return false;

    const body: unknown = await response.json();
    if (!isCurrent() || !body || typeof body !== "object") return false;
    const message = (body as { message?: unknown }).message;
    if (!message || typeof message !== "object") return false;
    return (message as { has_permission?: unknown }).has_permission === true;
  } catch {
    return false;
  }
}

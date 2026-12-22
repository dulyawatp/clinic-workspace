import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const text = z.string().max(1024).refine((value) =>
  Boolean(value.trim()) && value !== "XXXXXXXX" && !/[\u0000-\u001f\u007f]/.test(value));
const currencyCode = z.string().regex(/^[A-Z]{3}$/);
const optionalText = (value: unknown): string | undefined =>
  text.safeParse(value).success ? value as string : undefined;
const isAbortError = (error: unknown): boolean =>
  typeof error === "object" && error !== null && "name" in error && error.name === "AbortError";
const invoice = z.object({
  name: text, customer: text, customer_name: z.unknown().optional(),
  posting_date: text, currency: currencyCode, grand_total: z.number().finite(),
  outstanding_amount: z.number().finite().positive(), docstatus: z.literal(1),
});
const exactInvoice = invoice.extend({ is_return: z.literal(0), status: text });
const fields = ["name", "customer", "customer_name", "posting_date", "currency", "grand_total", "outstanding_amount", "docstatus"];
const payableFilters = () => [["docstatus", "=", 1], ["outstanding_amount", ">", 0]];
const payableStatuses = new Set([
  "Submitted", "Unpaid", "Overdue", "Partly Paid",
  "Unpaid and Discounted", "Overdue and Discounted", "Partly Paid and Discounted",
]);
export const isPayableInvoiceStatus = (status: string): boolean => payableStatuses.has(status);

export type NativePayableInvoice = {
  id: string; customer: string; customerName?: string; postingDate: string;
  currency: string; total: number; outstanding: number;
};

export const PAYABLE_INVOICE_PAGE_SIZE = 25;
const invoicePage = z.object({ data: z.array(invoice).max(PAYABLE_INVOICE_PAGE_SIZE + 1) });
const invoiceSearch = z.object({ message: invoicePage.extend({ customerNameSearch: z.boolean() }) });

export class PayableInvoiceReadError extends Error {
  constructor(public kind: "permission" | "unavailable") {
    super(kind);
  }
}

export async function getNativePayableInvoice(
  { id, currency }: Pick<NativePayableInvoice, "id" | "currency">,
  signal?: AbortSignal,
): Promise<NativePayableInvoice | null> {
  if (!text.safeParse(id).success || id.length > 256 || id.trim() !== id ||
    id === "." || id === ".." || /[/\\%]/.test(id) || !currencyCode.safeParse(currency).success) {
    throw new PayableInvoiceReadError("unavailable");
  }
  const params = new URLSearchParams({
    fields: JSON.stringify([...fields, "is_return", "status"]),
    filters: JSON.stringify([...payableFilters(), ["currency", "=", currency], ["name", "=", id], ["is_return", "=", 0]]),
    limit_start: "0", limit_page_length: "2",
  });
  const parsed = z.object({ data: z.array(exactInvoice).max(1) }).safeParse(await readInvoiceRows(params, signal));
  if (!parsed.success) throw new PayableInvoiceReadError("unavailable");
  const row = parsed.data.data[0];
  if (!row) return null;
  if (row.name !== id || row.currency !== currency || !isPayableInvoiceStatus(row.status)) {
    throw new PayableInvoiceReadError("unavailable");
  }
  return toPayableInvoice(row);
}

export async function listNativePayableInvoices(
  { currency, search, offset = 0 }: { currency?: string; search?: string; offset?: number },
  signal?: AbortSignal,
): Promise<{ rows: NativePayableInvoice[]; hasMore: boolean; customerNameSearch?: boolean }> {
  if (!Number.isSafeInteger(offset) || offset < 0 ||
      (currency !== undefined && !currencyCode.safeParse(currency).success) ||
      (search !== undefined && (typeof search !== "string" || search.length > 1024))) {
    throw new PayableInvoiceReadError("unavailable");
  }
  const term = search?.trim();
  let page: (z.infer<typeof invoicePage> & { customerNameSearch?: boolean }) | undefined;
  if (term) {
    const token = nativeCsrfToken();
    if (!token) throw new PayableInvoiceReadError("unavailable");
    const body = await readInvoiceResponse(() => frappeRequest("clinic_ui.api.payable_invoice.search", {
      method: "POST", signal,
      headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: token },
      body: JSON.stringify({ search: term, offset, currency }),
    }), signal);
    page = invoiceSearch.safeParse(body).data?.message;
  } else {
    const filters = payableFilters();
    if (currency !== undefined) filters.push(["currency", "=", currency]);
    const params = new URLSearchParams({
      fields: JSON.stringify(fields),
      filters: JSON.stringify(filters), order_by: "posting_date desc, name desc",
      limit_start: String(offset), limit_page_length: String(PAYABLE_INVOICE_PAGE_SIZE + 1),
    });
    page = invoicePage.safeParse(await readInvoiceRows(params, signal)).data;
  }
  if (!page || (currency !== undefined && page.data.some((row) => row.currency !== currency))) {
    throw new PayableInvoiceReadError("unavailable");
  }
  return {
    hasMore: page.data.length > PAYABLE_INVOICE_PAGE_SIZE,
    rows: page.data.slice(0, PAYABLE_INVOICE_PAGE_SIZE).map(toPayableInvoice),
    ...(page.customerNameSearch === undefined ? {} : { customerNameSearch: page.customerNameSearch }),
  };
}

function toPayableInvoice(row: z.infer<typeof invoice>): NativePayableInvoice {
  const customerName = optionalText(row.customer_name);
  return {
    id: row.name, customer: row.customer, ...(customerName ? { customerName } : {}),
    postingDate: row.posting_date, currency: row.currency, total: row.grand_total,
    outstanding: row.outstanding_amount,
  };
}

function readInvoiceRows(params: URLSearchParams, signal?: AbortSignal): Promise<unknown> {
  return readInvoiceResponse(() => fetch(`/api/resource/Sales%20Invoice?${params}`, {
    credentials: "same-origin", cache: "no-store", redirect: "error", signal,
  }), signal);
}

async function readInvoiceResponse(request: () => Promise<Response>, signal?: AbortSignal): Promise<unknown> {
  let response: Response;
  try {
    response = await request();
  } catch (error) {
    if (signal?.aborted || isAbortError(error)) throw error;
    throw new PayableInvoiceReadError("unavailable");
  }
  if (response.status === 401 || response.status === 403) throw new PayableInvoiceReadError("permission");
  if (!response.ok) throw new PayableInvoiceReadError("unavailable");
  try {
    return await response.json();
  } catch (error) {
    if (signal?.aborted || isAbortError(error)) throw error;
    throw new PayableInvoiceReadError("unavailable");
  }
}

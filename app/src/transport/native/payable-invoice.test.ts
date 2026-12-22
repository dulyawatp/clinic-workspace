import { afterEach, describe, expect, it, vi } from "vitest";
import { setClinicRequestContext } from "./frappe";
import { getNativePayableInvoice, listNativePayableInvoices, PAYABLE_INVOICE_PAGE_SIZE, PayableInvoiceReadError } from "./payable-invoice";
import { clearNativeCsrfToken, fetchNativeSession } from "./session";

const invoice = (changes: Record<string, unknown> = {}) => ({
  name: "SINV-001", customer: "CUST-1", customer_name: "Billing party",
  posting_date: "2026-01-01", currency: "THB", grand_total: 120,
  outstanding_amount: 50, docstatus: 1, patient: "PAT-1", patient_name: "Patient One",
  ...changes,
});

function respond(data: unknown, status = 200) {
  const mock = vi.fn().mockResolvedValue(new Response(JSON.stringify(data), { status }));
  vi.stubGlobal("fetch", mock);
  return mock;
}

async function bootstrapSearch() {
  respond({ message: {
    mode: "live", sessionEpoch: "search-epoch", csrfToken: "search-csrf",
    user: { id: "native|cas", displayName: "Cashier", roles: ["CAS"] }, capabilities: {},
  } });
  await fetchNativeSession();
  setClinicRequestContext({ workspace: "CAS", sessionEpoch: "search-epoch" });
}

afterEach(() => {
  vi.unstubAllGlobals();
  clearNativeCsrfToken();
  setClinicRequestContext(undefined);
});

describe("getNativePayableInvoice", () => {
  it("requests only the exact posted non-return invoice in its confirmed currency", async () => {
    const mock = respond({ data: [invoice({ is_return: 0, status: "Unpaid", currency: "USD" })] });
    await expect(getNativePayableInvoice({ id: "SINV-001", currency: "USD" })).resolves.toEqual({
      id: "SINV-001", customer: "CUST-1", customerName: "Billing party", postingDate: "2026-01-01",
      currency: "USD", total: 120, outstanding: 50,
    });
    const params = new URL(mock.mock.calls[0]![0], "http://localhost").searchParams;
    expect(JSON.parse(params.get("filters")!)).toEqual([
      ["docstatus", "=", 1], ["outstanding_amount", ">", 0],
      ["currency", "=", "USD"], ["name", "=", "SINV-001"], ["is_return", "=", 0],
    ]);
    expect(JSON.parse(params.get("fields")!)).toContain("is_return");
    expect(params.has("or_filters")).toBe(false);
    expect(params.get("limit_page_length")).toBe("2");
    expect(mock).toHaveBeenCalledTimes(1);
  });

  it.each([
    { name: "SINV-001-SUFFIX" }, { currency: "EUR" }, { is_return: 1 },
    { is_return: undefined }, { status: "Paid" }, { docstatus: 0 }, { outstanding_amount: 0 },
  ])("rejects mismatched or non-payable rows: %o", async (change) => {
    respond({ data: [invoice({ is_return: 0, status: "Unpaid", ...change })] });
    await expect(getNativePayableInvoice({ id: "SINV-001", currency: "THB" }))
      .rejects.toMatchObject({ kind: "unavailable" });
  });

  it("rejects ambiguous results even when both rows match", async () => {
    const candidate = invoice({ is_return: 0, status: "Unpaid" });
    respond({ data: [candidate, candidate] });
    await expect(getNativePayableInvoice({ id: "SINV-001", currency: "THB" }))
      .rejects.toMatchObject({ kind: "unavailable" });
  });

  it("returns no invoice for an empty exact lookup", async () => {
    respond({ data: [] });
    await expect(getNativePayableInvoice({ id: "SINV-001", currency: "THB" })).resolves.toBeNull();
  });

  it("preserves permission denial without retry", async () => {
    const mock = respond({}, 403);
    await expect(getNativePayableInvoice({ id: "SINV-001", currency: "THB" }))
      .rejects.toMatchObject({ kind: "permission" });
    expect(mock).toHaveBeenCalledTimes(1);
  });
});

describe("listNativePayableInvoices", () => {
  it("requests no patient fields and does not leak unexpected patient data", async () => {
    const mock = respond({ data: [
      invoice(),
      invoice({ name: "SINV-002", patient: "PAT-2", patient_name: "Patient Two" }),
      invoice({ name: "SINV-003", currency: "USD", patient: null, patient_name: "Unlinked" }),
      invoice({ name: "SINV-004", patient: "", patient_name: "" }),
    ] });
    const signal = new AbortController().signal;
    const result = await listNativePayableInvoices({ search: "  ", offset: 25 }, signal);
    expect(result.rows).toEqual([
      { id: "SINV-001", customer: "CUST-1", customerName: "Billing party", postingDate: "2026-01-01", currency: "THB", total: 120, outstanding: 50 },
      { id: "SINV-002", customer: "CUST-1", customerName: "Billing party", postingDate: "2026-01-01", currency: "THB", total: 120, outstanding: 50 },
      { id: "SINV-003", customer: "CUST-1", customerName: "Billing party", postingDate: "2026-01-01", currency: "USD", total: 120, outstanding: 50 },
      { id: "SINV-004", customer: "CUST-1", customerName: "Billing party", postingDate: "2026-01-01", currency: "THB", total: 120, outstanding: 50 },
    ]);
    expect(result.hasMore).toBe(false);
    const [url, options] = mock.mock.calls[0]!;
    const parsed = new URL(url, "http://localhost");
    expect(parsed.pathname).toBe("/api/resource/Sales%20Invoice");
    expect(JSON.parse(parsed.searchParams.get("fields")!)).toEqual(["name", "customer", "customer_name", "posting_date", "currency", "grand_total", "outstanding_amount", "docstatus"]);
    expect(JSON.parse(parsed.searchParams.get("filters")!)).toEqual([["docstatus", "=", 1], ["outstanding_amount", ">", 0]]);
    expect(parsed.searchParams.has("or_filters")).toBe(false);
    expect(parsed.searchParams.get("order_by")).toBe("posting_date desc, name desc");
    expect(parsed.searchParams.get("limit_start")).toBe("25");
    expect(parsed.searchParams.get("limit_page_length")).toBe("26");
    expect(options).toEqual({ credentials: "same-origin", cache: "no-store", redirect: "error", signal });
  });

  it("posts trimmed literal search text with scoped CSRF and returns a bounded page", async () => {
    await bootstrapSearch();
    const mock = respond({ message: {
      data: Array.from({ length: 26 }, (_, i) => invoice({ name: `SINV-${i}` })),
      customerNameSearch: true,
    } });
    const signal = new AbortController().signal;
    const result = await listNativePayableInvoices({ currency: "THB", search: "  50%_A\\  ", offset: 25 }, signal);
    expect(result).toMatchObject({ hasMore: true, customerNameSearch: true });
    expect(result.rows).toHaveLength(25);
    expect(result.rows[0]).toMatchObject({ id: "SINV-0", customerName: "Billing party" });
    expect(mock).toHaveBeenCalledExactlyOnceWith("/api/method/clinic_ui.api.payable_invoice.search", {
      method: "POST", signal, credentials: "same-origin", cache: "no-store", mode: "same-origin", redirect: "error",
      headers: {
        accept: "application/json", "content-type": "application/json",
        "X-Frappe-CSRF-Token": "search-csrf", "X-Clinic-Workspace": "CAS", "X-Clinic-Session-Epoch": "search-epoch",
      },
      body: JSON.stringify({ search: "50%_A\\", offset: 25, currency: "THB" }),
    });
  });

  it("returns explicit ID-only search policy and omits unspecified currency", async () => {
    await bootstrapSearch();
    const mock = respond({ message: { data: [], customerNameSearch: false } });
    await expect(listNativePayableInvoices({ search: "SINV" }))
      .resolves.toEqual({ rows: [], hasMore: false, customerNameSearch: false });
    expect(JSON.parse(mock.mock.calls[0]![1].body)).toEqual({ search: "SINV", offset: 0 });
  });

  it.each([[401, "permission"], [403, "permission"], [500, "unavailable"]])(
    "maps search status %i to %s without retry or fallback", async (status, kind) => {
      await bootstrapSearch();
      const mock = respond({}, status);
      await expect(listNativePayableInvoices({ search: "SINV" })).rejects.toMatchObject({ kind });
      expect(mock).toHaveBeenCalledTimes(1);
    },
  );

  it.each([
    { data: [] }, { data: [], customerNameSearch: "false" },
    { data: [invoice({ currency: "USD" })], customerNameSearch: false },
    { data: Array.from({ length: 27 }, () => invoice()), customerNameSearch: true },
  ])("rejects invalid search result data or policy (%#)", async (message) => {
    await bootstrapSearch();
    respond({ message });
    await expect(listNativePayableInvoices({ currency: "THB", search: "SINV" }))
      .rejects.toMatchObject({ kind: "unavailable" });
  });

  it("does not send a search POST without a CSRF token", async () => {
    const mock = respond({});
    await expect(listNativePayableInvoices({ search: "SINV" })).rejects.toMatchObject({ kind: "unavailable" });
    expect(mock).not.toHaveBeenCalled();
  });

  it("filters currency and returns bounded page with hasMore", async () => {
    const mock = respond({ data: Array.from({ length: 26 }, (_, i) => invoice({ name: `SINV-${i}` })) });
    const result = await listNativePayableInvoices({ currency: "THB" });
    expect(PAYABLE_INVOICE_PAGE_SIZE).toBe(25);
    expect(result.rows).toHaveLength(PAYABLE_INVOICE_PAGE_SIZE);
    expect(result.hasMore).toBe(true);
    const params = new URL(mock.mock.calls[0]![0], "http://localhost").searchParams;
    expect(JSON.parse(params.get("filters")!)).toContainEqual(["currency", "=", "THB"]);
    expect(params.has("or_filters")).toBe(false);
  });

  it.each([
    { docstatus: 0 }, { outstanding_amount: 0 }, { outstanding_amount: "50" },
    { grand_total: null }, { name: "" }, { customer: " " }, { posting_date: "" }, { currency: "" },
  ])("fails closed for invalid candidate %o", async (changes) => {
    respond({ data: [invoice(changes)] });
    await expect(listNativePayableInvoices({})).rejects.toMatchObject({ kind: "unavailable" });
  });

  it("rejects mismatched currency and malformed envelopes", async () => {
    respond({ data: [invoice({ currency: "USD" })] });
    await expect(listNativePayableInvoices({ currency: "THB" })).rejects.toMatchObject({ kind: "unavailable" });
    respond({ message: [] });
    await expect(listNativePayableInvoices({})).rejects.toMatchObject({ kind: "unavailable" });
  });

  it.each(["thb", "EURO", "12$", "฿TH", "US "])("rejects malformed invoice currency %s", async (currency) => {
    respond({ data: [invoice({ currency })] });
    await expect(listNativePayableInvoices({})).rejects.toMatchObject({ kind: "unavailable" });
  });

  it.each(["thb", "EURO", "12$", "฿TH", "US "])("rejects malformed currency filter %s before fetch", async (currency) => {
    const mock = respond({ data: [] });
    await expect(listNativePayableInvoices({ currency })).rejects.toMatchObject({ kind: "unavailable" });
    expect(mock).not.toHaveBeenCalled();
  });

  it.each([401, 403])("reports denied status %i without retry", async (status) => {
    const mock = respond({}, status);
    const error = await listNativePayableInvoices({}).catch((err: unknown) => err);
    expect(error).toBeInstanceOf(PayableInvoiceReadError);
    expect(error).toMatchObject({ kind: "permission" });
    expect(mock).toHaveBeenCalledTimes(1);
  });

  it("rejects invalid offsets without fetching", async () => {
    const mock = respond({ data: [] });
    await expect(listNativePayableInvoices({ offset: -1 })).rejects.toThrow();
    expect(mock).not.toHaveBeenCalled();
  });

  it("preserves abort errors", async () => {
    const controller = new AbortController();
    const error = new DOMException("Aborted", "AbortError");
    vi.stubGlobal("fetch", vi.fn().mockImplementation(() => {
      controller.abort();
      return Promise.reject(error);
    }));
    await expect(listNativePayableInvoices({}, controller.signal)).rejects.toBe(error);
  });

  it("preserves abort errors while reading response body", async () => {
    const error = new DOMException("Aborted", "AbortError");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, status: 200, json: () => Promise.reject(error) }));
    await expect(listNativePayableInvoices({})).rejects.toBe(error);
  });
});

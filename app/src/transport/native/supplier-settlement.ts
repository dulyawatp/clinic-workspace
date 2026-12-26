import { z } from "zod";
import { requestSupplierDocument, SupplierInvoiceError, supplierInvoiceItems } from "./supplier-invoices";

const text = z.string().min(1);
const number = z.number().finite();
const invoiceKey = z.object({ invoice: text });
const submitInput = invoiceKey.extend({ modified: text });
const paymentInput = submitInput.extend({
  outstanding: number,
  method: text,
  account: text,
  amount: number,
  date: z.iso.date(),
  reference: z.string(),
});
const billHeader = submitInput.extend({
  docstatus: z.union([z.literal(0), z.literal(1)]),
  company: text,
  supplier: text,
  bill_no: text,
  bill_date: z.iso.date(),
  receipt: text,
  grand_total: number.positive(),
  currency: text,
  outstanding: number.nullable(),
  can_submit: z.boolean(),
  can_pay: z.boolean(),
}).strict();
const billShape = z.union([
  billHeader.extend({ receipt_item: text, item_code: text, uom: text, qty: number.positive(), rate: number.positive() }),
  billHeader.extend({ items: z.lazy(() => supplierInvoiceItems) }),
]).refine((bill) => (bill.docstatus === 0) === (bill.outstanding === null));
const methodShape = z.object({ method: text, account: text }).strict();
const methodsShape = z.array(methodShape);
const paymentShape = paymentInput.extend({ payment: text }).strict();

export type SupplierBill = z.infer<typeof billShape>;
export type SupplierMethod = z.infer<typeof methodShape>;
export type SupplierPaymentInput = z.infer<typeof paymentInput>;
export type SupplierPayment = z.infer<typeof paymentShape>;

export class SupplierSettlementError extends Error {
  constructor(readonly kind: SupplierInvoiceError["kind"]) {
    super(kind);
    this.name = "SupplierSettlementError";
  }
}

function parse<T>(schema: z.ZodType<T>, value: unknown, kind: SupplierSettlementError["kind"]): T {
  const result = schema.safeParse(value);
  if (!result.success) throw new SupplierSettlementError(kind);
  return result.data;
}

async function call(
  endpoint: "detail" | "submit_invoice" | "methods" | "pay" | "payment_status",
  body: unknown,
  signal?: AbortSignal,
): Promise<unknown> {
  const kind = endpoint === "submit_invoice" || endpoint === "pay" ? "write" : "read";
  try {
    return await requestSupplierDocument(kind, `clinic_ui.api.supplier_settlement.${endpoint}`, body, signal);
  } catch (error) {
    if (error instanceof SupplierInvoiceError) throw new SupplierSettlementError(error.kind);
    throw error;
  }
}

export async function readSupplierInvoiceDetail(
  input: { invoice: string },
  signal?: AbortSignal,
): Promise<SupplierBill> {
  const body = parse(invoiceKey, input, "rejected");
  const bill = parse(billShape, await call("detail", body, signal), "unavailable");
  if (bill.invoice !== body.invoice) throw new SupplierSettlementError("unavailable");
  return bill;
}

export async function submitSupplierInvoice(
  input: { invoice: string; modified: string },
): Promise<SupplierBill> {
  const body = parse(submitInput, input, "rejected");
  const bill = parse(billShape, await call("submit_invoice", body), "uncertain");
  if (bill.invoice !== body.invoice || bill.modified === body.modified || bill.docstatus !== 1)
    throw new SupplierSettlementError("uncertain");
  return bill;
}

export async function readSupplierMethods(
  input: { invoice: string },
  signal?: AbortSignal,
): Promise<SupplierMethod[]> {
  const body = parse(invoiceKey, input, "rejected");
  return parse(methodsShape, await call("methods", body, signal), "unavailable");
}

function matchPayment(message: unknown, body: SupplierPaymentInput, kind: "uncertain" | "unavailable") {
  const payment = parse(paymentShape, message, kind);
  if (
    payment.invoice !== body.invoice || payment.modified === body.modified ||
    payment.method !== body.method || payment.account !== body.account ||
    payment.amount !== body.amount || payment.date !== body.date || payment.reference !== body.reference
  ) throw new SupplierSettlementError(kind);
  return payment;
}

export async function paySupplier(input: SupplierPaymentInput): Promise<SupplierPayment> {
  const body = parse(paymentInput, input, "rejected");
  return matchPayment(await call("pay", body), body, "uncertain");
}

export async function readSupplierPayment(
  input: SupplierPaymentInput,
  signal?: AbortSignal,
): Promise<SupplierPayment | null> {
  const body = parse(paymentInput, input, "rejected");
  const message = await call("payment_status", body, signal);
  return message === null ? null : matchPayment(message, body, "unavailable");
}

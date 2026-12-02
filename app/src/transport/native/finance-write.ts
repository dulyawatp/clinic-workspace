import { captureClinicRequestContext, FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

export type FinanceWriteKind = "payment_receive";

export type FinanceWriteFailure =
  | "locked"
  | "uncertain"
  | "conflict"
  | "validation"
  | "auth"
  | "forbidden"
  | "unavailable";

/** Preserve unresolved payment writes across reloads, including legacy writes. */
const LOCKS: Record<FinanceWriteKind, string> = {
  payment_receive: "clinic.finance-write.pending.payment_receive",
};

export class NativeFinanceWriteError extends Error {
  readonly code: FinanceWriteFailure;

  constructor(code: FinanceWriteFailure) {
    super(code);
    this.name = "NativeFinanceWriteError";
    this.code = code;
  }
}

export interface PaymentAllocationInput {
  invoice: string;
  amount: number;
}

export interface ReceivePaymentInput {
  operation_key: string;
  invoice: string;
  mode_of_payment: "Cash" | "Credit Card";
  amount: number;
  allocations: PaymentAllocationInput[];
  reference_no?: string;
}

export interface FinancePaymentResult {
  status: "received";
  payment: string;
  invoice: string;
  outstanding: number;
}

const ENDPOINTS: Record<FinanceWriteKind, string> = {
  payment_receive: "clinic_ui.api.finance_write.receive_payment",
};

const STATUSES: Record<FinanceWriteKind, string> = {
  payment_receive: "received",
};

const listeners = new Set<() => void>();

function notifyLock(): void {
  for (const listener of listeners) listener();
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function hasExactKeys(
  value: Record<string, unknown>,
  keys: readonly string[],
): boolean {
  return (
    Object.keys(value).length === keys.length &&
    keys.every((key) => Object.hasOwn(value, key))
  );
}

function isText(value: unknown): value is string {
  return typeof value === "string" && value.trim() !== "";
}

/** The browser lock is the only persisted write state: no data is stored. */
export function financeWriteLocked(kind: FinanceWriteKind): boolean {
  try {
    return localStorage.getItem(LOCKS[kind]) !== null;
  } catch {
    return true;
  }
}

export function subscribeFinanceWriteLock(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function persistLock(kind: FinanceWriteKind): void {
  try {
    localStorage.setItem(LOCKS[kind], "1");
    if (localStorage.getItem(LOCKS[kind]) !== "1")
      throw new NativeFinanceWriteError("locked");
  } catch {
    throw new NativeFinanceWriteError("locked");
  }
}

function clearLock(kind: FinanceWriteKind): void {
  try {
    localStorage.removeItem(LOCKS[kind]);
    if (financeWriteLocked(kind))
      throw new NativeFinanceWriteError("uncertain");
  } catch {
    throw new NativeFinanceWriteError("uncertain");
  }
  notifyLock();
}

function errorCode(body: unknown): string | null {
  if (!isRecord(body) || !isRecord(body.message)) return null;
  return typeof body.message.code === "string" ? body.message.code : null;
}

function failure(status: number, body: unknown): NativeFinanceWriteError {
  if (status === 409) {
    const code = errorCode(body);
    if (code === "OPERATION_CONFLICT")
      return new NativeFinanceWriteError("conflict");
    return new NativeFinanceWriteError("locked");
  }
  if (status === 401) return new NativeFinanceWriteError("auth");
  if (status === 403) return new NativeFinanceWriteError("forbidden");
  if (status === 417 || status === 422)
    return new NativeFinanceWriteError("validation");
  return new NativeFinanceWriteError("uncertain");
}

function parseWriteResult(
  kind: FinanceWriteKind,
  body: unknown,
): FinancePaymentResult {
  if (!isRecord(body) || !isRecord(body.message))
    throw new NativeFinanceWriteError("uncertain");
  const message = body.message;
  if (message.status !== STATUSES[kind])
    throw new NativeFinanceWriteError("uncertain");

  if (
    !hasExactKeys(message, [
      "status",
      "payment",
      "invoice",
      "outstanding",
    ]) ||
    !isText(message.payment) ||
    !isText(message.invoice) ||
    message.outstanding !== 0
  )
    throw new NativeFinanceWriteError("uncertain");
  return {
    status: "received",
    payment: message.payment,
    invoice: message.invoice,
    outstanding: 0,
  };
}

/**
 * One guarded POST and no retry anywhere.
 * The lock is persisted before dispatch and cleared after confirmed success;
 * any uncertain outcome keeps it, so a reload shows the stop state again.
 */
async function submit(
  kind: FinanceWriteKind,
  input: Record<string, unknown>,
  fullSettlementInvoice?: string,
): Promise<FinancePaymentResult> {
  const operationKey = input.operation_key;
  if (!isText(operationKey)) throw new NativeFinanceWriteError("validation");

  const token = nativeCsrfToken();
  if (!token || financeWriteLocked(kind))
    throw new NativeFinanceWriteError("locked");

  const isCurrent = captureClinicRequestContext();
  persistLock(kind);

  let response: Response;
  try {
    response = await frappeRequest(ENDPOINTS[kind], {
      method: "POST",
      headers: {
        "content-type": "application/json",
        [FRAPPE_CSRF_HEADER]: token,
      },
      body: JSON.stringify(input),
    });
  } catch {
    notifyLock();
    throw new NativeFinanceWriteError("uncertain");
  }

  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const error = failure(response.status, body);
    // These responses explicitly refuse this request; unknown outcomes remain locked.
    if (["validation", "auth", "forbidden", "conflict"].includes(error.code)) {
      try {
        clearLock(kind);
      } catch {
        notifyLock();
      }
    } else {
      notifyLock();
    }
    throw error;
  }

  let parsed: FinancePaymentResult;
  try {
    parsed = parseWriteResult(kind, body);
    if (fullSettlementInvoice !== undefined &&
      (parsed.invoice !== fullSettlementInvoice || parsed.outstanding !== 0)) {
      throw new NativeFinanceWriteError("uncertain");
    }
  } catch {
    notifyLock();
    throw new NativeFinanceWriteError("uncertain");
  }

  try {
    if (!isCurrent()) throw new NativeFinanceWriteError("uncertain");
  } catch {
    notifyLock();
    throw new NativeFinanceWriteError("uncertain");
  }

  clearLock(kind);
  return parsed;
}

export async function receivePayment(
  input: ReceivePaymentInput,
  options?: { expectFullSettlement?: boolean },
): Promise<FinancePaymentResult> {
  return submit("payment_receive", {
    operation_key: input.operation_key,
    invoice: input.invoice,
    mode_of_payment: input.mode_of_payment,
    amount: input.amount,
    allocations: input.allocations.map((row) => ({
      invoice: row.invoice,
      amount: row.amount,
    })),
    ...(input.reference_no?.trim()
      ? { reference_no: input.reference_no.trim() }
      : {}),
  }, options?.expectFullSettlement ? input.invoice : undefined);
}

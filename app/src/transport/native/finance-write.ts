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

export interface TransferPaymentDetails {
  destination: string;
  destination_revision: string;
  reference_no: string;
  reference_date: string;
}

export type ReceivePaymentInput = {
  operation_key: string;
  invoice: string;
  amount: number;
  allocations: PaymentAllocationInput[];
} & (
  { mode_of_payment: "Cash" | "Credit Card"; reference_no?: string } |
  ({ mode_of_payment: "Wire Transfer" } & TransferPaymentDetails)
);

export interface TransferOptions {
  today: string;
  destinations: { name: string; label: string; revision: string }[];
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

export function isTransferDate(value: unknown): value is string {
  if (typeof value !== "string" || !/^(?!0000)\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

/** Invoice-scoped read; never acquire a payment write lock for option discovery. */
export async function getTransferOptions(invoice: string, signal: AbortSignal): Promise<TransferOptions> {
  const token = nativeCsrfToken();
  if (!token) throw new NativeFinanceWriteError("unavailable");
  const response = await frappeRequest("clinic_ui.api.payment_settings.transfer_options", {
    method: "POST",
    headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: token },
    body: JSON.stringify({ invoice }),
    signal,
  });
  const body: unknown = response.ok ? await response.json() : null;
  if (!isRecord(body) || !isRecord(body.message) ||
    !isTransferDate(body.message.today) || !Array.isArray(body.message.destinations)) {
    throw new NativeFinanceWriteError("unavailable");
  }
  const destinations: TransferOptions["destinations"] = [];
  const names = new Set<string>();
  for (const choice of body.message.destinations as unknown[]) {
    if (!isRecord(choice) || !isText(choice.name) || !isText(choice.label) ||
      !isText(choice.revision) || names.has(choice.name)) {
      throw new NativeFinanceWriteError("unavailable");
    }
    names.add(choice.name);
    destinations.push({ name: choice.name, label: choice.label, revision: choice.revision });
  }
  return { today: body.message.today, destinations };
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
  const reference = input.reference_no?.trim();
  let modeFields: Partial<TransferPaymentDetails> = {};
  if (input.mode_of_payment === "Wire Transfer") {
    if (!isText(input.destination) || !isText(input.destination_revision) ||
      !reference || reference.length > 140 || !isTransferDate(input.reference_date)) {
      throw new NativeFinanceWriteError("validation");
    }
    modeFields = {
      destination: input.destination,
      destination_revision: input.destination_revision,
      reference_no: reference,
      reference_date: input.reference_date,
    };
  } else if (input.mode_of_payment === "Credit Card" && reference) {
    modeFields = { reference_no: reference };
  }
  return submit("payment_receive", {
    operation_key: input.operation_key,
    invoice: input.invoice,
    mode_of_payment: input.mode_of_payment,
    amount: input.amount,
    allocations: input.allocations.map((row) => ({
      invoice: row.invoice,
      amount: row.amount,
    })),
    ...modeFields,
  }, options?.expectFullSettlement || input.mode_of_payment === "Wire Transfer" ? input.invoice : undefined);
}

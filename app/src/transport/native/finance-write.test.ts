import { beforeEach, describe, expect, it, vi } from "vitest";
import { financeWriteLocked, receivePayment } from "./finance-write";

vi.mock("./session", () => ({ nativeCsrfToken: () => "csrf" }));

const OPERATION = "finance-write-key-0001";

function json(message: Record<string, unknown>, status = 200) {
  return new Response(JSON.stringify({ message }), { status });
}

function received(outstanding = 0) {
  return json({
    status: "received",
    payment: "PE-1",
    invoice: "SINV-1",
    outstanding,
  });
}

const PAYMENT = {
  operation_key: OPERATION,
  invoice: "SINV-1",
  mode_of_payment: "Cash" as const,
  amount: 20,
  allocations: [{ invoice: "SINV-1", amount: 20 }],
};

const TRANSFER = {
  ...PAYMENT, mode_of_payment: "Wire Transfer" as const, destination: "BANK-2",
  destination_revision: "revision-2", reference_no: " TX-123 ", reference_date: "2026-12-22",
};

describe("native payment writes", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it("posts only the transfer fields accepted by visit settlement", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(received());
    const input = { ...TRANSFER, posting_date: "1990-01-01", paid_to: "LEDGER-1", bank_account: "BANK-other" };
    await receivePayment(input, { expectFullSettlement: true });
    expect(JSON.parse(String(fetchMock.mock.calls[0]?.[1]?.body))).toEqual({ ...TRANSFER, reference_no: "TX-123" });
  });

  it.each([
    { reference_no: " " }, { reference_no: "x".repeat(141) },
    { destination: "" }, { destination_revision: "" }, { reference_date: "2026-02-29" },
  ])("does not dispatch an invalid transfer (%j)", async (overrides) => {
    const fetchMock = vi.spyOn(globalThis, "fetch");
    await expect(receivePayment({ ...TRANSFER, ...overrides })).rejects.toMatchObject({ code: "validation" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("does not include transfer data in a cash or card payment", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(received()).mockResolvedValueOnce(received());
    await receivePayment({ ...TRANSFER, ...PAYMENT });
    await receivePayment({ ...TRANSFER, mode_of_payment: "Credit Card" });
    expect(fetchMock.mock.calls.map(([, init]) => JSON.parse(String(init?.body)))).toEqual([
      PAYMENT, { ...PAYMENT, mode_of_payment: "Credit Card", reference_no: "TX-123" },
    ]);
  });

  it("confirms independent payments with one request each and no acknowledgement", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(received())
      .mockResolvedValueOnce(received());

    const result = await receivePayment(PAYMENT);

    expect(result).toEqual({
      status: "received",
      payment: "PE-1",
      invoice: "SINV-1",
      outstanding: 0,
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain(
      "clinic_ui.api.finance_write.receive_payment",
    );
    const body = JSON.parse(
      String((fetchMock.mock.calls[0]?.[1] as RequestInit).body),
    );
    expect(body).toEqual(PAYMENT);
    expect(JSON.stringify(body)).not.toMatch(/card|cvv|pan/i);
    expect(financeWriteLocked("payment_receive")).toBe(false);
    await expect(receivePayment({ ...PAYMENT, operation_key: "finance-write-key-0002" })).resolves.toEqual(result);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("refuses a receipt whose payload is not the reviewed shape", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      json({
        status: "received",
        payment: "PE-1",
        invoice: "SINV-1",
        outstanding: "0",
      }),
    );

    await expect(receivePayment(PAYMENT)).rejects.toMatchObject({
      code: "uncertain",
    });
    expect(financeWriteLocked("payment_receive")).toBe(true);
  });

  it("treats a legacy acknowledgement envelope as uncertain", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(json({
      status: "received", payment: "PE-1", invoice: "SINV-1", outstanding: 0,
      ackToken: "a".repeat(64),
    }));
    await expect(receivePayment(PAYMENT)).rejects.toMatchObject({ code: "uncertain" });
    expect(financeWriteLocked("payment_receive")).toBe(true);
  });

  it.each([
    { invoice: "SINV-other", outstanding: 0 },
    { invoice: "SINV-1", outstanding: 0.01 },
  ])("keeps the lock for an unexpected full settlement (%j)", async (result) => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(json({
      status: "received",
      payment: "PE-1",
      ...result,
    }));

    await expect(receivePayment(PAYMENT, { expectFullSettlement: true })).rejects.toMatchObject({ code: "uncertain" });
    expect(financeWriteLocked("payment_receive")).toBe(true);
    await expect(receivePayment(PAYMENT, { expectFullSettlement: true })).rejects.toMatchObject({ code: "locked" });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("preserves a legacy pending payment lock without dispatch", async () => {
    localStorage.setItem("clinic.finance-write.pending.payment_receive", "1");
    const fetchMock = vi.spyOn(globalThis, "fetch");
    await expect(receivePayment(PAYMENT)).rejects.toMatchObject({ code: "locked" });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(localStorage.getItem("clinic.finance-write.pending.payment_receive")).toBe("1");
  });

  it("maps a validation refusal and clears the pending lock", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      json({ code: "VALIDATION", problem: "mode_of_payment" }, 417),
    );

    await expect(receivePayment(PAYMENT)).rejects.toMatchObject({
      code: "validation",
    });
    expect(financeWriteLocked("payment_receive")).toBe(false);
  });

  it.each([
    [401, "auth", "AUTH"],
    [403, "forbidden", "FORBIDDEN"],
    [409, "conflict", "OPERATION_CONFLICT"],
  ])("allows an independent payment after a %s refusal", async (status, code, refusal) => {
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(json({ code: refusal }, status))
      .mockResolvedValueOnce(received());
    await expect(receivePayment(PAYMENT)).rejects.toMatchObject({ code });
    expect(financeWriteLocked("payment_receive")).toBe(false);
    await expect(receivePayment({ ...PAYMENT, operation_key: "finance-write-key-0002" })).resolves.toMatchObject({ status: "received" });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("never retries a payment after an uncertain dispatch", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockRejectedValueOnce(new TypeError("network"));

    await expect(receivePayment(PAYMENT)).rejects.toMatchObject({
      code: "uncertain",
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(financeWriteLocked("payment_receive")).toBe(true);
  });
});

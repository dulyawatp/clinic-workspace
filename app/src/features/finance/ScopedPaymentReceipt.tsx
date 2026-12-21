import { useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { captureClinicRequestContext, frappeRequest } from "../../transport/native/frappe";

const MAX_RECEIPT_BYTES = 16 * 1024;
const RECEIPT_CONTENT_TYPE = /^text\/html\s*;\s*charset\s*=\s*(?:utf-8|"utf-8")$/i;
// Match the endpoint's fixed fragment before parsing so the parser never sees
// resource tags, attributes, or markup other than the six receipt rows.
const RECEIPT_FRAGMENT = /^\s*<h1>[^<]+<\/h1>(?:\s*<p>[^<]+<\/p>){5}\s*$/;

type ReceiptDetails = {
  payment: string;
  invoice: string;
  mode: string;
  currency: string;
  amount: number;
};

// Compare decimal coefficients and powers of ten without rounding response digits.
function canonicalAmount(value: string) {
  const match = /^(\d+)(?:\.(\d+))?(?:e([+-]?\d+))?$/i.exec(value);
  if (!match || match[0] !== value) return null;
  const [, whole = "", fraction = "", exponent = "0"] = match;
  const digits = (whole + fraction).replace(/^0+/, "");
  const coefficient = /^(\d*[1-9])0*$/.exec(digits)?.[1];
  if (!coefficient) return null;
  const power = Number(exponent) - fraction.length + digits.length - coefficient.length;
  return Number.isSafeInteger(power) ? `${coefficient}e${power}` : null;
}

async function readReceipt(response: Response, { payment, invoice, mode, currency, amount }: ReceiptDetails) {
  if (!response.body || Number(response.headers.get("Content-Length")) > MAX_RECEIPT_BYTES) return null;
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let bytes = 0;
  let html = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > MAX_RECEIPT_BYTES) return null;
      html += decoder.decode(value, { stream: true });
    }
    html += decoder.decode();
  } finally {
    void reader.cancel().catch(() => {});
  }
  if (!RECEIPT_FRAGMENT.test(html)) return null;
  const parsed = new DOMParser().parseFromString(html, "text/html");
  const rows = Array.from(parsed.body.children, (node) => node.textContent ?? "");
  const amountRow = rows[5] ?? "";
  const currencySuffix = ` ${currency}`;
  const expectedAmount = canonicalAmount(String(amount));
  if (rows.length !== 6 || rows[0] !== "Payment receipt" || rows[1] !== `Payment: ${payment}` ||
      rows[2] !== `Invoice: ${invoice}` || !rows[3]?.startsWith("Date: ") || !rows[3].slice(6).trim() ||
      rows[4] !== `Mode: ${mode}` || !amountRow.startsWith("Amount: ") || !amountRow.endsWith(currencySuffix) ||
      expectedAmount === null || canonicalAmount(amountRow.slice(8, -currencySuffix.length)) !== expectedAmount) {
    return null;
  }
  return rows;
}

function ownsBlankDocument(popup: Window, doc: Document) {
  return !popup.closed && popup.opener === null && popup.location.href === "about:blank" &&
    popup.document === doc && doc.head?.childNodes.length === 0 && doc.body?.childNodes.length === 0;
}

export function ScopedPaymentReceipt(props: ReceiptDetails) {
  const { payment, invoice, mode, currency, amount } = props;
  return <ReceiptButton key={JSON.stringify([payment, invoice, mode, currency, amount])} {...props} />;
}

function ReceiptButton(details: ReceiptDetails) {
  const { t } = useTranslation();
  const [state, setState] = useState<"pending" | "unavailable" | null>(null);
  const pending = useRef<() => void>();
  useLayoutEffect(() => () => pending.current?.(), []);

  async function openReceipt() {
    if (pending.current) return;
    const current = captureClinicRequestContext();
    const controller = new AbortController();
    const { signal } = controller;
    let popup: Window | null = null;
    let original: Document | undefined;
    function cancel() {
      controller.abort();
      try {
        if (popup && original && ownsBlankDocument(popup, original)) popup.close();
      } catch { /* Popup is no longer accessible. */ }
    }
    pending.current = cancel;
    setState("pending");
    try {
      popup = window.open("about:blank", "_blank");
      if (!popup) throw new Error();
      popup.opener = null;
      const doc = popup.document;
      original = doc;
      if (!ownsBlankDocument(popup, doc)) throw new Error();

      const method = `clinic_ui.api.payment_receipt.print_receipt?payment=${encodeURIComponent(details.payment)}`;
      const expectedUrl = new URL(`/api/method/${method}`, window.location.origin).href;
      const response = await frappeRequest(method, { method: "GET", signal, headers: { accept: "text/html" } });
      if (signal.aborted) return;
      if (!current() || response.status !== 200 || response.redirected || response.url !== expectedUrl ||
          !RECEIPT_CONTENT_TYPE.test(response.headers.get("Content-Type") ?? "")) throw new Error();
      const rows = await readReceipt(response, details);
      if (signal.aborted) return;
      if (!rows || !current() || !ownsBlankDocument(popup, doc)) throw new Error();

      const receipt = doc.createDocumentFragment();
      rows.forEach((text, i) => {
        const row = doc.createElement(i === 0 ? "h1" : "p");
        row.textContent = text;
        receipt.append(row);
      });
      doc.body.append(receipt);
      setState(null);
    } catch {
      if (signal.aborted) return;
      cancel();
      setState("unavailable");
    } finally {
      pending.current = undefined;
    }
  }

  return (
    <>
      <button type="button" className="pc-button pc-button--secondary" disabled={state === "pending"}
        onClick={() => void openReceipt()}>
        {t("nativePayment.openReceipt")}
      </button>
      {state === "unavailable" && <p className="pc-error" role="alert">{t("nativePayment.receiptUnavailable")}</p>}
    </>
  );
}

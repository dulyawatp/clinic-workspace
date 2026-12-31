export type ReceiptRejectionReason = "OVER_RECEIPT_ALLOWANCE";

// Match the sanitized envelope, allowing JSON whitespace but no extra or duplicate keys.
export async function readReceiptRejectionReason(response: Response): Promise<ReceiptRejectionReason | undefined> {
  try {
    const body = await response.text();
    if (/^[ \t\r\n]*\{[ \t\r\n]*"code"[ \t\r\n]*:[ \t\r\n]*"OVER_RECEIPT_ALLOWANCE"[ \t\r\n]*\}[ \t\r\n]*$/.test(body))
      return "OVER_RECEIPT_ALLOWANCE";
  } catch { /* Keep the generic rejection when the body is unreadable. */ }
}

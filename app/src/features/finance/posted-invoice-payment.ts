import { ROUTES } from "../../app/routes";

type InvoiceIdentity = { id: string; currency: string };
export const postedInvoicePaymentIntent = { key: "review", value: "posted" } as const;
const markerPrefix = "posted-invoice-payment:";
// History state can survive a reload, but authGeneration is document-local.
let marker: string | undefined;

/** Build only from an invoice confirmed posted by the native server. */
export function postedInvoicePaymentLink({ id, currency }: InvoiceIdentity, authGeneration: number) {
  marker ??= markerPrefix + crypto.getRandomValues(new Uint32Array(4)).join("-");
  const { key, value } = postedInvoicePaymentIntent;
  return { to: `${ROUTES.payments}?${key}=${value}`, state: { marker, authGeneration, id, currency } };
}

export function readPostedInvoicePayment(state: unknown, authGeneration: number): InvoiceIdentity | null {
  if (!marker || typeof state !== "object" || state === null || !("marker" in state) ||
    state.marker !== marker || !("authGeneration" in state) || state.authGeneration !== authGeneration ||
    !("id" in state) || typeof state.id !== "string" ||
    !("currency" in state) || typeof state.currency !== "string") return null;
  return { id: state.id, currency: state.currency };
}

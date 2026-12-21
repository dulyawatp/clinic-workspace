import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import { setClinicRequestContext } from "../../transport/native/frappe";
import { ScopedPaymentReceipt } from "./ScopedPaymentReceipt";

const payment = "PE 1&2+3";
const receipt = { payment, invoice: "ใบแจ้งหนี้-<img>", mode: "Cash", currency: "THB", amount: 500 };
const path = "/api/method/clinic_ui.api.payment_receipt.print_receipt?payment=PE%201%262%2B3";
const url = new URL(path, window.location.origin).href;
const mime = "text/html; charset=utf-8";
const html = `<h1>Payment receipt</h1>
<p>Payment: PE 1&amp;2+3</p>
<p>Invoice: ใบแจ้งหนี้-&lt;img&gt;</p>
<p>Date: 2026-12-21</p>
<p>Mode: Cash</p>
<p>Amount: 500.0 THB</p>`;

function reply(body: BodyInit = html, { status = 200, contentType = mime, responseUrl = url, redirected = false } = {}) {
  const response = new Response(body, { status, headers: { "Content-Type": contentType } });
  Object.defineProperties(response, { url: { value: responseUrl }, redirected: { value: redirected } });
  return response;
}

function mockPopup() {
  const doc = document.implementation.createHTMLDocument();
  const popup = {
    document: doc,
    location: { href: "about:blank" },
    opener: window as Window | null,
    closed: false,
    close: vi.fn(),
    print: vi.fn(),
  };
  const open = vi.spyOn(window, "open").mockReturnValue(popup as unknown as Window);
  return { doc, open, popup };
}

function show() {
  return render(<ScopedPaymentReceipt {...receipt} />, {
    wrapper: ({ children }) => <LocaleProvider initial="en">{children}</LocaleProvider>,
  });
}

const button = () => screen.getByRole("button", { name: "Open receipt (new tab)" });

function pendingReply() {
  let resolve!: (response: Response) => void;
  const promise = new Promise<Response>((done) => { resolve = done; });
  const fetch = vi.spyOn(globalThis, "fetch").mockReturnValue(promise);
  return { fetch, resolve };
}

beforeEach(() => {
  setClinicRequestContext({ workspace: "CAS", sessionEpoch: "cashier-epoch" });
});

afterEach(() => {
  setClinicRequestContext(undefined);
  vi.restoreAllMocks();
});

it("opens a blank tab before the scoped GET and renders only text without printing", async () => {
  const { doc, open, popup } = mockPopup();
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async () => {
    expect(open).toHaveBeenCalledExactlyOnceWith("about:blank", "_blank");
    expect(popup.opener).toBeNull();
    return reply();
  });
  const view = show();
  const print = button();
  expect(print).toHaveAttribute("type", "button");
  expect(print).toHaveClass("pc-button", "pc-button--secondary");
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(print);
  expect(open).toHaveBeenCalledTimes(1);
  expect(fetch).toHaveBeenCalledExactlyOnceWith(path, expect.objectContaining({
    method: "GET", signal: expect.any(AbortSignal), redirect: "error",
    headers: { accept: "text/html", "X-Clinic-Workspace": "CAS", "X-Clinic-Session-Epoch": "cashier-epoch" },
  }));
  await waitFor(() => expect(Array.from(doc.body.children, (node) => [node.localName, node.textContent])).toEqual([
    ["h1", "Payment receipt"],
    ["p", `Payment: ${payment}`],
    ["p", "Invoice: ใบแจ้งหนี้-<img>"],
    ["p", "Date: 2026-12-21"],
    ["p", "Mode: Cash"],
    ["p", "Amount: 500.0 THB"],
  ]));
  expect(doc.body.querySelector("img")).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  view.unmount();
  expect(popup.close).not.toHaveBeenCalled();
  expect(popup.print).not.toHaveBeenCalled();
});

it("reports a blocked popup without sending a request", () => {
  const open = vi.spyOn(window, "open").mockReturnValue(null);
  const fetch = vi.spyOn(globalThis, "fetch");
  show();
  fireEvent.click(button());
  expect(open).toHaveBeenCalledTimes(1);
  expect(fetch).not.toHaveBeenCalled();
  expect(screen.getByRole("alert")).toHaveTextContent("Receipt unavailable.");
});

it("allows only one pending request across rapid clicks", async () => {
  const { open } = mockPopup();
  const { fetch, resolve } = pendingReply();
  show();
  act(() => {
    fireEvent.click(button());
    fireEvent.click(button());
  });
  expect(open).toHaveBeenCalledTimes(1);
  expect(fetch).toHaveBeenCalledTimes(1);
  await act(async () => resolve(reply()));
  expect(button()).toBeEnabled();
});

it.each([
  ["wrong status", () => reply(html, { status: 201 })],
  ["missing URL", () => reply(html, { responseUrl: "" })],
  ["wrong URL", () => reply(html, { responseUrl: `${url}&unexpected=1` })],
  ["redirect", () => reply(html, { redirected: true })],
  ["wrong MIME", () => reply(html, { contentType: "application/json" })],
  ["wrong charset", () => reply(html, { contentType: "text/html; charset=latin1" })],
  ["missing charset", () => reply(html, { contentType: "text/html" })],
  ["malformed UTF-8", () => reply(new Uint8Array([0xff]))],
  ["empty body", () => reply("")],
  ["oversized body without length header", () => reply(html.replace("500.0 THB", `${"1".repeat(20 * 1024)} THB`))],
  ["unexpected content", () => reply(`<script>bad</script>${html}`)],
  ["nested markup", () => reply(html.replace("Cash", "<b>Cash</b>"))],
  ["attributes", () => reply(html.replace("<h1>", '<h1 id="not-receipt">'))],
  ["wrong payment", () => reply(html.replace("PE 1&amp;2+3", "PE-OTHER"))],
  ["wrong invoice", () => reply(html.replace("ใบแจ้งหนี้-&lt;img&gt;", "INV-OTHER"))],
  ["wrong mode", () => reply(html.replace("Mode: Cash", "Mode: Credit Card"))],
  ["wrong currency", () => reply(html.replace("500.0 THB", "500.0 USD"))],
  ["wrong amount", () => reply(html.replace("500.0 THB", "501 THB"))],
  ["extra fractional digits that round to the expected amount", () => reply(html.replace("500.0 THB", "500.00000000000001 THB"))],
  ["network failure", () => Promise.reject(new TypeError("Failed to fetch"))],
] as const)("closes pending popup and reports failure for %s", async (_, response) => {
  const { doc, popup, open } = mockPopup();
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async () => response());
  show();
  fireEvent.click(button());
  expect(await screen.findByRole("alert")).toHaveTextContent("Receipt unavailable.");
  expect(popup.close).toHaveBeenCalledTimes(1);
  expect(doc.body.childNodes).toHaveLength(0);
  expect(open).toHaveBeenCalledTimes(1);
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("link")).toBeNull();
});

it.each(["navigated", "replaced blank document", "closed"] as const)("does not write to or close a %s popup", async (state) => {
  const { doc, popup } = mockPopup();
  const { resolve } = pendingReply();
  show();
  fireEvent.click(button());
  if (state === "navigated") popup.location.href = `${window.location.origin}/elsewhere`;
  if (state === "replaced blank document") popup.document = document.implementation.createHTMLDocument();
  if (state === "closed") popup.closed = true;
  await act(async () => resolve(reply()));
  expect(screen.getByRole("alert")).toHaveTextContent("Receipt unavailable.");
  expect(doc.body.childNodes).toHaveLength(0);
  expect(popup.document.body.childNodes).toHaveLength(0);
  expect(popup.close).not.toHaveBeenCalled();
});

it("aborts without closing a navigated popup on unmount", async () => {
  const { doc, popup } = mockPopup();
  const { fetch, resolve } = pendingReply();
  const view = show();
  fireEvent.click(button());
  popup.location.href = `${window.location.origin}/elsewhere`;
  view.unmount();
  expect(fetch.mock.calls[0]?.[1]?.signal?.aborted).toBe(true);
  await act(async () => resolve(reply()));
  expect(popup.close).not.toHaveBeenCalled();
  expect(doc.body.childNodes).toHaveLength(0);
});

it("discards a receipt when workspace changes while reading the body", async () => {
  const { doc, popup } = mockPopup();
  let body!: ReadableStreamDefaultController<Uint8Array>;
  const stream = new ReadableStream<Uint8Array>({ start(controller) { body = controller; } });
  const response = reply(stream);
  vi.spyOn(globalThis, "fetch").mockResolvedValue(response);
  show();
  fireEvent.click(button());
  await waitFor(() => expect(response.bodyUsed || stream.locked).toBe(true));
  setClinicRequestContext({ workspace: "PHA", sessionEpoch: "cashier-epoch" });
  await act(async () => {
    body.enqueue(new TextEncoder().encode(html));
    body.close();
  });
  expect(screen.getByRole("alert")).toHaveTextContent("Receipt unavailable.");
  expect(popup.close).toHaveBeenCalledTimes(1);
  expect(doc.body.childNodes).toHaveLength(0);
});

it.each([
  ["unmount", null],
  ["payment change", { ...receipt, payment: "PE-NEW" }],
  ["expected amount change", { ...receipt, amount: 501 }],
] as const)("aborts and closes a pending popup on %s", async (_, next) => {
  const { doc, popup } = mockPopup();
  const { fetch, resolve } = pendingReply();
  const view = show();
  fireEvent.click(button());
  const signal = fetch.mock.calls[0]?.[1]?.signal;
  expect(signal?.aborted).toBe(false);
  if (next) view.rerender(<ScopedPaymentReceipt {...next} />);
  else view.unmount();
  expect(signal?.aborted).toBe(true);
  expect(popup.close).toHaveBeenCalledTimes(1);
  await act(async () => resolve(reply()));
  expect(doc.body.childNodes).toHaveLength(0);
  expect(popup.close).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("alert")).toBeNull();
});

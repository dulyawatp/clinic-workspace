import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import { listCertificateQueue, openCertificatePdf } from "../../transport/native/certificate-queue";
import { CertificateQueue } from "./CertificateQueue";

vi.mock("../../transport/native/certificate-queue", () => ({
  listCertificateQueue: vi.fn(),
  openCertificatePdf: vi.fn(),
}));

const list = vi.mocked(listCertificateQueue);
const openPdf = vi.mocked(openCertificatePdf);
const certificate = "0123456789abcdef0123456789abcdef";
const other = "abcdef0123456789abcdef0123456789";
const pdf = () => new Blob(["%PDF-1.7\n"], { type: "application/pdf" });
const ready = (page: number, id = certificate, hasNext = false) => ({
  kind: "ready" as const,
  value: { page, items: [{ certificate: id, releasedAt: "2026-12-23 09:05:01" }], hasNext },
});
const testId = (id: string) => `certificate-queue-${id}`;
const click = (id: string) => fireEvent.click(screen.getByTestId(testId(id)));
const fill = (id: string, value: string) => fireEvent.change(screen.getByTestId(testId(id)), { target: { value } });
const panel = () => render(<LocaleProvider initial="en"><CertificateQueue /></LocaleProvider>);

function previewUrls() {
  const create = vi.fn((_blob: Blob) => "blob:synthetic-certificate");
  const revoke = vi.fn();
  vi.stubGlobal("URL", class extends URL {
    static override createObjectURL = create;
    static override revokeObjectURL = revoke;
  });
  return { create, revoke };
}

beforeEach(() => {
  list.mockReset();
  openPdf.mockReset();
});

afterEach(() => vi.unstubAllGlobals());

it("loads page one only on Open and searches explicitly with both filters", async () => {
  list.mockResolvedValueOnce(ready(1)).mockResolvedValueOnce(ready(1, other, true)).mockResolvedValueOnce(ready(2));
  panel();
  expect(list).not.toHaveBeenCalled();
  expect(openPdf).not.toHaveBeenCalled();

  click("open");
  await screen.findByTestId(testId("item"));
  expect(list).toHaveBeenCalledExactlyOnceWith(1, "", "", expect.any(AbortSignal));
  expect(openPdf).not.toHaveBeenCalled();

  fill("query", "abcdef");
  fill("date", "2026-12-23");
  expect(list).toHaveBeenCalledTimes(1);

  click("search");
  await screen.findByTestId(testId("next"));
  expect(list).toHaveBeenNthCalledWith(2, 1, "abcdef", "2026-12-23", expect.any(AbortSignal));
  click("next");
  expect(list).toHaveBeenNthCalledWith(3, 2, "abcdef", "2026-12-23", expect.any(AbortSignal));
  await screen.findByTestId(testId("item"));
  expect(openPdf).not.toHaveBeenCalled();
});

it("prompts for a more specific search without reporting stale rows or empty results", async () => {
  list.mockResolvedValueOnce(ready(1, certificate, true)).mockResolvedValueOnce({ kind: "narrow" });
  panel();
  click("open");
  await screen.findByTestId(testId("item"));

  fill("query", "a");
  click("search");

  const prompt = await screen.findByTestId(testId("narrow"));
  expect(prompt).toBeVisible();
  expect(prompt).toHaveTextContent(/release date or enter more digits/i);
  expect(screen.queryByTestId(testId("item"))).not.toBeInTheDocument();
  expect(screen.queryByTestId(testId("next"))).not.toBeInTheDocument();
  expect(screen.queryByText("No released certificates match these filters.")).not.toBeInTheDocument();
  expect(screen.queryByText("No released certificates are available.")).not.toBeInTheDocument();
});

it("loads a PDF only on item click and revokes its temporary preview URL on Close", async () => {
  const { create, revoke } = previewUrls();
  const blob = pdf();
  list.mockResolvedValue(ready(1));
  openPdf.mockResolvedValue({ kind: "ready", value: blob });
  panel();

  click("open");
  const item = await screen.findByTestId(testId("item"));
  expect(openPdf).not.toHaveBeenCalled();
  expect(create).not.toHaveBeenCalled();

  fireEvent.click(item);
  const preview = await screen.findByTestId(testId("preview"));
  expect(await within(preview).findByRole("link")).toHaveAttribute("href", "blob:synthetic-certificate");
  expect(openPdf).toHaveBeenCalledExactlyOnceWith(certificate, expect.any(AbortSignal));
  expect(create).toHaveBeenCalledExactlyOnceWith(blob);

  click("close");
  expect(screen.queryByTestId(testId("preview"))).not.toBeInTheDocument();
  expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:synthetic-certificate");
});

it("does not replace a new PDF preview with a late reply after Close", async () => {
  const { create } = previewUrls();
  let resolve!: (value: Awaited<ReturnType<typeof openCertificatePdf>>) => void;
  const current = pdf();
  openPdf.mockReturnValueOnce(new Promise((done) => { resolve = done; }))
    .mockResolvedValueOnce({ kind: "ready", value: current });
  list.mockResolvedValue(ready(1));
  panel();

  click("open");
  fireEvent.click(await screen.findByTestId(testId("item")));
  const active = openPdf.mock.calls[0]?.[1];
  expect(active).toBeDefined();

  click("close");
  expect(active?.aborted).toBe(true);
  click("item");
  const preview = await screen.findByTestId(testId("preview"));
  expect(await within(preview).findByRole("link")).toBeVisible();

  await act(async () => resolve({ kind: "ready", value: pdf() }));
  expect(create).toHaveBeenCalledExactlyOnceWith(current);
});

it("reopens the same certificate and passes through the identical released PDF for reprint", async () => {
  const { create } = previewUrls();
  const issuedPdf = new Blob([new Uint8Array([37, 80, 68, 70, 45, 0, 255])], { type: "application/pdf" });
  list.mockResolvedValue(ready(1));
  openPdf.mockResolvedValue({ kind: "ready", value: issuedPdf });
  panel();
  click("open");
  fireEvent.click(await screen.findByTestId(testId("item")));
  await within(await screen.findByTestId(testId("preview"))).findByRole("link");
  click("close");
  click("item");
  await within(await screen.findByTestId(testId("preview"))).findByRole("link");

  expect(openPdf).toHaveBeenCalledTimes(2);
  expect(openPdf.mock.calls.map(([id]) => id)).toEqual([certificate, certificate]);
  expect(create).toHaveBeenCalledTimes(2);
  expect(create.mock.calls.every(([blob]) => blob === issuedPdf)).toBe(true);
});

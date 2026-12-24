import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import { setClinicRequestContext } from "../../transport/native/frappe";
import { PharmacyPage } from "./PharmacyPage";

const { session } = vi.hoisted(() => ({
  session: { mode: "live", user: { roles: ["PHA"] } },
}));
vi.mock("../../app/SessionProvider", () => ({
  useSession: () => ({ status: "authenticated", session, authGeneration: 1 }),
}));
vi.mock("../../transport/native/session", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../transport/native/session")>(),
  nativeCsrfToken: () => "csrf",
}));

const row = {
  request: "MR-001", patient_name: "Sample Patient", medication: "Sample Medicine",
  item_code: "ITEM-001", quantity: 12, stock_uom: "Tablet", warehouse: "Clinic Stock",
  review_token: "a".repeat(64),
};
const invoice = "SI-001";
const ready = { state: "ready", invoice, rows: [row] };
const delivered = { state: "delivered", invoice, request: "MR-001", delivery_note: "DN-0007" };
const second = { ...row, request: "MR-002", quantity: 3, review_token: "b".repeat(64) };
const third = { ...row, request: "MR-003", quantity: 7, review_token: "c".repeat(64) };
const batchReady = { ...ready, rows: [row, second, third] };
const batchDelivered = { state: "delivered", invoice, requests: ["MR-001", "MR-003"], delivery_note: "DN-0008" };
const response = (message: unknown) => Response.json({ message });

function tab(state: "hidden" | "visible") {
  vi.spyOn(document, "visibilityState", "get").mockReturnValue(state);
  fireEvent(document, new Event("visibilitychange"));
}

function deferredResponse() {
  let resolve!: (response: Response) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<Response>((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  session.mode = "live";
  session.user.roles = ["PHA"];
  setClinicRequestContext({ workspace: "PHA", sessionEpoch: "epoch" });
});
afterEach(() => {
  setClinicRequestContext(undefined);
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
});

function page(locale: "en" | "th" = "en") {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <LocaleProvider initial={locale}><MemoryRouter><PharmacyPage /></MemoryRouter></LocaleProvider>
    </QueryClientProvider>,
  );
}
function review(value = invoice) {
  fireEvent.change(screen.getByRole("textbox", { name: "Sales invoice number" }), { target: { value } });
  fireEvent.click(screen.getByRole("button", { name: "Review invoice" }));
}
async function selectLine() {
  fireEvent.click(await screen.findByRole("checkbox", { name: /handed over.*MR-001/i }));
  return screen.getByRole("button", { name: "Confirm handover (1 line)" });
}
const call = (method: string, body: object) => [
  `/api/method/clinic_ui.api.dispensing.${method}`,
  expect.objectContaining({
    method: "POST", cache: "no-store", credentials: "same-origin", body: JSON.stringify(body),
    headers: expect.objectContaining({
      "X-Frappe-CSRF-Token": "csrf", "X-Clinic-Workspace": "PHA", "X-Clinic-Session-Epoch": "epoch",
    }),
  }),
];

it("shows the confirmed lot and expiry as read-only facts on paid handover", async () => {
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(response({
      ...batchReady, rows: [{ ...row, batch_no: "CONFIRMED-LOT", expiry_date: "2027-01-13" }, second],
    }))
    .mockResolvedValueOnce(response(delivered));
  page();
  review();
  const tracked = within(await screen.findByRole("region", { name: "MR-001" }));
  expect(tracked.getByText("CONFIRMED-LOT")).toBeVisible();
  expect(tracked.getByText("2027-01-13")).toBeVisible();
  expect(tracked.queryByRole("combobox")).not.toBeInTheDocument();
  expect(within(await screen.findByRole("region", { name: "MR-002" })).queryByText("Lot")).not.toBeInTheDocument();
  fireEvent.click(await selectLine());
  expect(await screen.findByText("DN-0007")).toBeVisible();
  expect(fetch).toHaveBeenNthCalledWith(2, ...call("confirm_handover", {
    invoice, request: row.request, review_token: row.review_token,
  }));
});

it("confirms a grouped subset of same-SKU lines in review order with one action", async () => {
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(response(batchReady))
    .mockResolvedValueOnce(response(batchDelivered));
  page();
  review();
  const firstBox = await screen.findByRole("checkbox", { name: /handed over.*MR-001/i });
  const secondBox = screen.getByRole("checkbox", { name: /handed over.*MR-002/i });
  const thirdBox = screen.getByRole("checkbox", { name: /handed over.*MR-003/i });
  expect(screen.getByRole("button", { name: "Confirm handover (0 lines)" })).toBeDisabled();
  fireEvent.click(thirdBox);
  fireEvent.click(firstBox);
  expect(thirdBox).toBeChecked();
  expect(firstBox).toBeChecked();
  expect(secondBox).not.toBeChecked();
  const confirm = screen.getByRole("button", { name: "Confirm handover (2 lines)" });
  expect(fetch).toHaveBeenCalledTimes(1);
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  expect(await screen.findByText("DN-0008")).toBeVisible();
  expect(within(screen.getByRole("region", { name: "Paid medication handover" })).getByRole("status"))
    .toHaveTextContent(/MR-001.*MR-003/);
  expect(screen.queryByText(row.patient_name)).not.toBeInTheDocument();
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(fetch).toHaveBeenNthCalledWith(2, ...call("confirm_handover", {
    invoice, selections: [
      { request: "MR-001", review_token: row.review_token },
      { request: "MR-003", review_token: third.review_token },
    ],
  }));
});

it("can select all ready lines and confirm using Thai labels", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(response({ ...ready, rows: [row, second] }))
    .mockResolvedValueOnce(response({ ...batchDelivered, requests: ["MR-001", "MR-002"] }));
  page("th");
  fireEvent.change(screen.getByRole("textbox", { name: "เลขที่ใบแจ้งหนี้ขาย" }), { target: { value: invoice } });
  fireEvent.click(screen.getByRole("button", { name: "ตรวจสอบใบแจ้งหนี้" }));
  const all = await screen.findByRole("checkbox", { name: "เลือกทุกรายการที่พร้อมส่งมอบ" });
  fireEvent.click(all);
  const firstBox = screen.getByRole("checkbox", { name: /ส่งมอบยาครบจำนวน.*MR-001/ });
  const secondBox = screen.getByRole("checkbox", { name: /ส่งมอบยาครบจำนวน.*MR-002/ });
  expect(firstBox).toBeChecked();
  expect(secondBox).toBeChecked();
  fireEvent.click(firstBox);
  expect((all as HTMLInputElement).indeterminate).toBe(true);
  fireEvent.click(all);
  fireEvent.click(all);
  expect(firstBox).not.toBeChecked();
  expect(secondBox).not.toBeChecked();
  fireEvent.click(all);
  fireEvent.click(screen.getByRole("button", { name: "ยืนยันการส่งมอบ (2 รายการ)" }));
  expect(await screen.findByText("DN-0008")).toBeVisible();
  expect(fetch).toHaveBeenNthCalledWith(2, ...call("confirm_handover", {
    invoice, selections: [
      { request: "MR-001", review_token: row.review_token },
      { request: "MR-002", review_token: second.review_token },
    ],
  }));
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("recovers a grouped write once after visibility changes and excludes attempted lines on review", async () => {
  const write = deferredResponse();
  const status = deferredResponse();
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(response(batchReady))
    .mockReturnValueOnce(write.promise)
    .mockReturnValueOnce(status.promise)
    .mockResolvedValueOnce(response(batchReady));
  page();
  review();
  fireEvent.click(await screen.findByRole("checkbox", { name: /handed over.*MR-001/i }));
  fireEvent.click(screen.getByRole("checkbox", { name: /handed over.*MR-003/i }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm handover (2 lines)" }));
  tab("hidden");
  expect(screen.getByRole("textbox", { name: "Sales invoice number" })).toHaveValue("");
  expect(screen.queryByText(row.patient_name)).not.toBeInTheDocument();
  await act(async () => write.reject(new TypeError("Lost response")));
  expect(fetch).toHaveBeenCalledTimes(2);
  tab("visible");
  expect(fetch).toHaveBeenNthCalledWith(3, ...call("handover_status", { invoice, requests: ["MR-001", "MR-003"] }));
  tab("hidden");
  tab("visible");
  tab("hidden");
  await act(async () => status.resolve(response(batchDelivered)));
  expect(screen.queryByText("DN-0008")).not.toBeInTheDocument();
  tab("visible");
  expect(await screen.findByText("DN-0008")).toBeVisible();
  expect(fetch).toHaveBeenCalledTimes(3);
  fireEvent.click(screen.getByRole("button", { name: "Review invoice" }));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Select all ready lines" }));
  expect(screen.queryByRole("checkbox", { name: /handed over.*MR-00[13]/i })).not.toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: /handed over.*MR-002/i })).toBeChecked();
  expect(screen.getByRole("button", { name: "Confirm handover (1 line)" })).toBeEnabled();
  expect(fetch).toHaveBeenCalledTimes(4);
});

it("reviews an exact invoice manually and confirms one whole line only after physical handover", async () => {
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(response({ ...ready, rows: [row, { ...row, request: "MR-002" }] }))
    .mockResolvedValueOnce(response(delivered))
    .mockResolvedValueOnce(response({ ...ready, rows: [{ ...row, request: "MR-002" }] }));
  page();
  const card = screen.getByRole("region", { name: "Paid medication handover" });
  expect(within(card).getByRole("button", { name: "Review invoice" })).toBeDisabled();
  expect(fetch).not.toHaveBeenCalled();
  review(" SI-001 ");
  expect(fetch).not.toHaveBeenCalled();
  review();
  const line = await within(card).findByRole("region", { name: "MR-001" });
  for (const value of ["Sample Patient", "Sample Medicine", "ITEM-001", "12", "Tablet", "Clinic Stock"]) {
    expect(within(line).getByText(value)).toBeVisible();
  }
  expect(within(card).getByRole("button", { name: "Confirm handover (0 lines)" })).toBeDisabled();
  const confirm = await selectLine();
  expect(fetch).toHaveBeenCalledExactlyOnceWith(...call("review_handover", { invoice }));
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  expect(await within(card).findByText("DN-0007")).toBeVisible();
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(fetch).toHaveBeenNthCalledWith(2, ...call("confirm_handover", { invoice, request: "MR-001", review_token: row.review_token }));
  expect(within(card).queryByRole("region", { name: "MR-002" })).not.toBeInTheDocument();
  fireEvent.click(within(card).getByRole("button", { name: "Review invoice" }));
  expect(await within(card).findByRole("region", { name: "MR-002" })).toBeVisible();
  expect(fetch).toHaveBeenCalledTimes(3);
});

it.each([
  { ...ready, invoice: "OTHER" },
  { ...ready, rows: [row, row] },
  { ...ready, rows: [{ ...row, quantity: 1.5 }] },
  { ...ready, rows: [{ ...row, quantity: 0 }] },
  { ...ready, rows: [{ ...row, quantity: 9007199254740992 }] },
  { ...ready, rows: [{ ...row, review_token: "A".repeat(64) }] },
  { ...ready, rows: [{ ...row, extra: "not allowed" }] },
])("does not expose malformed or mismatched review evidence", async (message) => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(response(message));
  page();
  review();
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not review this invoice");
  expect(screen.queryByText(row.patient_name)).not.toBeInTheDocument();
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([
  { message: delivered, success: true },
  { message: { state: "unavailable" }, success: false },
  { message: { ...delivered, request: "MR-002" }, success: false },
])("reads back ambiguous writes once without replaying confirmation", async ({ message, success }) => {
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(response(ready))
    .mockRejectedValueOnce(new TypeError("Lost response"))
    .mockResolvedValueOnce(response(message))
    .mockResolvedValueOnce(response(ready));
  page();
  review();
  fireEvent.click(await selectLine());
  if (success) {
    expect(await screen.findByText("DN-0007")).toBeVisible();
  } else {
    expect(await screen.findByRole("alert")).toHaveTextContent("Handover could not be verified");
    expect(screen.queryByText("DN-0007")).not.toBeInTheDocument();
  }
  expect(fetch).toHaveBeenCalledTimes(3);
  expect(fetch).toHaveBeenNthCalledWith(3, ...call("handover_status", { invoice, request: "MR-001" }));
  fireEvent.click(screen.getByRole("button", { name: "Review invoice" }));
  expect(await screen.findByRole("region", { name: "MR-001" })).toBeVisible();
  expect(screen.queryByRole("button", { name: /Confirm handover/ })).not.toBeInTheDocument();
  expect(fetch).toHaveBeenCalledTimes(4);
});

it("checks status after a malformed acknowledgement, not after a definite denial", async () => {
  const next = { ...row, request: "MR-002" };
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(response(ready))
    .mockResolvedValueOnce(response({ ...delivered, delivery_note: "WRONG-DN", extra: true }))
    .mockResolvedValueOnce(response(delivered))
    .mockResolvedValueOnce(response({ ...ready, rows: [next] }))
    .mockResolvedValueOnce(new Response(null, { status: 403 }));
  page();
  review();
  fireEvent.click(await selectLine());
  expect(await screen.findByText(delivered.delivery_note)).toBeVisible();
  expect(screen.queryByText("WRONG-DN")).not.toBeInTheDocument();
  expect(fetch).toHaveBeenNthCalledWith(3, ...call("handover_status", { invoice, request: "MR-001" }));
  fireEvent.click(screen.getByRole("button", { name: "Review invoice" }));
  fireEvent.click(await screen.findByRole("checkbox", { name: /handed over.*MR-002/i }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm handover (1 line)" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Handover was not accepted");
  expect(fetch).toHaveBeenCalledTimes(5);
});

it("never uses a review token from a previous epoch", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(response(ready));
  page();
  review();
  const confirm = await selectLine();
  setClinicRequestContext({ workspace: "PHA", sessionEpoch: "changed" });
  fireEvent.click(confirm);
  expect(screen.queryByText(row.patient_name)).not.toBeInTheDocument();
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("drops stale review evidence when the exact invoice changes", async () => {
  let finish!: (value: Response) => void;
  const fetch = vi.spyOn(globalThis, "fetch").mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
  page();
  review();
  fireEvent.change(screen.getByRole("textbox", { name: "Sales invoice number" }), { target: { value: "SI-002" } });
  await act(async () => finish(response(ready)));
  expect(screen.queryByText(row.patient_name)).not.toBeInTheDocument();
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("does not read back against a different session epoch", async () => {
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(response(ready))
    .mockImplementationOnce(async () => {
      setClinicRequestContext({ workspace: "PHA", sessionEpoch: "changed" });
      return response(delivered);
    });
  page();
  review();
  const confirm = await selectLine();
  await act(async () => fireEvent.click(confirm));
  expect(screen.queryByText(delivered.delivery_note)).not.toBeInTheDocument();
  expect(screen.queryByText(row.patient_name)).not.toBeInTheDocument();
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("restores a definitive confirmation after the tab resumes without issuing a status call", async () => {
  const write = deferredResponse();
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(response(ready))
    .mockReturnValueOnce(write.promise);
  page();
  review();
  fireEvent.click(await selectLine());
  tab("hidden");
  expect(screen.getByRole("textbox", { name: "Sales invoice number" })).toHaveValue("");
  expect(screen.queryByText(row.patient_name)).not.toBeInTheDocument();
  expect(fetch.mock.calls[1]?.[1]?.signal?.aborted).toBe(false);
  await act(async () => write.resolve(response(delivered)));
  expect(screen.queryByText(delivered.delivery_note)).not.toBeInTheDocument();
  tab("visible");
  expect(await screen.findByText(delivered.delivery_note)).toBeVisible();
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("resumes one readback for an ambiguous write across repeated hides, even during the status request", async () => {
  const write = deferredResponse();
  const status = deferredResponse();
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(response(ready))
    .mockReturnValueOnce(write.promise)
    .mockReturnValueOnce(status.promise);
  page();
  review();
  fireEvent.click(await selectLine());
  tab("hidden");
  await act(async () => write.reject(new TypeError("Lost response")));
  expect(fetch).toHaveBeenCalledTimes(2);
  tab("visible");
  expect(fetch).toHaveBeenNthCalledWith(3, ...call("handover_status", { invoice, request: "MR-001" }));
  tab("hidden");
  tab("visible");
  tab("hidden");
  expect(fetch.mock.calls[2]?.[1]?.signal?.aborted).toBe(false);
  await act(async () => status.resolve(response(delivered)));
  expect(screen.queryByText(delivered.delivery_note)).not.toBeInTheDocument();
  tab("visible");
  expect(await screen.findByText(delivered.delivery_note)).toBeVisible();
  expect(fetch).toHaveBeenCalledTimes(3);
});

it.each([false, true])("discards a pending ambiguous result on resume after an epoch change (grouped: %s)", async (grouped) => {
  const write = deferredResponse();
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(response(grouped ? batchReady : ready))
    .mockReturnValueOnce(write.promise);
  page();
  review();
  if (grouped) {
    fireEvent.click(await screen.findByRole("checkbox", { name: "Select all ready lines" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm handover (3 lines)" }));
  } else {
    fireEvent.click(await selectLine());
  }
  tab("hidden");
  setClinicRequestContext({ workspace: "PHA", sessionEpoch: "changed" });
  tab("visible");
  expect(fetch.mock.calls[1]?.[1]?.signal?.aborted).toBe(true);
  await act(async () => write.reject(new TypeError("Lost response")));
  expect(screen.getByRole("textbox", { name: "Sales invoice number" })).toHaveValue("");
  expect(screen.queryByText(row.patient_name)).not.toBeInTheDocument();
  expect(screen.queryByText(delivered.delivery_note)).not.toBeInTheDocument();
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("aborts a hidden confirmation on unmount without reading back", async () => {
  const write = deferredResponse();
  const fetch = vi.spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(response(ready))
    .mockReturnValueOnce(write.promise);
  const { unmount } = page();
  review();
  fireEvent.click(await selectLine());
  tab("hidden");
  unmount();
  expect(fetch.mock.calls[1]?.[1]?.signal?.aborted).toBe(true);
  await act(async () => write.reject(new TypeError("Lost response")));
  tab("visible");
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("renders the Thai invoice form and an empty ready result", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(response({ ...ready, rows: [] }));
  page("th");
  const card = screen.getByRole("region", { name: "ส่งมอบยาตามใบแจ้งหนี้ที่ชำระแล้ว" });
  fireEvent.change(within(card).getByRole("textbox", { name: "เลขที่ใบแจ้งหนี้ขาย" }), { target: { value: invoice } });
  fireEvent.click(within(card).getByRole("button", { name: "ตรวจสอบใบแจ้งหนี้" }));
  expect(await within(card).findByText("ไม่มีรายการยาที่พร้อมส่งมอบสำหรับใบแจ้งหนี้นี้")).toBeVisible();
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([
  { mode: "demo", roles: ["PHA"], native: "1" },
  { mode: "live", roles: ["DOC", "PHA"], native: "1" },
  { mode: "live", roles: ["DOC"], native: "1" },
  { mode: "demo", roles: ["PHA"], native: "0" },
])("does not expose paid handover outside the native live PHA workspace", ({ mode, roles, native }) => {
  const fetch = vi.spyOn(globalThis, "fetch");
  session.mode = mode;
  session.user.roles = roles;
  vi.stubEnv("VITE_CLINIC_NATIVE", native);
  page();
  expect(screen.queryByRole("region", { name: "Paid medication handover" })).not.toBeInTheDocument();
  expect(fetch).not.toHaveBeenCalled();
});

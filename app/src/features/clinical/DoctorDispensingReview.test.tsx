import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import { reviewDispensingRelease } from "../../transport/native/dispensing";
import type { LinkedMedications } from "../../transport/native/linked-encounter";
import { DoctorDispensingReview } from "./DoctorDispensingReview";

vi.mock("../../transport/native/dispensing", () => ({ reviewDispensingRelease: vi.fn() }));
const read = vi.mocked(reviewDispensingRelease);
beforeEach(() => { read.mockReset(); });

const order = {
  id: "DEMO-ROW-1", medication_request: "DEMO-MR-1", medication: "Demo medication", drug_code: "DEMO-ITEM-1",
  supported: false, dosage: null, period: null, dosage_form: null,
  details: {
    comment: null, interval: null, interval_uom: null, strength: null, strength_uom: null,
    dosage_by_interval: null, number_of_repeats_allowed: null, intent: null, priority: null, update_schedule: null,
  },
};
const other = { ...order, id: "DEMO-ROW-2", medication_request: "DEMO-MR-2", drug_code: "DEMO-ITEM-2" };
const available: LinkedMedications = { state: "available", complete: true, items: [order, other] };
const ready = {
  state: "ready", appointment_number: "DEMO-APT-1", request: "DEMO-MR-1", version: "demo-version",
  medication: "Demo medication", item_code: "DEMO-ITEM-1",
  recipients: ["pharmacy.one@example.test", "pharmacy.two@example.test"],
} as const;
const response = { ...ready, recipients: [...ready.recipients] };
const props: Parameters<typeof DoctorDispensingReview>[0] = {
  appointmentNumber: "DEMO-APT-1", visitScope: "demo-session-1", medications: available,
};
function setup(locale: "en" | "th" = "en", initial: Partial<typeof props> = {}) {
  const renderReview = (updates: Partial<typeof props> = {}) => <LocaleProvider initial={locale}>
    <DoctorDispensingReview {...props} {...initial} {...updates} />
  </LocaleProvider>;
  const { rerender } = render(renderReview());
  return (updates: Partial<typeof props>) => rerender(renderReview(updates));
}
const review = (request = order.medication_request) => screen.getByRole("button", { name: `Review pharmacy access: ${request}` });

it("reads only the selected request on click and shows exact identities, full disclosure and retained access", async () => {
  read.mockResolvedValue(response);
  setup();
  const user = userEvent.setup();
  expect(read).not.toHaveBeenCalled();
  expect(screen.queryByText(ready.recipients[0])).not.toBeInTheDocument();
  await user.click(review());
  const section = screen.getByRole("region", { name: "Pharmacy access preview" });
  expect(await within(section).findByText(ready.recipients[0])).toBeVisible();
  for (const value of [ready.recipients[1], ready.appointment_number, ready.request, ready.version, ready.item_code]) {
    expect(within(section).getByText(value)).toBeVisible();
  }
  expect(within(section).getByText(/entire medication request.*date of birth.*blood group.*phone.*email.*comments/i)).toBeVisible();
  expect(within(section).getByText(/keep read access after dispensing and billing/i)).toBeVisible();
  expect(within(section).getByText(/review only.*does not share/i)).toBeVisible();
  expect(within(section).getAllByRole("button")).toHaveLength(2);
  expect(read).toHaveBeenCalledExactlyOnceWith("DEMO-APT-1", "DEMO-MR-1", expect.any(AbortSignal));
  await user.click(within(section).getByRole("button", { name: /hide preview.*DEMO-MR-1/i }));
  expect(within(section).queryByText(ready.recipients[0])).not.toBeInTheDocument();
});

it("explains the disclosure and no-share boundary in Thai", async () => {
  read.mockResolvedValue(response);
  setup("th");
  const section = screen.getByRole("region", { name: "ตรวจสอบสิทธิ์เข้าถึงของห้องยา" });
  await userEvent.setup().click(within(section).getByRole("button", { name: /ตรวจสอบสิทธิ์ห้องยา.*DEMO-MR-1/ }));
  expect(await within(section).findByText(ready.recipients[0])).toBeVisible();
  expect(within(section).getByText(/ทั้งฉบับ.*วันเกิด.*กรุ๊ปเลือด.*เบอร์โทรศัพท์.*อีเมล.*หมายเหตุ/)).toBeVisible();
  expect(within(section).getByText(/ยังคง.*อ่าน.*หลังจ่ายยาและเรียกเก็บเงิน/)).toBeVisible();
  expect(within(section).getByText(/ตรวจสอบเท่านั้น.*ไม่แชร์/)).toBeVisible();
});

it("does not offer preview for restricted projections or rows missing any exact identity", () => {
  const update = setup("en", { medications: {
    state: "unavailable", complete: false, items: [],
    display_items: [{ id: order.id, medication: order.medication, drug_code: order.drug_code }],
  } });
  expect(screen.queryByRole("region")).not.toBeInTheDocument();
  update({ medications: { ...available, items: [
    { ...order, medication_request: null },
    { ...order, medication: undefined },
    { ...order, drug_code: "" },
  ] } });
  expect(screen.queryByRole("region")).not.toBeInTheDocument();
  expect(read).not.toHaveBeenCalled();
});

it.each([
  { appointment_number: "DEMO-APT-WRONG" },
  { request: "DEMO-MR-WRONG" },
  { medication: "Wrong medication" },
  { item_code: "DEMO-ITEM-WRONG" },
  { state: "unavailable" as const },
])("does not show recipients for a mismatched or unavailable response: %j", async (difference) => {
  read.mockResolvedValue({ ...response, ...difference });
  setup();
  await userEvent.setup().click(review());
  expect(await screen.findByText(/could not load the preview/i)).toBeVisible();
  expect(screen.queryByText(ready.recipients[0])).not.toBeInTheDocument();
});

it("abandons a late response when another row is selected", async () => {
  let resolve!: (value: typeof response) => void;
  read.mockReturnValueOnce(new Promise((done) => { resolve = done; }));
  read.mockResolvedValueOnce({
    ...response, request: "DEMO-MR-2", item_code: "DEMO-ITEM-2", recipients: ["other@example.test"],
  });
  setup();
  const user = userEvent.setup();
  await user.click(review());
  expect(screen.getByRole("status")).toHaveTextContent(/loading/i);
  const firstSignal = read.mock.calls[0]?.[2];
  await user.click(review(other.medication_request));
  expect(firstSignal?.aborted).toBe(true);
  expect(await screen.findByText("other@example.test")).toBeVisible();
  await act(async () => resolve(response));
  expect(screen.queryByText(ready.recipients[0])).not.toBeInTheDocument();
  expect(screen.getByText("other@example.test")).toBeVisible();
});

it.each([
  { visitScope: "demo-session-2" },
  { appointmentNumber: "DEMO-APT-2" },
  { medications: { ...available, items: [{ ...order, medication: "Replacement medication" }, other] } },
])("clears an open preview on a session, visit or row identity change: %j", async (next) => {
  read.mockResolvedValue(response);
  const update = setup();
  await userEvent.setup().click(review());
  expect(await screen.findByText(ready.recipients[0])).toBeVisible();
  update(next);
  expect(screen.queryByText(ready.recipients[0])).not.toBeInTheDocument();
  expect(read).toHaveBeenCalledTimes(1);
});

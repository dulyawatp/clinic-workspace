import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import { checkDispensingRelease, confirmDispensingAuthorization, confirmDispensingRelease, reviewDispensingAuthorization, reviewDispensingRelease } from "../../transport/native/dispensing";
import type { LinkedMedications } from "../../transport/native/linked-encounter";
import { DoctorDispensingReview } from "./DoctorDispensingReview";

const sessionState = vi.hoisted(() => ({
  current: { status: "loading", session: null } as {
    status?: string; session?: unknown; switchWorkspace?: unknown;
  },
}));
vi.mock("../../app/SessionProvider", () => ({ useSession: () => sessionState.current }));

vi.mock("../../transport/native/dispensing", () => ({
  reviewDispensingRelease: vi.fn(), confirmDispensingRelease: vi.fn(), checkDispensingRelease: vi.fn(),
  reviewDispensingAuthorization: vi.fn(), confirmDispensingAuthorization: vi.fn(),
}));
const read = vi.mocked(reviewDispensingRelease);
const confirm = vi.mocked(confirmDispensingRelease);
const check = vi.mocked(checkDispensingRelease);
const readAuthorization = vi.mocked(reviewDispensingAuthorization);
const confirmAuthorization = vi.mocked(confirmDispensingAuthorization);
beforeEach(() => {
  read.mockReset();
  confirm.mockReset();
  check.mockReset();
  readAuthorization.mockReset();
  confirmAuthorization.mockReset();
  sessionState.current = { status: "loading", session: null };
  sessionStorage.clear();
});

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
const readAccessHint = /Choose Confirm read access to grant it to the listed users/;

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
  expect(within(section).getByText(readAccessHint)).toBeVisible();
  expect(confirm).not.toHaveBeenCalled();
  expect(check).not.toHaveBeenCalled();
  expect(read).toHaveBeenCalledExactlyOnceWith("DEMO-APT-1", "DEMO-MR-1", expect.any(AbortSignal));
  await user.click(within(section).getByRole("button", { name: /hide preview.*DEMO-MR-1/i }));
  expect(within(section).queryByText(ready.recipients[0])).not.toBeInTheDocument();
});

const confirmName = "Confirm read access";
const checkName = "Check current access";
const identity = { appointment_number: ready.appointment_number, request: ready.request, version: ready.version };
const evidence = {
  ...identity, medication: ready.medication, item_code: ready.item_code, recipients: [...ready.recipients],
};

const authorization = {
  ...response, quantity: 12, dosage: "DEMO-DOSE", dosage_form: "DEMO-FORM", period: "DEMO-PERIOD",
  comment: "  Demo instructions\n<keep as text>  ", review_token: "a".repeat(64),
};
const authorizationReview = "Review dispensing authorization";
const authorizationConfirm = "Confirm dispensing authorization";
const authorizationStatus = "Check authorization status";

function mockVerifiedAccess() {
  read.mockResolvedValue(response);
  check.mockResolvedValue({ ...identity, state: "access_present" });
}

it.each([
  ["en", "Review pharmacy access", "Check current access", authorizationReview, authorizationConfirm, authorizationStatus,
    "Prescribed quantity", "Medication order comment", "No comment on this medication order.",
    "Pharmacy users with read access", "Authorization recorded. This does not confirm dispensing or delivery.",
    readAccessHint, /If you already confirmed read access.*Check current access.*Do not confirm read access again/],
  ["th", "ตรวจสอบสิทธิ์ห้องยา", "ตรวจสอบสิทธิ์ปัจจุบัน", "ตรวจสอบการอนุญาตจ่ายยา", "ยืนยันการอนุญาตจ่ายยา", "ตรวจสอบสถานะการอนุญาต",
    "จำนวนที่สั่ง", "หมายเหตุในคำสั่งยา", "ไม่มีหมายเหตุในคำสั่งยานี้",
    "ผู้ใช้ในห้องยาที่มีสิทธิ์อ่านแล้ว", "บันทึกการอนุญาตแล้ว ไม่ได้ยืนยันว่าจ่ายยาหรือส่งมอบยาแล้ว",
    /เลือก ยืนยันให้สิทธิ์อ่าน เพื่อให้สิทธิ์แก่ผู้ใช้ที่ระบุ/, /หากยืนยันสิทธิ์อ่านแล้ว.*ตรวจสอบสิทธิ์ปัจจุบัน.*อย่ายืนยันสิทธิ์อ่านซ้ำ/],
] as const)("reviews exact order details and records only on separate fresh read in %s", async (
  locale, shareReview, accessCheck, reviewLabel, confirmLabel, statusLabel, quantityLabel, commentLabel, noComment,
  existingRecipients, recorded, hint, recovery,
) => {
  mockVerifiedAccess();
  readAuthorization.mockResolvedValueOnce(authorization)
    .mockResolvedValueOnce({ ...identity, version: "new-version", state: "recorded" });
  let finish!: () => void;
  confirmAuthorization.mockImplementation(() => new Promise((resolve) => {
    finish = () => resolve({ ...identity, state: "submitted" });
  }));
  setup(locale);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: `${shareReview}: ${order.medication_request}` }));
  expect(screen.queryByRole("button", { name: reviewLabel })).not.toBeInTheDocument();
  await user.click(await screen.findByRole("button", { name: accessCheck }));
  expect(readAuthorization).not.toHaveBeenCalled();
  await user.click(await screen.findByRole("button", { name: reviewLabel }));
  const button = await screen.findByRole<HTMLButtonElement>("button", { name: confirmLabel });
  const panel = within(button.closest("section")!);
  expect(panel.getByText(quantityLabel)).toBeVisible();
  expect(panel.getByRole("heading", { name: existingRecipients })).toBeVisible();
  for (const value of [12, authorization.dosage, authorization.dosage_form, authorization.period,
    ready.medication, ready.item_code, ready.version, ready.request, ready.appointment_number, ...ready.recipients]) {
    expect(panel.getByText(String(value))).toBeVisible();
  }
  expect(panel.getByText(/Demo instructions/).textContent).toBe("  Demo instructions\n<keep as text>  ");
  expect(panel.getByText(commentLabel, { selector: "dt" })).toBeVisible();
  expect(panel.queryByText(noComment)).not.toBeInTheDocument();
  expect(screen.queryByText(authorization.review_token)).not.toBeInTheDocument();
  expect(confirmAuthorization).not.toHaveBeenCalled();
  act(() => { button.click(); button.click(); });
  expect(confirmAuthorization).toHaveBeenCalledExactlyOnceWith(
    { ...evidence, review_token: authorization.review_token }, expect.any(AbortSignal),
  );
  await act(async () => finish());
  expect(readAuthorization).toHaveBeenCalledTimes(1);
  expect(screen.queryByText(recorded)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: confirmLabel })).not.toBeInTheDocument();
  expect(screen.getByText(hint)).toBeVisible();
  expect(screen.getByText(recovery)).toBeVisible();
  await user.click(screen.getByRole("button", { name: statusLabel }));
  expect(await screen.findByText(recorded)).toBeVisible();
  expect(readAuthorization).toHaveBeenLastCalledWith(ready.appointment_number, ready.request, expect.any(AbortSignal));
  expect(confirm).not.toHaveBeenCalled();
  expect(check).toHaveBeenCalledTimes(1);
});

it.each([
  ["en", "Review pharmacy access", checkName, authorizationReview, "Medication order comment", "No comment on this medication order.", ""],
  ["th", "ตรวจสอบสิทธิ์ห้องยา", "ตรวจสอบสิทธิ์ปัจจุบัน", "ตรวจสอบการอนุญาตจ่ายยา", "หมายเหตุในคำสั่งยา", "ไม่มีหมายเหตุในคำสั่งยานี้", " \t\n\u00a0 "],
] as const)("shows localized comment label and fallback for blank comment in %s", async (
  locale, shareReview, accessCheck, reviewLabel, commentLabel, fallback, comment,
) => {
  mockVerifiedAccess();
  readAuthorization.mockResolvedValue({ ...authorization, comment });
  setup(locale);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: `${shareReview}: ${order.medication_request}` }));
  await user.click(await screen.findByRole("button", { name: accessCheck }));
  await user.click(await screen.findByRole("button", { name: reviewLabel }));
  expect(await screen.findByText(commentLabel, { selector: "dt" })).toBeVisible();
  expect(await screen.findByText(fallback)).toBeVisible();
});

it.each([
  { version: "different-version" },
  { medication: "Different medication" },
  { item_code: "DIFFERENT-ITEM" },
  { request: "DIFFERENT-REQUEST" },
  { appointment_number: "DIFFERENT-APPOINTMENT" },
  { recipients: [ready.recipients[0]] },
])("does not disclose or confirm mismatched authorization evidence (%j)", async (changes) => {
  mockVerifiedAccess();
  readAuthorization.mockResolvedValue({ ...authorization, ...changes });
  setup();
  const user = userEvent.setup();
  await user.click(review());
  await user.click(await screen.findByRole("button", { name: checkName }));
  await user.click(await screen.findByRole("button", { name: authorizationReview }));
  expect(await screen.findByText(/could not review dispensing authorization/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: authorizationConfirm })).not.toBeInTheDocument();
  expect(screen.queryByText(/Demo instructions/)).not.toBeInTheDocument();
  expect(confirmAuthorization).not.toHaveBeenCalled();
});

it("keeps a lost authorization status-only across remount, without storing reviewed data", async () => {
  mockVerifiedAccess();
  readAuthorization.mockResolvedValue({ ...authorization, comment: null });
  confirmAuthorization.mockResolvedValue({ state: "unavailable" });
  const view = () => <LocaleProvider initial="en"><DoctorDispensingReview {...props} /></LocaleProvider>;
  const first = render(view());
  const user = userEvent.setup();
  await user.click(review());
  await user.click(await screen.findByRole("button", { name: checkName }));
  await user.click(await screen.findByRole("button", { name: authorizationReview }));
  expect(await screen.findByText("No comment on this medication order.")).toBeVisible();
  await user.click(screen.getByRole("button", { name: authorizationConfirm }));
  expect(await screen.findByText(/authorization outcome unknown/i)).toBeVisible();
  const keys = Object.keys(sessionStorage).filter((item) => item.startsWith("clinic.dispensing.authorization."));
  expect(keys).toHaveLength(1);
  expect(keys[0]).toMatch(/^clinic\.dispensing\.authorization\.[0-9a-f]+$/);
  expect(sessionStorage.getItem(keys[0]!)).toBe("pending");
  first.unmount();
  render(view());
  await user.click(review());
  const status = await screen.findByRole("button", { name: authorizationStatus });
  expect(readAuthorization).toHaveBeenCalledTimes(1);
  await user.click(status); // A fresh ready response cannot reopen confirmation.
  expect(await screen.findByText(/verify authorization manually/i)).toBeVisible();
  expect(screen.queryByRole("button", { name: authorizationConfirm })).not.toBeInTheDocument();
  expect(confirmAuthorization).toHaveBeenCalledTimes(1);
});

it("does not display authorization from a previous appointment", async () => {
  mockVerifiedAccess();
  let finish!: () => void;
  readAuthorization.mockImplementation(() => new Promise((resolve) => {
    finish = () => resolve(authorization);
  }));
  const update = setup();
  const user = userEvent.setup();
  await user.click(review());
  await user.click(await screen.findByRole("button", { name: checkName }));
  await user.click(await screen.findByRole("button", { name: authorizationReview }));
  const signal = readAuthorization.mock.calls[0]![2];
  update({ appointmentNumber: "DEMO-APT-NEXT" });
  expect(signal.aborted).toBe(true);
  await act(async () => finish());
  expect(screen.queryByRole("button", { name: authorizationConfirm })).not.toBeInTheDocument();
  expect(screen.queryByText(/Demo instructions/)).not.toBeInTheDocument();
});

it("submits exact reviewed evidence once on rapid explicit clicks, then checks separately", async () => {
  read.mockResolvedValue(response);
  let finish!: () => void;
  confirm.mockReturnValue(new Promise((resolve) => {
    finish = () => resolve({ ...identity, state: "submitted" });
  }));
  check.mockResolvedValue({ ...identity, state: "access_present" });
  setup();
  expect(screen.queryByRole("button", { name: confirmName })).not.toBeInTheDocument();
  const user = userEvent.setup();
  await user.click(review());
  const button = await screen.findByRole<HTMLButtonElement>("button", { name: confirmName });
  expect(confirm).not.toHaveBeenCalled();
  act(() => { button.click(); button.click(); });
  expect(confirm).toHaveBeenCalledExactlyOnceWith(evidence, expect.any(AbortSignal));
  expect(check).not.toHaveBeenCalled();
  await act(async () => finish());
  expect(screen.getByRole("status")).toHaveTextContent("Confirmation submitted");
  expect(screen.getByText(readAccessHint)).toBeVisible();
  expect(screen.queryByRole("button", { name: confirmName })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: checkName }));
  expect(check).toHaveBeenCalledExactlyOnceWith(evidence, expect.any(AbortSignal));
  expect(screen.getByRole("status")).toHaveTextContent("Read access is present for the reviewed recipients.");
});

it("locks an uncertain order through hide, a fresh preview version, and remount without storing reviewed data", async () => {
  read.mockResolvedValue(response);
  confirm.mockRejectedValue(new TypeError("Lost response"));
  check.mockResolvedValue({ ...identity, version: "new-version", state: "manual_review" });
  const view = () => <LocaleProvider initial="en"><DoctorDispensingReview {...props} /></LocaleProvider>;
  const mounted = render(view());
  const user = userEvent.setup();
  await user.click(review());
  await user.click(await screen.findByRole("button", { name: confirmName }));
  expect(await screen.findByText("Submission outcome unknown. Do not resend.")).toBeVisible();
  expect(screen.queryByRole("button", { name: confirmName })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Hide preview/ }));
  await user.click(review());
  expect(await screen.findByRole("button", { name: checkName })).toBeVisible();
  expect(screen.queryByRole("button", { name: confirmName })).not.toBeInTheDocument();
  mounted.unmount();
  expect(JSON.stringify(sessionStorage)).not.toMatch(/DEMO-|example\.test|demo-version|Demo medication/);
  read.mockResolvedValue({ ...response, version: "new-version" });
  render(view());
  await user.click(review());
  await user.click(await screen.findByRole("button", { name: checkName }));
  expect(check).toHaveBeenCalledExactlyOnceWith({ ...evidence, version: "new-version" }, expect.any(AbortSignal));
  expect(await screen.findByText("Could not verify access. Check manually. Do not resend.")).toBeVisible();
  expect(screen.queryByRole("button", { name: confirmName })).not.toBeInTheDocument();
  read.mockResolvedValue({ ...response, request: other.medication_request, item_code: other.drug_code });
  await user.click(review(other.medication_request));
  expect(await screen.findByRole("button", { name: confirmName })).toBeVisible();
  expect(confirm).toHaveBeenCalledTimes(1);
});

it("offers Thai status-only recovery in a fresh session without submitting", async () => {
  read.mockResolvedValue(response);
  check.mockResolvedValue({ ...identity, state: "access_present" });
  setup("th");
  const user = userEvent.setup();
  expect(screen.getByText(/หากยืนยันสิทธิ์อ่านแล้วหรือไม่แน่ใจว่าให้สิทธิ์สำเร็จหรือไม่/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: /ตรวจสอบสิทธิ์ห้องยา.*DEMO-MR-1/ }));
  expect(await screen.findByRole("button", { name: "ยืนยันให้สิทธิ์อ่าน" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "ตรวจสอบสิทธิ์ปัจจุบัน" }));
  expect(await screen.findByText("พบสิทธิ์อ่านของผู้รับตามรายการที่ตรวจสอบ")).toBeVisible();
  expect(screen.queryByRole("button", { name: "ยืนยันให้สิทธิ์อ่าน" })).not.toBeInTheDocument();
  expect(confirm).not.toHaveBeenCalled();
});

it("keeps a fresh check-only order status-only after manual review and remount, without replaying the check", async () => {
  read.mockResolvedValue(response);
  check.mockResolvedValue({ ...identity, state: "manual_review" });
  const view = () => <LocaleProvider initial="en"><DoctorDispensingReview {...props} /></LocaleProvider>;
  const mounted = render(view());
  const user = userEvent.setup();
  await user.click(review());
  expect(await screen.findByRole("button", { name: confirmName })).toBeVisible();
  await user.click(screen.getByRole("button", { name: checkName }));
  expect(await screen.findByText("Could not verify access. Check manually. Do not resend.")).toBeVisible();
  expect(screen.queryByRole("button", { name: confirmName })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: checkName })).not.toBeInTheDocument();
  mounted.unmount();
  render(view());
  await user.click(review());
  expect(await screen.findByRole("button", { name: checkName })).toBeEnabled();
  expect(screen.queryByRole("button", { name: confirmName })).not.toBeInTheDocument();
  expect(check).toHaveBeenCalledExactlyOnceWith(evidence, expect.any(AbortSignal));
  expect(confirm).not.toHaveBeenCalled();
});

it("does not submit when writing the pending marker throws but still allows explicit readback", async () => {
  // Use a distinct order scope so its in-memory recovery marker cannot affect other tests.
  const appointmentNumber = "DEMO-APT-STORAGE-FAILURE";
  const changedIdentity = { ...identity, appointment_number: appointmentNumber };
  read.mockResolvedValue({ ...response, ...changedIdentity });
  check.mockResolvedValue({ ...changedIdentity, state: "manual_review" });
  const setItem = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new DOMException("Storage limit reached", "QuotaExceededError");
  });
  const view = () => <LocaleProvider initial="en"><DoctorDispensingReview {...props} appointmentNumber={appointmentNumber} /></LocaleProvider>;
  try {
    const mounted = render(view());
    const user = userEvent.setup();
    await user.click(review());
    await user.click(await screen.findByRole("button", { name: confirmName }));
    expect(setItem).toHaveBeenCalledTimes(1);
    expect(confirm).not.toHaveBeenCalled();
    expect(check).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: confirmName })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: checkName }));
    expect(await screen.findByText("Could not verify access. Check manually. Do not resend.")).toBeVisible();
    mounted.unmount();
    render(view());
    await user.click(review());
    expect(await screen.findByRole("button", { name: checkName })).toBeEnabled();
    expect(screen.queryByRole("button", { name: confirmName })).not.toBeInTheDocument();
    expect(check).toHaveBeenCalledExactlyOnceWith({ ...evidence, ...changedIdentity }, expect.any(AbortSignal));
    expect(confirm).not.toHaveBeenCalled();
  } finally {
    setItem.mockRestore();
  }
});

it("treats a changed version as uncertain and ignores a late result after a session change", async () => {
  read.mockResolvedValue(response);
  confirm.mockResolvedValue({ ...identity, version: "mismatch", state: "submitted" });
  let finish!: () => void;
  check.mockReturnValue(new Promise((resolve) => {
    finish = () => resolve({ ...identity, state: "access_present" });
  }));
  const update = setup();
  const user = userEvent.setup();
  await user.click(review());
  await user.click(await screen.findByRole("button", { name: confirmName }));
  expect(await screen.findByText("Submission outcome unknown. Do not resend.")).toBeVisible();
  await user.click(screen.getByRole("button", { name: checkName }));
  const signal = check.mock.calls[0]![1];
  update({ visitScope: "new-session" });
  expect(signal.aborted).toBe(true);
  await act(async () => finish());
  expect(screen.queryByText(/Read access is present/)).not.toBeInTheDocument();
  expect(screen.queryByText(ready.recipients[0])).not.toBeInTheDocument();
  await user.click(review());
  expect(await screen.findByRole("button", { name: checkName })).toBeVisible();
  expect(screen.queryByRole("button", { name: confirmName })).not.toBeInTheDocument();
});

it("keeps an in-flight confirmation status-only after unmount, even if the late reply says submitted", async () => {
  read.mockResolvedValue(response);
  let finish!: () => void;
  confirm.mockReturnValue(new Promise((resolve) => {
    finish = () => resolve({ ...identity, state: "submitted" });
  }));
  const view = () => <LocaleProvider initial="en"><DoctorDispensingReview {...props} /></LocaleProvider>;
  const mounted = render(view());
  const user = userEvent.setup();
  await user.click(review());
  await user.click(await screen.findByRole("button", { name: confirmName }));
  expect(screen.getByRole("status")).toHaveTextContent("Submitting confirmation");
  mounted.unmount();
  expect(confirm.mock.calls[0]?.[1].aborted).toBe(true);
  render(view());
  await user.click(review());
  expect(await screen.findByRole("button", { name: checkName })).toBeVisible();
  await act(async () => finish());
  expect(screen.queryByText("Confirmation submitted")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: confirmName })).not.toBeInTheDocument();
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(check).not.toHaveBeenCalled();
});

it("explains the disclosure and no-share boundary in Thai", async () => {
  read.mockResolvedValue(response);
  setup("th");
  const section = screen.getByRole("region", { name: "ตรวจสอบสิทธิ์เข้าถึงของห้องยา" });
  await userEvent.setup().click(within(section).getByRole("button", { name: /ตรวจสอบสิทธิ์ห้องยา.*DEMO-MR-1/ }));
  expect(await within(section).findByText(ready.recipients[0])).toBeVisible();
  expect(within(section).getByText(/ทั้งฉบับ.*วันเกิด.*กรุ๊ปเลือด.*เบอร์โทรศัพท์.*อีเมล.*หมายเหตุ/)).toBeVisible();
  expect(within(section).getByText(/ยังคง.*อ่าน.*หลังจ่ายยาและเรียกเก็บเงิน/)).toBeVisible();
  expect(within(section).getByText(/การเปิดตัวอย่างนี้ไม่ให้สิทธิ์อ่านคำสั่งยา/)).toBeVisible();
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
  expect(screen.queryByRole("button", { name: confirmName })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: checkName })).not.toBeInTheDocument();
  expect(confirm).not.toHaveBeenCalled();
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

const recordedVersion = "2026-12-20 06:30:00.000001";
const eligibleSession = {
  mode: "live", sessionEpoch: "epoch", user: { id: "native|doc", displayName: "Dr", roles: ["DOC"] },
  capabilities: {}, eligibleWorkspaces: ["DOC", "PHA"],
};
const shortcutCopy = {
  en: {
    review: "Review pharmacy access", check: checkName, authReview: authorizationReview,
    confirm: authorizationConfirm, status: authorizationStatus,
    submitted: "Authorization submitted. Check its current status before relying on it.",
    recorded: "Authorization recorded. This does not confirm dispensing or delivery.",
    open: "Open in Pharmacy", denied: "Could not open this order in Pharmacy.", hide: "Hide preview",
  },
  th: {
    review: "ตรวจสอบสิทธิ์ห้องยา", check: "ตรวจสอบสิทธิ์ปัจจุบัน", authReview: "ตรวจสอบการอนุญาตจ่ายยา",
    confirm: "ยืนยันการอนุญาตจ่ายยา", status: "ตรวจสอบสถานะการอนุญาต",
    submitted: "ส่งการอนุญาตแล้ว โปรดตรวจสอบสถานะก่อนดำเนินการต่อ",
    recorded: "บันทึกการอนุญาตแล้ว ไม่ได้ยืนยันว่าจ่ายยาหรือส่งมอบยาแล้ว",
    open: "เปิดในห้องยา", denied: "ไม่สามารถเปิดคำสั่งยาในห้องยาได้", hide: "ซ่อนข้อมูลที่ตรวจสอบ",
  },
} as const;

async function submitAuthorization(locale: "en" | "th" = "en") {
  const copy = shortcutCopy[locale];
  mockVerifiedAccess();
  readAuthorization.mockResolvedValueOnce(authorization)
    .mockResolvedValueOnce({ ...identity, version: recordedVersion, state: "recorded" });
  confirmAuthorization.mockResolvedValue({ ...identity, state: "submitted" });
  setup(locale);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: `${copy.review}: ${order.medication_request}` }));
  await user.click(await screen.findByRole("button", { name: copy.check }));
  await user.click(await screen.findByRole("button", { name: copy.authReview }));
  await user.click(await screen.findByRole("button", { name: copy.confirm }));
  expect(await screen.findByText(copy.submitted)).toBeVisible();
  return { user, copy };
}

it.each(["en", "th"] as const)(
  "offers the localized pharmacy shortcut only after a fresh recorded authorization in %s", async (locale) => {
    const switchWorkspace = vi.fn(async () => {});
    sessionState.current = { status: "authenticated", session: eligibleSession, switchWorkspace };
    const { user, copy } = await submitAuthorization(locale);
    const shortcutName = `${copy.open}: ${order.medication_request}`;
    expect(screen.queryByRole("button", { name: shortcutName })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: copy.status }));
    expect(await screen.findByText(copy.recorded)).toBeVisible();
    await user.click(screen.getByRole("button", { name: shortcutName }));
    expect(switchWorkspace).toHaveBeenCalledExactlyOnceWith("PHA", {
      request: order.medication_request, version: recordedVersion,
    });
    expect(confirm).not.toHaveBeenCalled();
    expect(check).toHaveBeenCalledTimes(1);
    expect(confirmAuthorization).toHaveBeenCalledTimes(1);
    expect(readAuthorization).toHaveBeenCalledTimes(2);
    await user.click(screen.getByRole("button", { name: `${copy.hide}: ${order.medication_request}` }));
    expect(screen.queryByRole("button", { name: shortcutName })).not.toBeInTheDocument();
  },
);

it.each([
  ["anonymous", { status: "anonymous", session: null, switchWorkspace: vi.fn() }],
  ["a doctor without eligible PHA", {
    status: "authenticated", session: { ...eligibleSession, eligibleWorkspaces: ["DOC"] }, switchWorkspace: vi.fn(),
  }],
  ["a fixture session", {
    status: "authenticated", session: { ...eligibleSession, mode: "fixture" }, switchWorkspace: vi.fn(),
  }],
  ["an unavailable switch", { status: "authenticated", session: eligibleSession }],
  ["an active PHA role", {
    status: "authenticated",
    session: { ...eligibleSession, user: { ...eligibleSession.user, roles: ["PHA"] }, eligibleWorkspaces: ["DOC", "PHA"] },
    switchWorkspace: vi.fn(),
  }],
  ["a non-doctor active role", {
    status: "authenticated",
    session: { ...eligibleSession, user: { ...eligibleSession.user, roles: ["REC"] }, eligibleWorkspaces: ["DOC", "REC", "PHA"] },
    switchWorkspace: vi.fn(),
  }],
] as const)("does not offer the pharmacy shortcut for %s", async (_label, value) => {
  sessionState.current = value as typeof sessionState.current;
  const { user, copy } = await submitAuthorization("en");
  await user.click(screen.getByRole("button", { name: copy.status }));
  expect(await screen.findByText(copy.recorded)).toBeVisible();
  expect(screen.queryByRole("button", { name: /Open in Pharmacy/ })).not.toBeInTheDocument();
});

it("sends one exact switch request and reports a denied pharmacy switch without writing", async () => {
  let reject!: (error: Error) => void;
  const switchWorkspace = vi.fn(() => new Promise<void>((_resolve, fail) => { reject = fail; }));
  sessionState.current = { status: "authenticated", session: eligibleSession, switchWorkspace };
  const { user, copy } = await submitAuthorization("en");
  await user.click(screen.getByRole("button", { name: copy.status }));
  await screen.findByText(copy.recorded);
  const button = screen.getByRole<HTMLButtonElement>("button", {
    name: `${copy.open}: ${order.medication_request}`,
  });
  act(() => { button.click(); button.click(); });
  expect(switchWorkspace).toHaveBeenCalledExactlyOnceWith("PHA", {
    request: order.medication_request, version: recordedVersion,
  });
  await act(async () => reject(new Error("denied")));
  expect(await screen.findByText(copy.denied)).toBeVisible();
  expect(confirm).not.toHaveBeenCalled();
  expect(check).toHaveBeenCalledTimes(1);
  expect(confirmAuthorization).toHaveBeenCalledTimes(1);
});

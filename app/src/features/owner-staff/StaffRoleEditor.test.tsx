import { fireEvent, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { confirmNativeOwnerRoleAssignment, loadNativeOwnerRoleAssignment } from "../../transport/native/owner-staff";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { OwnerStaffRoute } from "./OwnerStaffPage";
import { StaffRoleReceipt } from "./StaffRoleEditor";

const api = "http://localhost:5173/api/method/clinic_ui.api.owner_staff";
const capability = "write.owner.staff.role_assignment";
const marker = 'clinic.ownerStaff.assignmentReview:["native-epoch","native|mgr"]';
const staff = [
  { userId: "ari@example.test", displayName: "Ari", roles: ["ADM"], editable: false, protectedReason: "privileged_account" },
  { userId: "jo@example.test", displayName: "Jo", roles: ["MGR"], editable: true, protectedReason: null },
].map((row) => ({ ...row, enabled: true, onboardingStatus: null, version: "v1" }));
const currentRoles = ["Healthcare Administrator (Clinic)", "Unrelated membership"];
const role = "Clinic Clinical Master Maintainer";
const key = "CLINICAL_MASTER_MAINTAINER";
const choice = { key, role, label: role };
const get = screen.getByTestId;
const find = screen.findByTestId;
const query = screen.queryByTestId;

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
});

afterEach(() => {
  vi.unstubAllEnvs();
  localStorage.removeItem(LOCALE_KEY);
  sessionStorage.removeItem(marker);
});

function mount(state?: string, staffRows = staff) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession(
    "MGR", {}, state === "enabled" ? ["list", "roles"] : ["list"],
    state === "enabled" ? ["reviewed"] : undefined,
  )));
  server.use(http.get(`${api}.list_staff`, () => HttpResponse.json({
    message: { staff: staffRows, start: 0, pageSize: 25, hasMore: false, capabilities: state ? { [capability]: state } : {} },
  })));
  return renderWithFixtures(<RequireSession><OwnerStaffRoute /></RequireSession>, {
    path: ROUTES.ownerStaff,
    role: "MGR",
  });
}

function openTarget(index = 0) {
  fireEvent.click(within(screen.getAllByTestId("owner-staff-row")[index]!).getByTestId("owner-staff-edit-roles"));
}

function options(additions: unknown = [choice], receipt?: string | null, roles = currentRoles) {
  let reads = 0;
  server.use(http.post(`${api}.role_assignment_options`, async ({ request }) => {
    const body = await request.json() as { user_id: string };
    reads++;
    return HttpResponse.json({ message: {
      userId: body.user_id, version: `v${reads}`, reviewId: receipt === undefined ? `opaque-${reads}` : receipt, currentRoles: roles, allowedAdditions: additions,
    } });
  }));
}

async function review() {
  fireEvent.click(await screen.findByRole("checkbox", { name: role }));
  fireEvent.click(get("owner-staff-role-review"));
}

it("issues a preview with a session-bound CSRF POST and only user_id in the JSON body", async () => {
  const userId = staff[0]!.userId;
  const observed = vi.fn();
  server.use(http.post(`${api}.role_assignment_options`, async ({ request }) => {
    observed({
      query: new URL(request.url).search,
      body: await request.json(),
      csrf: request.headers.get("X-Frappe-CSRF-Token"),
      type: request.headers.get("content-type"),
      workspace: request.headers.get("X-Clinic-Workspace"),
      epoch: request.headers.get("X-Clinic-Session-Epoch"),
      credentials: request.credentials,
    });
    return HttpResponse.json({
      message: { userId, version: "v1", reviewId: "opaque-1", currentRoles, allowedAdditions: [choice] },
    });
  }));
  mount("enabled");
  await find("owner-staff-list");
  openTarget();
  expect(await screen.findByRole("checkbox", { name: role })).toBeVisible();
  expect(observed).toHaveBeenCalledExactlyOnceWith({
    query: "", body: { user_id: userId }, csrf: "native-csrf", type: "application/json",
    workspace: "MGR", epoch: expect.any(String), credentials: "same-origin",
  });
});

it("refuses to issue a preview when the native CSRF token is missing", async () => {
  mount("enabled");
  await find("owner-staff-list");
  clearNativeCsrfToken();
  const fetch = vi.spyOn(globalThis, "fetch");
  try {
    await expect(loadNativeOwnerRoleAssignment(staff[0]!.userId, new AbortController().signal))
      .rejects.toMatchObject({ code: "AUTH_EXPIRED" });
    expect(fetch).not.toHaveBeenCalled();
  } finally {
    fetch.mockRestore();
  }
});

it.each([[401, "AUTH_EXPIRED"], [403, "FORBIDDEN"], [503, "UPSTREAM_UNAVAILABLE"]] as const)(
  "maps preview POST status %i to %s without replaying the preview",
  async (status, code) => {
    const issue = vi.fn();
    server.use(http.post(`${api}.role_assignment_options`, () => {
      issue();
      return new HttpResponse(null, { status });
    }));
    mount("enabled");
    await find("owner-staff-list");
    await expect(loadNativeOwnerRoleAssignment(staff[0]!.userId, new AbortController().signal))
      .rejects.toMatchObject({ code });
    expect(issue).toHaveBeenCalledTimes(1);
  },
);

it.each([undefined, "blocked_unverified", "read_only"])(
  "does not give MGR a grant action without the bootstrap roles action (list marker %s)",
  async (state) => {
    mount(state);
    expect(await find("owner-staff-list")).toBeVisible();
    expect(query("owner-staff-edit-roles")).not.toBeInTheDocument();
  },
);

it("reviews only additive changes for an ordinary ADM target and shows native-confirmed additions", async () => {
  options([
    choice,
    { key: "NUR", role: "Nurse", label: "Nurse" },
    { key: "MGR", role: "Clinic Manager", label: "Clinic Manager" },
    { key: "MGR", role: "System Manager", label: "System Manager" },
    { key: "ADM", role: "Owner", label: "Owner" },
    { key: "UNREVIEWED", role: "Unreviewed role", label: "Unreviewed role" },
  ]);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: staff[0]?.userId, afterRoles: [...currentRoles, role], added: [role], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled");
  await find("owner-staff-list");
  openTarget();
  expect(await screen.findByText(currentRoles[1]!)).toBeVisible();
  expect(screen.getAllByRole("checkbox")).toHaveLength(1);
  expect(query("owner-staff-role-save")).not.toBeInTheDocument();
  await review();
  expect(within(get("owner-staff-role-delta")).getByText(role)).toBeVisible();
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  expect(within(await find("owner-staff-role-result")).getAllByText(role)).toHaveLength(2);
  expect(writes).toEqual([{ userId: staff[0]?.userId, version: "v1", reviewId: "opaque-1", additions: [key] }]);
  expect(sessionStorage.getItem(marker)).toBeNull();
});

const reader = { key: "REC_PATIENT_READER", role: "Clinic Reception Patient Reader" };
const creator = { key: "REC_PATIENT_CREATOR", role: "Clinic Reception Patient Creator" };

it("offers Editor separately and confirms it without granting Reader or Creator", async () => {
  const [staffMember] = staff;
  if (!staffMember) throw new Error("Missing staff fixture");
  const target = { ...staffMember, roles: ["REC"] };
  const editor = { key: "REC_PATIENT_EDITOR", role: "Clinic Reception Patient Editor" };
  const roles = ["Healthcare Administrator"];
  options([reader, creator, editor].map((entry) => ({ ...entry, label: entry.role })), undefined, roles);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, editor.role], added: [editor.role], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const box = await screen.findByRole("checkbox", { name: editor.role });
  expect(box).not.toBeChecked();
  expect(screen.getByRole("checkbox", { name: reader.role })).not.toBeChecked();
  expect(screen.getByRole("checkbox", { name: creator.role })).not.toBeChecked();
  fireEvent.click(box);
  fireEvent.click(get("owner-staff-role-review"));
  expect(within(get("owner-staff-role-delta")).getByRole("listitem")).toHaveTextContent(editor.role);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-result")).toBeVisible();
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: [editor.key],
  }]);
});

it.each([
  { name: "Reader only", selected: [reader] },
  { name: "Creator only", selected: [creator] },
  { name: "both", selected: [reader, creator] },
])("confirms exactly the selected Reception grants ($name)", async ({ selected }) => {
  const target = { ...staff[0]!, roles: ["REC"] };
  const roles = ["Healthcare Administrator"];
  options([reader, creator].map((entry) => ({ ...entry, label: entry.role })), undefined, roles);
  const added = selected.map((entry) => entry.role);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, ...added], added, removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  expect(await screen.findByRole("checkbox", { name: reader.role })).not.toBeChecked();
  expect(screen.getByRole("checkbox", { name: creator.role })).not.toBeChecked();
  expect(get("owner-staff-role-review")).toBeDisabled();
  for (const entry of selected) fireEvent.click(screen.getByRole("checkbox", { name: entry.role }));
  expect(query("owner-staff-role-save")).not.toBeInTheDocument();
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-review"));
  const delta = within(get("owner-staff-role-delta"));
  expect(delta.getAllByRole("listitem").map((item) => item.textContent)).toEqual(added);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-result")).toBeVisible();
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: selected.map((entry) => entry.key),
  }]);
});

it("offers Batch Reader independently without resending existing Pharmacy grants", async () => {
  const target = { ...staff[0]!, roles: ["PHA"] };
  const roles = ["Stock Manager", "Clinic Pharmacy Batch Creator", "Clinic Pharmacy Purchasing"];
  const batchReader = "Clinic Pharmacy Batch Reader";
  options([
    { key: "PHA_BATCH_CREATOR", role: roles[1]! },
    { key: "PHA_PURCHASING", role: roles[2]! },
    { key: "PHA_BATCH_READER", role: batchReader },
  ].map(entry => ({ ...entry, label: entry.role })), undefined, roles);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, batchReader], added: [batchReader], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const box = await screen.findByRole("checkbox", { name: batchReader });
  expect(box).not.toBeChecked();
  expect(screen.getAllByRole("checkbox")).toHaveLength(1);
  fireEvent.click(box);
  fireEvent.click(get("owner-staff-role-review"));
  expect(within(get("owner-staff-role-delta")).getByRole("listitem")).toHaveTextContent(batchReader);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-result")).toBeVisible();
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: ["PHA_BATCH_READER"],
  }]);
});

it("offers Payment Method Selector independently without resending existing Pharmacy grants", async () => {
  const target = { ...staff[0]!, roles: ["PHA"] };
  const roles = ["Stock Manager", "Clinic Pharmacy Purchasing", "Clinic Pharmacy Batch Creator", "Clinic Pharmacy Batch Reader"];
  const selector = "Clinic Pharmacy Payment Method Selector";
  options([
    { key: "PHA", role: roles[0]! },
    { key: "PHA_PURCHASING", role: roles[1]! },
    { key: "PHA_BATCH_CREATOR", role: roles[2]! },
    { key: "PHA_BATCH_READER", role: roles[3]! },
    { key: "PHA_PAYMENT_METHOD_SELECTOR", role: selector },
  ].map(entry => ({ ...entry, label: entry.role })), undefined, roles);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, selector], added: [selector], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const box = await screen.findByRole("checkbox", { name: selector });
  expect(box).not.toBeChecked();
  expect(screen.getAllByRole("checkbox")).toHaveLength(1);
  expect(get("owner-staff-role-review")).toBeDisabled();
  fireEvent.click(box);
  fireEvent.click(get("owner-staff-role-review"));
  expect(within(get("owner-staff-role-delta")).getByRole("listitem")).toHaveTextContent(selector);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-result")).toBeVisible();
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: ["PHA_PAYMENT_METHOD_SELECTOR"],
  }]);
});
it("offers Account Reader independently without resending existing Pharmacy grants", async () => {
  const target = { ...staff[0]!, roles: ["PHA"] };
  const existing = [
    { key: "PHA", role: "Stock Manager" },
    { key: "PHA_PURCHASING", role: "Clinic Pharmacy Purchasing" },
    { key: "PHA_BATCH_CREATOR", role: "Clinic Pharmacy Batch Creator" },
    { key: "PHA_BATCH_READER", role: "Clinic Pharmacy Batch Reader" },
    { key: "PHA_PAYMENT_METHOD_SELECTOR", role: "Clinic Pharmacy Payment Method Selector" },
  ];
  const roles = existing.map(entry => entry.role);
  const accountReader = "Clinic Pharmacy Account Reader";
  options([
    ...existing,
    { key: "PHA_ACCOUNT_READER", role: accountReader },
  ].map(entry => ({ ...entry, label: entry.role })), undefined, roles);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, accountReader], added: [accountReader], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const box = await screen.findByRole("checkbox", { name: accountReader });
  expect(box).not.toBeChecked();
  expect(screen.getAllByRole("checkbox")).toHaveLength(1);
  expect(get("owner-staff-role-review")).toBeDisabled();
  fireEvent.click(box);
  fireEvent.click(get("owner-staff-role-review"));
  expect(within(get("owner-staff-role-delta")).getByRole("listitem")).toHaveTextContent(accountReader);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-result")).toBeVisible();
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: ["PHA_ACCOUNT_READER"],
  }]);
});
const cashierSelector = {
  key: "CAS_CUSTOMER_SELECTOR",
  role: "Clinic Cashier Customer Selector",
  label: "Clinic Cashier Customer Selector",
};

it.each([
  { locale: "en", reviewLabel: "Review additions", deltaTitle: "Roles to add" },
  { locale: "th", reviewLabel: "ตรวจสอบรายการ", deltaTitle: "บทบาทที่จะเพิ่ม" },
])("confirms only the separate Cashier Customer Selector grant in $locale", async ({ locale, reviewLabel, deltaTitle }) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const target = { ...staff[0]!, roles: ["CAS"] };
  const roles = ["Clinic Cashier"];
  options([{ key: "CAS", role: roles[0]!, label: roles[0]! }, cashierSelector], undefined, roles);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, cashierSelector.role], added: [cashierSelector.role], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const box = await screen.findByRole("checkbox", { name: cashierSelector.role });
  const reviewButton = screen.getByRole("button", { name: reviewLabel });
  expect(box).not.toBeChecked();
  expect(screen.getAllByRole("checkbox")).toEqual([box]);
  expect(reviewButton).toBeDisabled();
  fireEvent.click(box);
  expect(query("owner-staff-role-save")).not.toBeInTheDocument();
  fireEvent.click(reviewButton);
  const delta = within(get("owner-staff-role-delta"));
  expect(delta.getByRole("heading", { name: deltaTitle })).toBeVisible();
  expect(delta.getByRole("listitem")).toHaveTextContent(cashierSelector.role);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-result")).toBeVisible();
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: ["CAS_CUSTOMER_SELECTOR"],
  }]);
});

it.each([
  { name: "server withholds it for exact Cashier", existing: "Clinic Cashier", offered: false },
  { name: "server withholds it for a similarly named role", existing: "Clinic Cashier Assistant", offered: false },
  { name: "target already holds it", existing: cashierSelector.role, offered: true },
])("does not offer Cashier Customer Selector when $name", async ({ existing, offered }) => {
  options(offered ? [cashierSelector] : [], undefined, [existing]);
  mount("enabled", [{ ...staff[0]!, roles: ["CAS"] }]);
  await find("owner-staff-list");
  openTarget();
  expect(await find("owner-staff-role-empty")).toBeVisible();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
});

it("confirms only Cashier Item Reader when the offered Customer Selector is already held", async () => {
  const target = { ...staff[0]!, roles: ["CAS"] };
  const roles = ["Clinic Cashier", cashierSelector.role];
  const itemReader = "Clinic Cashier Item Reader";
  options([
    cashierSelector,
    { key: "CAS_ITEM_READER", role: itemReader, label: itemReader },
  ], undefined, roles);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, itemReader], added: [itemReader], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const box = await screen.findByRole("checkbox", { name: itemReader });
  expect(box).not.toBeChecked();
  expect(screen.getAllByRole("checkbox")).toEqual([box]);
  expect(get("owner-staff-role-review")).toBeDisabled();
  fireEvent.click(box);
  expect(query("owner-staff-role-save")).not.toBeInTheDocument();
  fireEvent.click(get("owner-staff-role-review"));
  expect(within(get("owner-staff-role-delta")).getByRole("listitem")).toHaveTextContent(itemReader);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-result")).toBeVisible();
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: ["CAS_ITEM_READER"],
  }]);
});

it("confirms only Cashier Account Selector when both other offered supplements are already held", async () => {
  const target = { ...staff[0]!, roles: ["CAS"] };
  const itemReader = "Clinic Cashier Item Reader";
  const accountSelector = "Clinic Cashier Account Selector";
  const roles = ["Clinic Cashier", cashierSelector.role, itemReader];
  options([
    cashierSelector,
    { key: "CAS_ITEM_READER", role: itemReader, label: itemReader },
    { key: "CAS_ACCOUNT_SELECTOR", role: accountSelector, label: accountSelector },
  ], undefined, roles);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, accountSelector], added: [accountSelector], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const box = await screen.findByRole("checkbox", { name: accountSelector });
  expect(box).not.toBeChecked();
  expect(screen.getAllByRole("checkbox")).toEqual([box]);
  expect(get("owner-staff-role-review")).toBeDisabled();
  fireEvent.click(box);
  expect(query("owner-staff-role-save")).not.toBeInTheDocument();
  fireEvent.click(get("owner-staff-role-review"));
  expect(within(get("owner-staff-role-delta")).getByRole("listitem")).toHaveTextContent(accountSelector);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-result")).toBeVisible();
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: ["CAS_ACCOUNT_SELECTOR"],
  }]);
});

const invoicePoster = { key: "CAS_INVOICE_POSTER", role: "Clinic Cashier Invoice Poster" };
const paymentPoster = { key: "CAS_PAYMENT_POSTER", role: "Clinic Cashier Payment Poster" };

it.each([
  { name: "Invoice only", selected: [invoicePoster] },
  { name: "Payment only", selected: [paymentPoster] },
  { name: "both", selected: [invoicePoster, paymentPoster] },
])("confirms only the selected Cashier posting grants ($name)", async ({ selected }) => {
  const target = { ...staff[0]!, roles: ["CAS"] };
  const held = [
    cashierSelector,
    { key: "CAS_ITEM_READER", role: "Clinic Cashier Item Reader" },
    { key: "CAS_ACCOUNT_SELECTOR", role: "Clinic Cashier Account Selector" },
  ];
  const roles = ["Clinic Cashier", ...held.map(({ role }) => role)];
  options([...held, invoicePoster, paymentPoster].map((entry) => ({ ...entry, label: entry.role })), undefined, roles);
  const added = selected.map(({ role }) => role);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, ...added], added, removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const invoice = await screen.findByRole("checkbox", { name: invoicePoster.role });
  const payment = screen.getByRole("checkbox", { name: paymentPoster.role });
  expect(invoice).not.toBeChecked();
  expect(payment).not.toBeChecked();
  expect(screen.getAllByRole("checkbox")).toHaveLength(2);
  expect(get("owner-staff-role-review")).toBeDisabled();
  for (const entry of selected) fireEvent.click(screen.getByRole("checkbox", { name: entry.role }));
  expect(query("owner-staff-role-save")).not.toBeInTheDocument();
  fireEvent.click(get("owner-staff-role-review"));
  const delta = within(get("owner-staff-role-delta"));
  expect(delta.getAllByRole("listitem").map((item) => item.textContent)).toEqual(added);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-result")).toBeVisible();
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: selected.map(({ key }) => key),
  }]);
});

it.each([
  ["en", "Clinic Cashier Own Payment Printer", /grants Read and Print for Payment Entries the cashier created/, /Existing permissions from other roles still apply/],
  ["th", "แคชเชียร์คลินิก: พิมพ์รายการรับชำระเงินของตนเอง", /ให้สิทธิ์แคชเชียร์ดูและพิมพ์รายการรับชำระเงิน \(Payment Entry\) ที่ตนเองสร้าง/, /สิทธิ์เดิมจากบทบาทอื่นยังคงมีผล/],
] as const)("reviews only the opt-in own Payment Entry printer in %s", async (locale, label, scope, existingPermissions) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const target = { ...staff[0]!, roles: ["CAS"] };
  const printer = { key: "CAS_OWN_PAYMENT_PRINTER", role: "Clinic Cashier Own Payment Printer" };
  const roles = ["Clinic Cashier", "Unrelated membership"];
  options([paymentPoster, printer].map((entry) => ({ ...entry, label: entry.role })), undefined, roles);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, printer.role], added: [printer.role], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const box = await screen.findByRole("checkbox", { name: label });
  expect(box).toHaveAccessibleDescription(scope);
  expect(box).toHaveAccessibleDescription(existingPermissions);
  expect(box).not.toBeChecked();
  expect(get("owner-staff-role-review")).toBeDisabled();
  fireEvent.click(box);
  expect(screen.getByRole("checkbox", { name: paymentPoster.role })).not.toBeChecked();
  fireEvent.click(get("owner-staff-role-review"));
  const delta = within(get("owner-staff-role-delta"));
  expect(delta.getAllByRole("listitem").map((item) => item.textContent)).toEqual([printer.role]);
  const disclosure = delta.getByText(scope);
  expect(disclosure).toBeVisible();
  expect(disclosure).toHaveTextContent(existingPermissions);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-result")).toBeVisible();
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: [printer.key],
  }]);
});

it("clears a proposed delta when switching to a different target", async () => {
  options();
  mount("enabled");
  await find("owner-staff-list");
  openTarget();
  await review();
  openTarget(1);
  expect(await screen.findByRole("checkbox", { name: role })).not.toBeChecked();
  expect(query("owner-staff-role-delta")).not.toBeInTheDocument();
  expect(query("owner-staff-role-save")).not.toBeInTheDocument();
});

it("requires a fresh review after a stale response", async () => {
  options();
  server.use(http.post(`${api}.confirm_role_assignment`, () => HttpResponse.json(
    { message: { code: "STALE_REVIEW" } }, { status: 409 },
  )));
  mount("enabled");
  await find("owner-staff-list");
  openTarget();
  await review();
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-stale")).toBeVisible();
  expect(query("owner-staff-role-save")).not.toBeInTheDocument();
  expect(sessionStorage.getItem(marker)).toBeNull();
  fireEvent.click(get("owner-staff-role-reload"));
  expect(await screen.findByRole("checkbox", { name: role })).not.toBeChecked();
});

it("reconciles only the same opaque review after reload, without replaying a lost write", async () => {
  options();
  const write = vi.fn();
  const reconcile = vi.fn();
  server.use(
    http.post(`${api}.confirm_role_assignment`, () => {
      write(sessionStorage.getItem(marker));
      return HttpResponse.error();
    }),
    http.get(`${api}.reconcile_role_assignment`, ({ request }) => {
      reconcile(new URL(request.url).searchParams.get("review_id"));
      return HttpResponse.json({ message: { status: reconcile.mock.calls.length === 1 ? "unknown" : "applied", reviewId: "opaque-1" } });
    }),
  );
  const first = mount("enabled");
  await find("owner-staff-list");
  openTarget();
  await review();
  fireEvent.click(get("owner-staff-role-save"));
  await find("owner-staff-role-reconcile");
  expect(write).toHaveBeenCalledExactlyOnceWith("opaque-1");
  first.unmount();
  mount("enabled");
  await find("owner-staff-list");
  expect(query("owner-staff-edit-roles")).not.toBeInTheDocument();
  fireEvent.click(await find("owner-staff-role-reconcile"));
  expect(await find("owner-staff-role-unknown")).toBeVisible();
  expect(sessionStorage.getItem(marker)).toBe("opaque-1");
  fireEvent.click(get("owner-staff-role-reconcile"));
  expect(await find("owner-staff-role-applied")).toBeVisible();
  expect(reconcile.mock.calls).toEqual([["opaque-1"], ["opaque-1"]]);
  expect(write).toHaveBeenCalledTimes(1);
  expect(sessionStorage.getItem(marker)).toBeNull();
});

it("after a lost confirmation and reload, explicitly closes the same expired unused review without retrying the grant", async () => {
  const reviewId = "a".repeat(64);
  const write = vi.fn();
  const check = vi.fn();
  const close = vi.fn();
  options([choice], reviewId);
  server.use(
    http.post(`${api}.confirm_role_assignment`, () => {
      write();
      return HttpResponse.error();
    }),
    http.get(`${api}.reconcile_role_assignment`, ({ request }) => {
      check(new URL(request.url).searchParams.get("review_id"));
      return HttpResponse.json({ message: { status: "unknown" } });
    }),
    http.post(`${api}.close_unused_role_assignment`, async ({ request }) => {
      close(await request.json(), request.headers.get("X-Frappe-CSRF-Token"));
      return HttpResponse.json({ message: { status: "not_applied", reviewId } });
    }),
  );
  const first = mount("enabled");
  await find("owner-staff-list");
  openTarget();
  await review();
  fireEvent.click(get("owner-staff-role-save"));
  await find("owner-staff-role-reconcile");
  first.unmount();

  mount("enabled");
  await find("owner-staff-list");
  expect(query("owner-staff-role-close-unused")).not.toBeInTheDocument();
  fireEvent.click(await find("owner-staff-role-reconcile"));
  expect(await find("owner-staff-role-unknown")).toBeVisible();
  expect(check).toHaveBeenCalledExactlyOnceWith(reviewId);
  expect(close).not.toHaveBeenCalled();
  expect(sessionStorage.getItem(marker)).toBe(reviewId);
  fireEvent.click(get("owner-staff-role-close-unused"));
  expect(await find("owner-staff-role-not_applied")).toBeVisible();
  expect(close).toHaveBeenCalledExactlyOnceWith({ reviewId }, "native-csrf");
  expect(write).toHaveBeenCalledTimes(1);
  expect(sessionStorage.getItem(marker)).toBeNull();
});

it.each([
  [0, { status: "unknown" }],
  [409, { status: "unknown" }],
  [403, { status: "unknown" }],
  [200, { status: "unknown" }],
  [200, { status: "not_applied", reviewId: "b".repeat(64) }],
  [200, { status: "applied", reviewId: "a".repeat(64) }],
] as const)("retains the barrier if close is rejected or unproven (%i %j)", async (status, message) => {
  const reviewId = "a".repeat(64);
  sessionStorage.setItem(marker, reviewId);
  let release = () => {};
  const wait = new Promise<void>((resolve) => { release = resolve; });
  const check = vi.fn();
  const close = vi.fn();
  server.use(
    http.get(`${api}.reconcile_role_assignment`, () => {
      check();
      return HttpResponse.json({ message: { status: "applied", reviewId: "b".repeat(64) } });
    }),
    http.post(`${api}.close_unused_role_assignment`, async () => {
      close();
      await wait;
      return status === 0 ? HttpResponse.error() : HttpResponse.json({ message }, { status });
    }),
  );
  mount("enabled");
  await find("owner-staff-list");
  fireEvent.click(await find("owner-staff-role-reconcile"));
  await find("owner-staff-role-unknown");
  const closeButton = get("owner-staff-role-close-unused");
  fireEvent.click(closeButton);
  expect(closeButton).toBeDisabled();
  expect(get("owner-staff-role-reconcile")).toBeDisabled();
  fireEvent.click(closeButton);
  fireEvent.click(get("owner-staff-role-reconcile"));
  release();
  expect(await find("owner-staff-role-close-unverified")).toBeVisible();
  expect(check).toHaveBeenCalledTimes(1);
  expect(close).toHaveBeenCalledTimes(1);
  expect(sessionStorage.getItem(marker)).toBe(reviewId);
  expect(query("owner-staff-edit-roles")).not.toBeInTheDocument();
  expect(query("owner-staff-role-applied")).not.toBeInTheDocument();
  expect(query("owner-staff-role-not_applied")).not.toBeInTheDocument();
});

it.each([{ catalog: [] }, { catalog: [choice] }, { catalog: null }])("distinguishes an empty verified catalog from a missing catalog (%j)", async ({ catalog }) => {
  options(catalog);
  mount("enabled");
  await find("owner-staff-list");
  openTarget();
  if (catalog === null) expect(await find("owner-staff-role-unavailable")).toBeVisible();
  else if (catalog.length === 0) expect(await find("owner-staff-role-empty")).toBeVisible();
  else expect(await screen.findByRole("checkbox", { name: role })).toBeVisible();
  expect(query("owner-staff-role-save")).not.toBeInTheDocument();
});

it("shows an empty receiptless preview as read-only and does not persist a marker", async () => {
  options([], null);
  const write = vi.fn();
  server.use(http.post(`${api}.confirm_role_assignment`, () => {
    write();
    return HttpResponse.error();
  }));
  mount("enabled");
  await find("owner-staff-list");
  openTarget();
  expect(await find("owner-staff-role-empty")).toBeVisible();
  expect(screen.getByText(currentRoles[0]!)).toBeVisible();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(query("owner-staff-role-review")).not.toBeInTheDocument();
  expect(query("owner-staff-role-save")).not.toBeInTheDocument();
  expect(sessionStorage.getItem(marker)).toBeNull();
  expect(write).not.toHaveBeenCalled();
});

it("rejects a null receipt for a nonempty catalog", async () => {
  options([choice], null);
  mount("enabled");
  await find("owner-staff-list");
  openTarget();
  expect(await find("owner-staff-role-unavailable")).toBeVisible();
  expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  expect(query("owner-staff-role-save")).not.toBeInTheDocument();
  expect(sessionStorage.getItem(marker)).toBeNull();
});

it("accepts an exact native duplicate no-op without announcing a new grant", async () => {
  const staffIdentity = staff[0]!;
  const afterRoles = [...currentRoles, role];
  server.use(http.post(`${api}.confirm_role_assignment`, () => HttpResponse.json({
    message: { userId: staffIdentity.userId, afterRoles, added: [], removed: [], profilePreserved: true },
  })));
  mount("enabled");
  await find("owner-staff-list");
  const input = { userId: staffIdentity.userId, version: "v1", reviewId: "opaque-1", additions: [key] };
  const outcome = await confirmNativeOwnerRoleAssignment(input, { added: [], afterRoles });
  expect(outcome.kind).toBe("saved");
  expect(await confirmNativeOwnerRoleAssignment(input, { added: [role], afterRoles })).toEqual({ kind: "uncertain" });
  if (outcome.kind !== "saved") return;
  renderWithFixtures(<StaffRoleReceipt staff={staffIdentity} update={outcome.update} />, {
    path: ROUTES.ownerStaff,
    role: "MGR",
  });
  const receipt = within(await find("owner-staff-role-result"));
  expect(receipt.getByRole("heading", { name: /current roles/i })).toBeVisible();
  expect(receipt.queryByText(/roles added|confirmed additions/i)).not.toBeInTheDocument();
  expect(receipt.getByText(role)).toBeVisible();
});

const pharmacyCatalog = [
  ["PHA_ITEM_CREATOR", "Item Creator"],
  ["PHA_ITEM_PRICE_CREATOR", "Item Price Creator"],
  ["PHA_PRICE_LIST_READER", "Price List Reader"],
  ["PHA_MEDICATION_READER", "Medication Reader"],
  ["PHA_MEDICATION_CREATOR", "Medication Creator"],
  ["PHA_MEDICATION_WRITER", "Medication Writer"],
  ["PHA_MEDICATION_CLASS_READER", "Medication Class Reader"],
  ["PHA_DOSAGE_FORM_READER", "Dosage Form Reader"],
].map(([key, suffix]) => ({ key: key!, role: `Clinic Pharmacy ${suffix}` }));
const doctorCatalog = [
  ["DOC_MEDICATION_READER", "Medication Reader"],
  ["DOC_ITEM_READER", "Item Reader"],
].map(([key, suffix]) => ({ key: key!, role: `Clinic Doctor ${suffix}` }));
const medicationCatalog = [...pharmacyCatalog, ...doctorCatalog];

it.each([
  ["en", /view and edit prescription links on any Delivery Note they can already access/],
  ["th", /ดูและแก้ไขลิงก์ไปยังใบสั่งยาในใบส่งของทุกใบที่เข้าถึงได้อยู่แล้ว/],
] as const)("reviews only the opt-in dispensing link with scope explained in %s", async (locale, scope) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const target = { ...staff[0]!, roles: ["PHA"] };
  const roles = ["Stock Manager", "Clinic Pharmacy Purchasing", "Unrelated membership"];
  const dispensing = {
    key: "PHA_DISPENSING_LINK", role: "Clinic Pharmacy Dispensing Link", label: "Clinic Pharmacy Dispensing Link",
  };
  const other = pharmacyCatalog[0]!;
  options([{ ...other, label: other.role }, dispensing], undefined, roles);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, dispensing.role], added: [dispensing.role], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const box = await screen.findByRole("checkbox", { name: dispensing.role });
  expect(box).toHaveAccessibleDescription(scope);
  expect(box).not.toBeChecked();
  expect(get("owner-staff-role-review")).toBeDisabled();
  fireEvent.click(box);
  expect(screen.getByRole("checkbox", { name: other.role })).not.toBeChecked();
  fireEvent.click(get("owner-staff-role-review"));
  const delta = within(get("owner-staff-role-delta"));
  expect(delta.getAllByRole("listitem").map((item) => item.textContent)).toEqual([dispensing.role]);
  expect(delta.getByText(scope)).toBeVisible();
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  const receipt = within(await find("owner-staff-role-result"));
  expect(receipt.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
    dispensing.role, ...roles, dispensing.role,
  ]);
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: ["PHA_DISPENSING_LINK"],
  }]);
});

it.each([
  ["en", /view and edit prescription links on every Pick List they can already access/, /does not grant general access to view prescriptions/],
  ["th", /ดูและแก้ไขลิงก์ไปยังใบสั่งยาในใบจัดสินค้าทุกใบที่เข้าถึงได้อยู่แล้ว/, /ไม่ได้ให้สิทธิ์ดูใบสั่งยาเป็นการทั่วไป/],
] as const)("reviews only the opt-in Pick List link with scope explained in %s", async (locale, scope, limit) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const target = { ...staff[0]!, roles: ["PHA"] };
  const roles = ["Stock Manager", "Unrelated membership"];
  const pickListLink = {
    key: "PHA_PICK_LIST_LINK", role: "Clinic Pharmacy Pick List Link", label: "Clinic Pharmacy Pick List Link",
  };
  const dispensingLink = {
    key: "PHA_DISPENSING_LINK", role: "Clinic Pharmacy Dispensing Link", label: "Clinic Pharmacy Dispensing Link",
  };
  options([dispensingLink, pickListLink], undefined, roles);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, pickListLink.role], added: [pickListLink.role], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const option = await screen.findByRole("checkbox", { name: pickListLink.role });
  expect(option).not.toBeChecked();
  expect(option).toHaveAccessibleDescription(scope);
  expect(option).toHaveAccessibleDescription(limit);
  expect(get("owner-staff-role-review")).toBeDisabled();
  fireEvent.click(option);
  expect(screen.getByRole("checkbox", { name: dispensingLink.role })).not.toBeChecked();
  fireEvent.click(get("owner-staff-role-review"));
  const delta = within(get("owner-staff-role-delta"));
  expect(delta.getAllByRole("listitem").map((item) => item.textContent)).toEqual([pickListLink.role]);
  const disclosure = delta.getByText(scope);
  expect(disclosure).toBeVisible();
  expect(disclosure).toHaveTextContent(limit);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  await find("owner-staff-role-result");
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: ["PHA_PICK_LIST_LINK"],
  }]);
});

it.each([
  ["en", /submit their own Medication Requests and edit permitted fields after submission/, /not just those released to Pharmacy/],
  ["th", /ส่งคำสั่งยาของตนเองและแก้ไขช่องที่ระบบอนุญาตหลังส่งแล้ว/, /ไม่ใช่เฉพาะฉบับที่แชร์ให้ห้องยา/],
] as const)("reviews only the opt-in own Medication Request submitter in %s", async (locale, scope, beyondRelease) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const target = { ...staff[0]!, roles: ["DOC"] };
  const roles = ["Physician", "Clinic Doctor Medication Reader", "Unrelated membership"];
  const submitter = {
    key: "DOC_OWN_MEDICATION_SUBMITTER", role: "Clinic Doctor Own Medication Submitter", label: "Clinic Doctor Own Medication Submitter",
  };
  const other = doctorCatalog[1]!;
  options([{ ...other, label: other.role }, submitter], undefined, roles);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, submitter.role], added: [submitter.role], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const box = await screen.findByRole("checkbox", { name: submitter.role });
  expect(box).toHaveAccessibleDescription(scope);
  expect(box).toHaveAccessibleDescription(beyondRelease);
  expect(box).not.toBeChecked();
  expect(get("owner-staff-role-review")).toBeDisabled();
  fireEvent.click(box);
  expect(screen.getByRole("checkbox", { name: other.role })).not.toBeChecked();
  fireEvent.click(get("owner-staff-role-review"));
  const delta = within(get("owner-staff-role-delta"));
  expect(delta.getAllByRole("listitem").map((item) => item.textContent)).toEqual([submitter.role]);
  expect(delta.getByText(scope)).toHaveTextContent(beyondRelease);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  const receipt = within(await find("owner-staff-role-result"));
  expect(receipt.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
    submitter.role, ...roles, submitter.role,
  ]);
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: ["DOC_OWN_MEDICATION_SUBMITTER"],
  }]);
});

it("offers the eight separate Pharmacy medication catalog grants with exact native roles and confirms only the chosen ones", async () => {
  const target = { ...staff[0]!, roles: ["PHA"] };
  const roles = ["Stock Manager", "Clinic Pharmacy Purchasing"];
  options(pharmacyCatalog.map((entry) => ({ ...entry, label: entry.role })), undefined, roles);
  const chosen = [pharmacyCatalog[5]!, pharmacyCatalog[7]!];
  const added = chosen.map(({ role }) => role);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, ...added], added, removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const boxes = await screen.findAllByRole("checkbox");
  expect(boxes).toHaveLength(8);
  for (const entry of pharmacyCatalog) {
    const box = screen.getByRole("checkbox", { name: entry.role });
    expect(box).not.toBeChecked();
    expect(within(box.closest("label")!).getByText(entry.role)).toBeVisible();
  }
  for (const entry of doctorCatalog) expect(screen.queryByRole("checkbox", { name: entry.role })).not.toBeInTheDocument();
  expect(new Set(pharmacyCatalog.map(({ role }) => role)).size).toBe(8);
  expect(get("owner-staff-role-review")).toBeDisabled();
  for (const entry of chosen) fireEvent.click(screen.getByRole("checkbox", { name: entry.role }));
  expect(get("owner-staff-role-review")).toBeEnabled();
  expect(query("owner-staff-role-save")).not.toBeInTheDocument();
  fireEvent.click(get("owner-staff-role-review"));
  const delta = within(get("owner-staff-role-delta"));
  expect(delta.getAllByRole("listitem").map((item) => item.textContent)).toEqual(added);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  const receipt = within(await find("owner-staff-role-result"));
  expect(receipt.getByRole("heading", { name: /confirmed additions/i })).toBeVisible();
  expect(receipt.getAllByRole("listitem").map((item) => item.textContent)).toEqual([...added, ...roles, ...added]);
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: chosen.map(({ key }) => key),
  }]);
});

it("offers the two separate Doctor medication catalog grants to the Physician without Pharmacy grants and confirms only the chosen one", async () => {
  const target = { ...staff[0]!, roles: ["DOC"] };
  const roles = ["Physician"];
  options(doctorCatalog.map((entry) => ({ ...entry, label: entry.role })), undefined, roles);
  const chosen = doctorCatalog[1]!;
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, chosen.role], added: [chosen.role], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const boxes = await screen.findAllByRole("checkbox");
  expect(boxes).toHaveLength(2);
  const medication = screen.getByRole("checkbox", { name: doctorCatalog[0]!.role });
  const item = screen.getByRole("checkbox", { name: chosen.role });
  expect(medication).not.toBeChecked();
  expect(item).not.toBeChecked();
  for (const entry of pharmacyCatalog) expect(screen.queryByRole("checkbox", { name: entry.role })).not.toBeInTheDocument();
  expect(get("owner-staff-role-review")).toBeDisabled();
  fireEvent.click(item);
  expect(medication).not.toBeChecked();
  fireEvent.click(get("owner-staff-role-review"));
  expect(within(get("owner-staff-role-delta")).getAllByRole("listitem").map((node) => node.textContent)).toEqual([chosen.role]);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-result")).toBeVisible();
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: [chosen.key],
  }]);
});

it.each(medicationCatalog)("offers $key independently on its own target without implicit or cross-target additions", async (entry) => {
  const doctor = entry.key.startsWith("DOC_");
  const target = { ...staff[0]!, roles: [doctor ? "DOC" : "PHA"] };
  const roles = doctor ? ["Physician"] : ["Stock Manager"];
  options([{ ...entry, label: entry.role }], undefined, roles);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, entry.role], added: [entry.role], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const box = await screen.findByRole("checkbox", { name: entry.role });
  expect(box).not.toBeChecked();
  expect(screen.getAllByRole("checkbox")).toEqual([box]);
  expect(get("owner-staff-role-review")).toBeDisabled();
  fireEvent.click(box);
  fireEvent.click(get("owner-staff-role-review"));
  expect(within(get("owner-staff-role-delta")).getAllByRole("listitem").map((item) => item.textContent)).toEqual([entry.role]);
  expect(writes).toEqual([]);
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-result")).toBeVisible();
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: [entry.key],
  }]);
});

it("keeps an already-held medication catalog role out of choices and preserves it", async () => {
  const target = { ...staff[0]!, roles: ["PHA"] };
  const held = medicationCatalog[3]!;
  const offered = medicationCatalog[5]!;
  const roles = ["Stock Manager", held.role];
  options([held, offered].map((entry) => ({ ...entry, label: entry.role })), undefined, roles);
  const writes: unknown[] = [];
  server.use(http.post(`${api}.confirm_role_assignment`, async ({ request }) => {
    writes.push(await request.json());
    return HttpResponse.json({ message: {
      userId: target.userId, afterRoles: [...roles, offered.role], added: [offered.role], removed: [], profilePreserved: true,
    } });
  }));
  mount("enabled", [target]);
  await find("owner-staff-list");
  openTarget();
  const box = await screen.findByRole("checkbox", { name: offered.role });
  expect(screen.getAllByRole("checkbox")).toEqual([box]);
  expect(box).not.toBeChecked();
  fireEvent.click(box);
  fireEvent.click(get("owner-staff-role-review"));
  const delta = within(get("owner-staff-role-delta"));
  expect(delta.getAllByRole("listitem").map((item) => item.textContent)).toEqual([offered.role]);
  expect(delta.queryByText(held.role)).not.toBeInTheDocument();
  fireEvent.click(get("owner-staff-role-save"));
  expect(await find("owner-staff-role-result")).toBeVisible();
  expect(writes).toEqual([{
    userId: target.userId, version: "v1", reviewId: "opaque-1", additions: [offered.key],
  }]);
});

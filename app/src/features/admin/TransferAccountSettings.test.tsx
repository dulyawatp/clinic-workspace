import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { appRoutes } from "../../app/router";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";

const loadUrl = "/api/method/clinic_ui.api.payment_settings.transfer_setup";
const saveUrl = "/api/method/clinic_ui.api.payment_settings.save_transfer_setup";
const setup = {
  company: "Sample Clinic", currency: "THB", revision: "r1", default_destination: null as string | null,
  groups: ["Receiving Assets", "บัญชีรับโอนทดสอบ"],
  banks: ["Sample Bank", "ธนาคารทดสอบ"],
  ledgers: [{ name: "Sample Ledger", parent: "Receiving Assets" }],
  destinations: [
    { name: "dest-a", label: "Sample East", account: "East Ledger", enabled: true },
    { name: "dest-b", label: "ปลายทางทดสอบ", account: "Thai Ledger", enabled: true },
    { name: "dest-c", label: "Sample retired", account: "Retired Ledger", enabled: false },
  ],
  can_write: true, can_create_bank: true, can_create_ledger: true,
  can_create_destination: true, can_toggle_destination: true,
};

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  server.use(
    http.get("/api/resource/Warehouse", () => HttpResponse.json({ data: [] })),
    http.post("/api/method/clinic_ui.api.payment_settings.options", () =>
      HttpResponse.json({ message: { company: setup.company, currency: "THB", methods: [] } })),
  );
});

afterEach(() => {
  vi.unstubAllEnvs();
  localStorage.removeItem(LOCALE_KEY);
  clearNativeCsrfToken();
});

function open(role: "ADM" | "MGR" = "ADM") {
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession(role, {}, [])));
  renderWithDataRouter(appRoutes, { role, initialEntries: [ROUTES.adminSettings] });
  return userEvent.setup();
}

// Catalog copy is integrated separately; keep these locators usable before that merge.
const load = /^(transferSettings\.load|Load bank transfer settings|โหลดการตั้งค่าเงินโอน)$/;
const editDefault = /^(transferSettings\.setDefault|Set default destination|ตั้งปลายทางเริ่มต้น)$/;
const chooseDestination = /^(transferSettings\.destination|Receiving destination|ปลายทางรับโอน)$/;
const searchDestination = /^(transferSettings\.searchChoice|Search Receiving destination|ค้นหาปลายทางรับโอน)$/;
const confirm = "Confirm and save";
const review = "Review change";

it("keeps transfer setup separate from Cash/Card, and never shows it to managers", async () => {
  const reads = vi.fn(() => HttpResponse.json({ message: setup }));
  server.use(http.post(loadUrl, reads));
  const user = open("MGR");
  await user.click(await screen.findByRole("button", { name: "Load accounts" }));
  expect(screen.queryByRole("button", { name: load })).not.toBeInTheDocument();
  expect(reads).not.toHaveBeenCalled();
});

it.each(["en", "th"])("filters Thai destination text and shows explicit save readback in %s", async (locale) => {
  localStorage.setItem(LOCALE_KEY, locale);
  const requests: unknown[] = [];
  server.use(
    http.post(loadUrl, () => HttpResponse.json({ message: setup })),
    http.post(saveUrl, async ({ request }) => {
      requests.push(await request.json());
      return HttpResponse.json({ message: { ...setup, default_destination: "dest-b", revision: "r2" } });
    }),
  );
  const user = open();
  await user.click(await screen.findByRole("button", { name: load }));
  expect(screen.getByRole("button", { name: /^(Load accounts|โหลดบัญชี)$/ })).toBeEnabled();
  const reviewLabel = /^(Review change|ตรวจสอบการเปลี่ยนแปลง)$/;
  const confirmLabel = /^(Confirm and save|ยืนยันและบันทึก)$/;
  await user.click(await screen.findByRole("button", { name: editDefault }));
  const select = screen.getByRole("combobox", { name: chooseDestination });
  expect(select).toHaveValue("");
  expect(within(select).queryByRole("option", { name: "Sample retired" })).not.toBeInTheDocument();
  await user.type(screen.getByRole("searchbox", { name: searchDestination }), "ทดสอบ");
  await user.tab();
  expect(select).toHaveFocus();
  expect(within(select).queryByRole("option", { name: "Sample East" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: reviewLabel })).toBeDisabled();
  await user.selectOptions(select, "dest-b");
  await user.click(screen.getByRole("button", { name: reviewLabel }));
  expect(requests).toEqual([]);
  await user.click(screen.getByRole("button", { name: confirmLabel }));
  expect(await screen.findByText(/^(transferSettings\.saved|Bank transfer settings saved\.|บันทึกการตั้งค่าเงินโอนแล้ว)$/)).toBeVisible();
  expect(requests).toEqual([{ company: "Sample Clinic", revision: "r1", action: "set_default", destination: "dest-b" }]);
  expect(screen.getByText(/^(transferSettings\.defaultStatus|Default destination|ปลายทางเริ่มต้น)$/)).toBeVisible();
});

it("hides writes when native setup permissions are absent", async () => {
  server.use(http.post(loadUrl, () => HttpResponse.json({
    message: { ...setup, can_write: false, can_create_bank: false, can_create_ledger: false,
      can_create_destination: false, can_toggle_destination: false },
  })));
  const user = open();
  await user.click(await screen.findByRole("button", { name: load }));
  expect(await screen.findByText(/^(transferSettings\.readOnly|You can view these settings, but don’t have permission to change them\.)$/)).toBeVisible();
  expect(screen.queryByRole("button", { name: editDefault })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /createBank|createGroup|createLedger|createDestination|disable|enable/i })).not.toBeInTheDocument();
});

it("returns focus to the action after keyboard cancellation", async () => {
  server.use(http.post(loadUrl, () => HttpResponse.json({ message: setup })));
  const user = open();
  await user.click(await screen.findByRole("button", { name: load }));
  await user.click(await screen.findByRole("button", { name: editDefault }));
  const cancel = screen.getByRole("button", { name: "Cancel" });
  cancel.focus();
  await user.keyboard("{Enter}");
  expect(screen.getByRole("button", { name: editDefault })).toHaveFocus();
});

it("lets ADM repair a disabled default but does not offer to disable an active default", async () => {
  const current = "dest-c";
  server.use(
    http.post(loadUrl, () => HttpResponse.json({ message: { ...setup, default_destination: current } })),
    http.post(saveUrl, () => HttpResponse.json({ message: { ...setup, default_destination: current, revision: "r2",
      destinations: setup.destinations.map((row) => row.name === current ? { ...row, enabled: true } : row) } })),
  );
  const user = open();
  await user.click(await screen.findByRole("button", { name: load }));
  await user.click(await screen.findByRole("button", { name: /^(transferSettings\.enableFor|Enable Sample retired)$/ }));
  await user.click(screen.getByRole("button", { name: confirm }));
  expect(await screen.findByText(/^(transferSettings\.saved|Bank transfer settings saved\.)$/)).toBeVisible();
  const row = screen.getByText("Sample retired").closest("li");
  expect(row).not.toBeNull();
  if (row) expect(within(row).queryByRole("button")).not.toBeInTheDocument();
});

it("requires explicit reload after stale save; does not replay or refresh automatically", async () => {
  let reads = 0;
  let saves = 0;
  server.use(
    http.post(loadUrl, () => { reads++; return HttpResponse.json({ message: setup }); }),
    http.post(saveUrl, () => { saves++; return HttpResponse.json({ code: "STALE_VERSION" }, { status: 409 }); }),
  );
  const user = open();
  await user.click(await screen.findByRole("button", { name: load }));
  await user.click(await screen.findByRole("button", { name: editDefault }));
  await user.selectOptions(screen.getByRole("combobox", { name: chooseDestination }), "dest-a");
  await user.click(screen.getByRole("button", { name: review }));
  await user.click(screen.getByRole("button", { name: confirm }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/transferSettings\.saveError\.conflict|Reload bank transfer settings/);
  expect(screen.queryByRole("button", { name: confirm })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: editDefault })).not.toBeInTheDocument();
  expect([reads, saves]).toEqual([1, 1]);
  await user.click(screen.getByRole("button", { name: /^(transferSettings\.reload|Reload bank transfer settings)$/ }));
  expect(await screen.findByRole("button", { name: editDefault })).toBeEnabled();
  expect([reads, saves]).toEqual([2, 1]);
});

it.each([
  [/^(transferSettings\.createBank|Add bank)$/, [], "bankName", { action: "create_bank", bank_name: "Sample new" }],
  [/^(transferSettings\.createLedger|Add receiving ledger)$/, [["parent", "บัญชีรับโอนทดสอบ"]], "ledgerName",
    { action: "create_ledger", parent: "บัญชีรับโอนทดสอบ", account_name: "Sample new" }],
  [/^(transferSettings\.createGroup|Add receiving group)$/, [["parent", "Receiving Assets"]], "groupName",
    { action: "create_group", parent: "Receiving Assets", account_name: "Sample new" }],
  [/^(transferSettings\.createDestination|Add receiving destination)$/, [["ledger", "Sample Ledger"], ["bank", "ธนาคารทดสอบ"]],
    "destinationName", { action: "create_destination", account: "Sample Ledger", bank: "ธนาคารทดสอบ", account_name: "Sample new" }],
  [/^(transferSettings\.enableFor|Enable Sample retired)$/, [], null,
    { action: "set_destination_enabled", destination: "dest-c", enabled: true }],
] as const)("submits only explicit reviewed fields for %s", async (action, choices, field, expected) => {
  const requests: unknown[] = [];
  server.use(
    http.post(loadUrl, () => HttpResponse.json({ message: { ...setup, revision: "r2" } })),
    http.post(saveUrl, async ({ request }) => {
      requests.push(await request.json());
      return HttpResponse.json({ code: "WRITE_UNCERTAIN" }, { status: 409 });
    }),
  );
  const user = open();
  await user.click(await screen.findByRole("button", { name: load }));
  await user.click(await screen.findByRole("button", { name: action }));
  const labels = { parent: "Parent account group", ledger: "Receiving ledger", bank: "Bank" };
  for (const [label, value] of choices) {
    const select = screen.getByRole("combobox", { name: new RegExp(`^(transferSettings\\.${label}|${labels[label]})$`) });
    expect(select).toHaveValue("");
    await user.selectOptions(select, value);
  }
  if (field) {
    const names = { bankName: "Bank name", ledgerName: "Ledger name", groupName: "Group name", destinationName: "Destination name" };
    await user.type(screen.getByRole("textbox", { name: new RegExp(`^(transferSettings\\.${field}|${names[field]})$`) }), " Sample new ");
    await user.click(screen.getByRole("button", { name: review }));
  }
  expect(requests).toEqual([]);
  await user.click(screen.getByRole("button", { name: confirm }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/transferSettings\.saveError\.unavailable|Couldn’t confirm/);
  expect(requests).toEqual([{ company: "Sample Clinic", revision: "r2", ...expected }]);
});

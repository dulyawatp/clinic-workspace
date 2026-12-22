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

const optionsUrl = "/api/method/clinic_ui.api.payment_settings.options";
const saveUrl = "/api/method/clinic_ui.api.payment_settings.save";
const company = "Community Clinic";
const cash = {
  mode: "Cash", type: "Cash", enabled: true, modified: "cash-v1", account: null,
  accounts: ["Main till"], parents: ["Cash on hand"], can_create: true, can_write: true,
};
const card = {
  mode: "Credit Card", type: "Bank", enabled: true, modified: "card-v1", account: "Old card account",
  accounts: ["Old card account"], parents: ["Bank accounts"], can_create: true, can_write: true,
};

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  server.use(http.get("/api/resource/Warehouse", () => HttpResponse.json({ data: [] })));
});

afterEach(() => {
  vi.unstubAllEnvs();
  localStorage.removeItem(LOCALE_KEY);
  clearNativeCsrfToken();
});

function open(role: "ADM" | "MGR", path: string = ROUTES.adminSettings) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession(role, {}, [])));
  renderWithDataRouter(appRoutes, { role, initialEntries: [path] });
  return userEvent.setup();
}

function projection(methods = [cash, card]) {
  return HttpResponse.json({ message: { company, currency: "THB", methods } });
}

it("opens live accounts from management, then links a chosen account after one review and rereads", async () => {
  const requests: unknown[] = [];
  let linked = false;
  server.use(
    http.post(optionsUrl, async ({ request }) => {
      requests.push(["options", await request.json(), request.headers.get("X-Clinic-Workspace"),
        request.headers.get("X-Clinic-Session-Epoch"), request.headers.get("X-Frappe-CSRF-Token")]);
      return projection([{ ...cash, account: linked ? "Main till" : null }, card]);
    }),
    http.post(saveUrl, async ({ request }) => {
      requests.push(["save", await request.json(), request.headers.get("X-Frappe-CSRF-Token")]);
      linked = true;
      return HttpResponse.json({ message: { company, mode: "Cash", account: "Main till", modified: "cash-v2", created: false } });
    }),
  );
  const user = open("MGR", `${ROUTES.management}?period=invalid`);
  await user.click(await screen.findByRole("link", { name: "Cash/card accounts" }));
  const load = await screen.findByRole("button", { name: "Load accounts" });
  expect(requests).toEqual([]);
  await user.click(load);
  expect(await screen.findByText("Community Clinic · THB")).toBeVisible();
  expect(screen.getByText("No account linked")).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Link existing account for Cash" }));
  const account = screen.getByRole("combobox", { name: "Account to link" });
  expect(account).toHaveValue("");
  expect(screen.getByRole("button", { name: "Review change" })).toBeDisabled();
  await user.selectOptions(account, "Main till");
  await user.click(screen.getByRole("button", { name: "Review change" }));
  const review = screen.getByRole("region", { name: "Review account change" });
  expect(within(review).getByText("Main till")).toBeVisible();
  expect(requests).toEqual([["options", {}, "MGR", "native-epoch", "native-csrf"]]);
  await user.click(within(review).getByRole("button", { name: "Confirm and save" }));
  expect(await screen.findByText("Linked account: Main till")).toBeVisible();
  expect(requests).toEqual([
    ["options", {}, "MGR", "native-epoch", "native-csrf"],
    ["save", { company, mode: "Cash", modified: "cash-v1", account: "Main till" }, "native-csrf"],
    ["options", {}, "MGR", "native-epoch", "native-csrf"],
  ]);
});

it("creates and links a child under an explicitly chosen Bank group in Thai", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  const saves: unknown[] = [];
  server.use(
    http.post(optionsUrl, () => projection([cash, { ...card, account: saves.length ? "เครื่องรับบัตร - CC" : card.account }])),
    http.post(saveUrl, async ({ request }) => {
      saves.push(await request.json());
      return HttpResponse.json({ message: { company, mode: "Credit Card", account: "เครื่องรับบัตร - CC", modified: "card-v2", created: true } });
    }),
  );
  const user = open("ADM");
  await user.click(await screen.findByRole("button", { name: "โหลดบัญชี" }));
  await user.click(await screen.findByRole("button", { name: "สร้างและผูกบัญชีสำหรับบัตรเครดิต" }));
  const parent = screen.getByRole("combobox", { name: "กลุ่มบัญชีแม่" });
  expect(parent).toHaveValue("");
  expect(within(parent).queryByRole("option", { name: "Cash on hand" })).not.toBeInTheDocument();
  await user.selectOptions(parent, "Bank accounts");
  await user.type(screen.getByRole("textbox", { name: "ชื่อบัญชีใหม่" }), " เครื่องรับบัตร ");
  await user.click(screen.getByRole("button", { name: "ตรวจสอบการเปลี่ยนแปลง" }));
  const review = screen.getByRole("region", { name: "ตรวจสอบการเปลี่ยนบัญชี" });
  expect(within(review).getByText("Bank accounts")).toBeVisible();
  expect(within(review).getByText("เครื่องรับบัตร")).toBeVisible();
  expect(saves).toEqual([]);
  await user.click(within(review).getByRole("button", { name: "ยืนยันและบันทึก" }));
  expect(await screen.findByText("บัญชีที่ผูก: เครื่องรับบัตร - CC")).toBeVisible();
  expect(saves).toEqual([{ company, mode: "Credit Card", modified: "card-v1", parent: "Bank accounts", account_name: "เครื่องรับบัตร" }]);
});

it("shows denied writes without replaying or leaving a stale confirmation", async () => {
  let reads = 0;
  let saves = 0;
  server.use(
    http.post(optionsUrl, () => {
      reads += 1;
      return projection();
    }),
    http.post(saveUrl, () => {
      saves += 1;
      return HttpResponse.json({}, { status: 403 });
    }),
  );
  const user = open("ADM");
  await user.click(await screen.findByRole("button", { name: "Load accounts" }));
  await user.click(await screen.findByRole("button", { name: "Link existing account for Cash" }));
  await user.selectOptions(screen.getByRole("combobox", { name: "Account to link" }), "Main till");
  await user.click(screen.getByRole("button", { name: "Review change" }));
  await user.click(screen.getByRole("button", { name: "Confirm and save" }));
  expect(await screen.findByText("You don’t have permission to change payment accounts.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Confirm and save" })).not.toBeInTheDocument();
  expect([reads, saves]).toEqual([1, 1]);
});

it.each([
  ["STALE_VERSION", "Payment settings may have changed. Load accounts and review the current settings before trying again."],
  ["WRITE_UNCERTAIN", "Couldn’t confirm the save. Load accounts to check what was saved before trying again."],
])("distinguishes %s from other save failures without replaying", async (code, notice) => {
  let saves = 0;
  server.use(
    http.post(optionsUrl, () => projection()),
    http.post(saveUrl, () => {
      saves += 1;
      return HttpResponse.json({ code }, { status: 409 });
    }),
  );
  const user = open("ADM");
  await user.click(await screen.findByRole("button", { name: "Load accounts" }));
  await user.click(await screen.findByRole("button", { name: "Link existing account for Cash" }));
  await user.selectOptions(screen.getByRole("combobox", { name: "Account to link" }), "Main till");
  await user.click(screen.getByRole("button", { name: "Review change" }));
  await user.click(screen.getByRole("button", { name: "Confirm and save" }));
  expect(await screen.findByText(notice)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Confirm and save" })).not.toBeInTheDocument();
  expect(saves).toBe(1);
});

it("shows read access denied without presenting an empty configuration", async () => {
  server.use(http.post(optionsUrl, () => HttpResponse.json({}, { status: 403 })));
  const user = open("MGR");
  await user.click(await screen.findByRole("button", { name: "Load accounts" }));
  expect(await screen.findByText("You don’t have permission to view payment accounts.")).toBeVisible();
  expect(screen.queryByText("No account linked")).not.toBeInTheDocument();
});

it("does not offer edits when read-only or disabled, and does not replace a confirmed save with a refresh error", async () => {
  let reads = 0;
  server.use(
    http.post(optionsUrl, () => {
      reads += 1;
      return reads === 1 ? projection([{ ...cash, enabled: false, can_write: false }, { ...card, can_create: false, accounts: ["New card account"] }])
        : HttpResponse.json({}, { status: 500 });
    }),
    http.post(saveUrl, () => HttpResponse.json({
      message: { company, mode: "Credit Card", account: "New card account", modified: "card-v2", created: false },
    })),
  );
  const user = open("ADM");
  await user.click(await screen.findByRole("button", { name: "Load accounts" }));
  expect(await screen.findByText("This payment method is disabled.")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Link existing account for Cash" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Create and link account for Credit card" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Link existing account for Credit card" }));
  await user.selectOptions(screen.getByRole("combobox", { name: "Account to link" }), "New card account");
  await user.click(screen.getByRole("button", { name: "Review change" }));
  await user.click(screen.getByRole("button", { name: "Confirm and save" }));
  expect(await screen.findByText("Saved: New card account")).toBeVisible();
  expect(await screen.findByText("Saved, but the account list couldn’t be refreshed. Load accounts to check the current settings.")).toBeVisible();
  expect(reads).toBe(2);
});

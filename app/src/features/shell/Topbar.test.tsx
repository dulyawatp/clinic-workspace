import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { appRoutes } from "../../app/router";
import { ROUTES } from "../../app/routes";
import type { RoleCode } from "../../domain/capability";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithDataRouter } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
});

afterEach(() => {
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
  sessionStorage.removeItem("clinic.workspace");
});

function openReception(eligibleWorkspaces: RoleCode[]) {
  const requested: (string | null)[] = [];
  const view = renderWithDataRouter(appRoutes, { initialEntries: [ROUTES.reception] });
  sessionStorage.setItem("clinic.workspace", "topbar-test:REC");
  server.use(http.get(NATIVE_BOOTSTRAP, ({ request }) => {
    const role = new URL(request.url).searchParams.get("workspace");
    requested.push(role);
    return HttpResponse.json({ message: {
      mode: "live", sessionEpoch: "topbar-test", csrfToken: "native-csrf",
      user: {
        id: "reception@example.test", displayName: "Reception staff",
        roles: role ? [role] : eligibleWorkspaces.length === 1 ? ["REC"] : [],
      },
      eligibleWorkspaces, capabilities: {},
    } });
  }));
  return { ...view, requested };
}

it("keeps the single-workspace account link and profile sign-out", async () => {
  const user = userEvent.setup();
  openReception(["REC"]);
  await user.click(await screen.findByRole("link", { name: "Account" }));
  expect(await screen.findByRole("button", { name: "Sign out" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Switch workspace" })).not.toBeInTheDocument();
});

it.each([
  { locale: "en", trigger: "Account", title: "Other workspaces", pharmacy: "Pharmacy / inventory", cashier: "Cashier" },
  { locale: "th", trigger: "บัญชีผู้ใช้", title: "พื้นที่ทำงานอื่น", pharmacy: "เภสัช / คลัง", cashier: "การเงิน" },
])("shows each alternate workspace once in $locale without choosing one on open", async ({
  locale, trigger, title, pharmacy, cashier,
}) => {
  const user = userEvent.setup();
  localStorage.setItem(LOCALE_KEY, locale);
  const { requested } = openReception(["REC", "PHA", "CAS"]);
  const account = await screen.findByRole("button", { name: trigger });
  account.focus();
  await user.keyboard("{Enter}");
  expect(account).toHaveAttribute("aria-expanded", "true");

  const destinations = within(screen.getByRole("list", { name: title }));
  const pharmacyButton = destinations.getByRole("button", { name: pharmacy });
  expect(destinations.getAllByRole("button")).toEqual([
    pharmacyButton, destinations.getByRole("button", { name: cashier }),
  ]);
  expect(requested).toEqual([null, "REC"]);

  await user.tab();
  expect(pharmacyButton).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(account).toHaveFocus();
  expect(account).toHaveAttribute("aria-expanded", "false");
});

it("activates the named workspace by keyboard without opening the chooser", async () => {
  const user = userEvent.setup();
  const { requested, router } = openReception(["REC", "PHA", "CAS"]);
  const account = await screen.findByRole("button", { name: "Account" });
  account.focus();
  await user.keyboard("[Space]");
  await user.tab();
  await user.tab();
  expect(screen.getByRole("button", { name: "Cashier" })).toHaveFocus();
  await user.keyboard("{Enter}");
  await screen.findByRole("heading", { name: "Pending bills" });
  expect(router.state.location.pathname).toBe(ROUTES.cashier);
  expect(requested.slice(0, 2)).toEqual([null, "REC"]);
  expect(requested.filter((role) => role === "CAS")).toEqual(["CAS"]);
  expect(screen.queryByRole("heading", { name: "Choose a workspace" })).not.toBeInTheDocument();
});

it("keeps profile sign-out and the separate workspace chooser accessible to multi-role staff", async () => {
  const user = userEvent.setup();
  const { requested } = openReception(["REC", "PHA"]);
  await user.click(await screen.findByRole("button", { name: "Account" }));
  await user.click(screen.getByRole("link", { name: "Profile & language" }));
  expect(await screen.findByRole("button", { name: "Sign out" })).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Account" }));
  await user.click(screen.getByRole("button", { name: "Switch workspace" }));
  expect(await screen.findByRole("heading", { name: "Choose a workspace" })).toHaveFocus();
  expect(screen.getByRole("button", { name: "Sign out" })).toBeVisible();
  expect(requested).toEqual([null, "REC", null]);
});

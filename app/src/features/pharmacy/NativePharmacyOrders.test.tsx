import { screen, within } from "@testing-library/react";
import { http } from "msw";
import type { ReactElement } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { ROUTES } from "../../app/routes";
import type { CapabilityMap } from "../../domain/capability";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { PharmacyPurchasingPage } from "./PharmacyPurchasingPage";
import { PharmacyReceivePage } from "./PharmacyReceivePage";

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.restoreAllMocks();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

function open(
  page: ReactElement,
  path: string,
  caps: CapabilityMap,
  role: "PHA" | "MGR" = "PHA",
) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession(role, caps)));
  const fetchSpy = vi.spyOn(globalThis, "fetch");
  renderWithFixtures(<RequireSession>{page}</RequireSession>, { role, path });
  return () => {
    expect(
      fetchSpy.mock.calls.map(([url, init]) => [url, init?.method ?? "GET"]),
    ).toEqual([[NATIVE_BOOTSTRAP, "GET"]]);
  };
}

async function expectNativePage(title: string) {
  expect(
    await screen.findByRole("heading", { level: 1, name: title }),
  ).toBeVisible();
  const unavailable = screen.getByRole("region", {
    name: "PO & receipt sources",
  });
  expect(within(unavailable).getByText("Unavailable")).toBeVisible();
  expect(screen.queryByTestId("sample-banner")).not.toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
}

it.each([false, true])(
  "native PHA-05 shows only explicitly enabled receive forms (enabled: %s)",
  async (enabled) => {
    const expectNoRequests = open(
      <PharmacyReceivePage />,
      `${ROUTES.pharmacyReceive}?po=SAMPLE-SHOULD-NOT-PREFILL`,
      { "write.stock.receive": enabled ? "enabled" : "read_only" },
    );
    await expectNativePage("Receive stock");

    const stock = screen.queryByTestId("stock-write-form");
    const receipt = screen.queryByTestId("purchase-receipt-form");
    if (enabled) {
      expect(stock).toBeVisible();
      expect(receipt).toBeVisible();
      for (const input of screen.getAllByRole("textbox")) {
        expect(input).toHaveValue("");
      }
    } else {
      expect(stock).not.toBeInTheDocument();
      expect(receipt).not.toBeInTheDocument();
      expect(screen.getByRole("searchbox", { name: "Item code or name" })).toBeVisible();
      expect(screen.queryByRole("button", { name: "Confirm receipt" })).not.toBeInTheDocument();
    }
    expectNoRequests();
  },
);

it.each([
  { role: "PHA", draft: false, submit: false },
  { role: "PHA", draft: true, submit: false },
  { role: "MGR", draft: false, submit: true },
  { role: "MGR", draft: true, submit: true },
] as const)(
  "native PHA-07 independently gates forms and retains manual recovery ($role, draft $draft, submit $submit)",
  async ({ role, draft, submit }) => {
    const expectNoRequests = open(
      <PharmacyPurchasingPage />,
      `${ROUTES.pharmacyPurchasing}?tab=suppliers`,
      {
        "write.purchase_order.draft": draft ? "enabled" : "read_only",
        "write.purchase_order.submit": submit ? "enabled" : "read_only",
      },
      role,
    );
    await expectNativePage("Purchasing");
    const recovery = screen.getByRole("region", {
      name: "Inspect purchase orders",
    });
    expect(
      within(recovery).getByRole("button", { name: "Find supplier drafts" }),
    ).toBeVisible();
    expect(
      within(recovery).getByRole("button", { name: "View order status" }),
    ).toBeVisible();
    expect(Boolean(screen.queryByTestId("purchase-write-form"))).toBe(draft);
    expect(Boolean(screen.queryByTestId("purchase-submit-form"))).toBe(submit);
    for (const input of screen.getAllByRole("textbox")) {
      expect(input).toHaveValue("");
    }
    expectNoRequests();
  },
);

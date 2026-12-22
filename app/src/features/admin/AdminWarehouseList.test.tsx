import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RequireSession } from "../../app/guards";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { InventoryReadError } from "../../transport/native/inventory-read";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { AdminSettingsPage } from "./AdminSettingsPage";

const { readWarehouses } = vi.hoisted(() => ({ readWarehouses: vi.fn() }));
vi.mock("../../transport/native/inventory-read", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../transport/native/inventory-read")>()),
  readNativeInventory: readWarehouses,
}));

const warehouse = { name: "Clinic Store - CL", company: "Clinic Co", disabled: 0 };

function RefreshSession() {
  const { refresh } = useSession();
  return <button onClick={() => void refresh()}>Refresh session</button>;
}

function open(role: "ADM" | "MGR" = "ADM", refresh = false) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession(role)));
  renderWithFixtures(
    <RequireSession>
      {refresh && <RefreshSession />}
      <AdminSettingsPage />
    </RequireSession>,
    { role, path: ROUTES.adminSettings },
  );
}

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  readWarehouses.mockReset();
});

afterEach(() => {
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

it("loads only native warehouse master fields and paginates", async () => {
  const user = userEvent.setup();
  readWarehouses
    .mockResolvedValueOnce({ rows: [warehouse], hasMore: true })
    .mockResolvedValueOnce({
      rows: [{ name: "Old Store - CL", company: "Clinic Co", disabled: 1 }],
      hasMore: false,
    })
    .mockResolvedValueOnce({ rows: [warehouse], hasMore: true });
  open();

  const table = await screen.findByRole("table", { name: "Warehouses" });
  expect(within(table).getAllByRole("columnheader").map((cell) => cell.textContent))
    .toEqual(["Warehouse", "Company", "Record status"]);
  const first = within(table).getByRole("row", { name: /Clinic Store - CL/ });
  expect(within(first).getByText("Clinic Co")).toBeVisible();
  expect(within(first).getByText("Enabled")).toBeVisible();
  expect(screen.getByRole("region", { name: "Other setup sections" })).toHaveTextContent("Unavailable");
  expect(screen.queryByTestId("sample-banner")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Create Warehouse" })).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Next" }));
  const second = await screen.findByRole("row", { name: /Old Store - CL/ });
  expect(within(second).getByText("Disabled")).toBeVisible();
  expect(screen.queryByText(warehouse.name)).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Previous" }));
  expect(await screen.findByText(warehouse.name)).toBeVisible();
  expect(readWarehouses.mock.calls.map(([kind, offset]) => [kind, offset]))
    .toEqual([["warehouses", 0], ["warehouses", 25], ["warehouses", 0]]);
});

it("shows loading, then genuine empty in Thai", async () => {
  localStorage.setItem(LOCALE_KEY, "th");
  let resolve!: (page: { rows: []; hasMore: boolean }) => void;
  readWarehouses.mockReturnValue(new Promise((done) => { resolve = done; }));
  open();

  const section = await screen.findByRole("region", { name: "คลังสินค้า" });
  expect(within(section).getByRole("status")).toBeVisible();
  expect(within(section).queryByRole("table")).not.toBeInTheDocument();
  resolve({ rows: [], hasMore: false });
  expect(await within(section).findByText("ไม่พบข้อมูลคลังสินค้า")).toBeVisible();
});

it("shows denied without a retry or empty table", async () => {
  readWarehouses.mockRejectedValue(new InventoryReadError("permission"));
  open();
  expect(await screen.findByRole("alert")).toHaveTextContent("You don’t have access to view warehouses.");
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
});

it("shows an unavailable failure, then retries without sample rows", async () => {
  const user = userEvent.setup();
  readWarehouses
    .mockRejectedValueOnce(new InventoryReadError("unavailable"))
    .mockResolvedValueOnce({ rows: [], hasMore: false });
  open();
  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn’t load warehouses.");
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("No warehouse records found.")).toBeVisible();
});

it("shows payment settings for MGR on the shared route without a Warehouse request", async () => {
  open("MGR");
  expect(await screen.findByRole("heading", { name: "Payment settings", level: 1 })).toBeVisible();
  expect(screen.getByRole("button", { name: "Load accounts" })).toBeVisible();
  expect(screen.queryByRole("region", { name: "Warehouses" })).not.toBeInTheDocument();
  expect(screen.queryByText(warehouse.name)).not.toBeInTheDocument();
  expect(readWarehouses).not.toHaveBeenCalled();
});

it("drops loaded rows and aborts the request on a refreshed workspace change", async () => {
  const user = userEvent.setup();
  readWarehouses.mockResolvedValue({ rows: [warehouse], hasMore: false });
  open("ADM", true);
  expect(await screen.findByText(warehouse.name)).toBeVisible();
  const signal = readWarehouses.mock.calls[0]?.[2] as AbortSignal | undefined;
  expect(signal).toBeInstanceOf(AbortSignal);

  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession("MGR")));
  await user.click(screen.getByRole("button", { name: "Refresh session" }));
  await waitFor(() => expect(signal?.aborted).toBe(true));
  expect(await screen.findByRole("heading", { name: "Payment settings", level: 1 })).toBeVisible();
  expect(screen.getByRole("button", { name: "Load accounts" })).toBeVisible();
  expect(screen.queryByRole("region", { name: "Warehouses" })).not.toBeInTheDocument();
  expect(screen.queryByText(warehouse.name)).not.toBeInTheDocument();
  expect(readWarehouses).toHaveBeenCalledTimes(1);
});

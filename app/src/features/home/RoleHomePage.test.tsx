import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { RoleHomePage } from "./RoleHomePage";

beforeEach(() => {
  localStorage.clear();
});
afterEach(() => vi.unstubAllEnvs());

it.each(["REC", "DOC", "NUR", "PHA", "CAS", "MGR", "ADM"] as const)(
  "renders the %s role home with shortcuts and a Demo/Sample work queue",
  async (role) => {
    renderWithFixtures(<RoleHomePage />, { role });
    expect(await screen.findByTestId("role-home")).toBeVisible();
    const work = screen.getByTestId("home-work-items");
    expect(
      within(work).getByTestId("sample-banner"),
    ).toBeVisible();
    const shortcuts = await screen.findByRole("region", { name: "ทางลัด" });
    expect(within(shortcuts).getAllByRole("link").length).toBeGreaterThan(0);
    await waitFor(() =>
      expect(within(work).getAllByRole("listitem").length).toBeGreaterThan(0),
    );
  },
);

it.each(["REC", "ADM"] as const)("reserves a home shortcut for shared staff in %s", async (role) => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  server.use(http.get(NATIVE_BOOTSTRAP, () => nativeSession(role, {}, ["list"])));
  renderWithFixtures(<RoleHomePage />, { role });
  const shortcuts = within(await screen.findByRole("region", { name: "Shortcuts" }));
  expect(await shortcuts.findByRole("link", { name: "Staff & roles" })).toHaveAttribute("href", ROUTES.ownerStaff);
  expect(shortcuts.getAllByRole("link").length).toBeLessThanOrEqual(6);
  if (role === "ADM")
    expect(shortcuts.getByRole("link", { name: "User setup" })).toHaveAttribute("href", ROUTES.adminUsers);
});

it("marks a work item read and keeps the state across a remount for that user", async () => {
  const user = userEvent.setup();
  const first = renderWithFixtures(<RoleHomePage />, { role: "REC" });
  const work = await screen.findByTestId("home-work-items");
  expect(await within(work).findByText("ยังไม่อ่าน: 2")).toBeVisible();

  await user.click(await within(work).findByRole("link", { name: /รอเรียกเก็บ/ }));
  expect(await within(work).findByText("ยังไม่อ่าน: 1")).toBeVisible();
  first.unmount();

  renderWithFixtures(<RoleHomePage />, { role: "REC" });
  const remounted = await screen.findByTestId("home-work-items");
  expect(await within(remounted).findByText("ยังไม่อ่าน: 1")).toBeVisible();
});

it("dismisses a work item and keeps it hidden on remount", async () => {
  const user = userEvent.setup();
  const first = renderWithFixtures(<RoleHomePage />, { role: "REC" });
  const work = await screen.findByTestId("home-work-items");
  await user.click(
    await within(work).findByRole("button", { name: "ซ่อน · รอเรียกเก็บ" }),
  );
  await waitFor(() => expect(within(work).queryByText("รอเรียกเก็บ")).toBeNull());
  first.unmount();

  renderWithFixtures(<RoleHomePage />, { role: "REC" });
  const remounted = await screen.findByTestId("home-work-items");
  expect(await within(remounted).findByText("งานของฉัน")).toBeVisible();
  expect(within(remounted).queryByText("รอเรียกเก็บ")).toBeNull();
});

it("keeps read and dismissed state scoped to the signed-in user", async () => {
  const user = userEvent.setup();
  const reception = renderWithFixtures(<RoleHomePage />, { role: "REC" });
  const work = await screen.findByTestId("home-work-items");
  await user.click(
    await within(work).findByRole("button", { name: "ซ่อน · รอเรียกเก็บ" }),
  );
  reception.unmount();

  renderWithFixtures(<RoleHomePage />, { role: "DOC" });
  const doctorWork = await screen.findByTestId("home-work-items");
  expect(await within(doctorWork).findByText("นัดหมาย")).toBeVisible();
  expect(within(doctorWork).queryByText("รอเรียกเก็บ")).toBeNull();
});

it("shows the designed empty state when every work item is dismissed", async () => {
  const user = userEvent.setup();
  const result = renderWithFixtures(<RoleHomePage />, { role: "PHA" });
  const work = await screen.findByTestId("home-work-items");
  await user.click(
    await within(work).findByRole("button", { name: "ซ่อน · สต็อกต่ำ" }),
  );
  expect(await within(work).findByText("ไม่มีงานค้างสำหรับบทบาทนี้")).toBeVisible();
  result.unmount();
});

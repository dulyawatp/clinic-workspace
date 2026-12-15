import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { LocaleProvider } from "../../i18n/LocaleProvider";
import { server } from "../../test/msw/server";
import { OwnerStaffRoute } from "./OwnerStaffPage";

vi.mock("../../app/SessionProvider", () => ({
  useSession: () => ({
    session: {
      mode: "live", sessionEpoch: "cashier-test", user: { id: "cashier-actor", roles: ["MGR"] },
      capabilities: {}, eligibleWorkspaces: ["MGR"], staffActions: ["list", "create"],
    },
  }),
}));
vi.mock("../../transport/native/flag", () => ({ nativeTransportEnabled: () => true }));
vi.mock("../../transport/native/session", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../transport/native/session")>(),
  nativeCsrfToken: () => "test-csrf",
}));

const root = "http://localhost:5173/api/method/clinic_ui.api";
const api = `${root}.owner_staff`;
const cashier = { role: "Clinic Cashier", label: "Clinic Cashier" };
const identity = { firstName: "Ari", lastName: "Test", email: "ari@example.test" };

function openOwnerStaff({
  choice = cashier, locale = "en",
}: { choice?: typeof cashier; locale?: "en" | "th" } = {}) {
  const list = vi.fn();
  const options = vi.fn();
  server.use(
    http.get(`${api}.list_staff`, () => {
      list();
      return HttpResponse.json({ message: { start: 0, pageSize: 25, hasMore: false, staff: [] } });
    }),
    http.get(`${api}.create_options`, () => HttpResponse.json({
      message: { choices: [{ role: "Receptionist", label: "Receptionist" }] },
    })),
    http.get(`${api}.cashier_create_options`, () => {
      options();
      return HttpResponse.json({ message: { choices: [choice] } });
    }),
    http.get(`${root}.owner_doctor_profile.lookup`, () => new HttpResponse(null, { status: 404 })),
    http.get(`${root}.owner_doctor_hours.lookup`, () => new HttpResponse(null, { status: 404 })),
  );
  const page = render(
    <LocaleProvider initial={locale}>
      <MemoryRouter><OwnerStaffRoute /></MemoryRouter>
    </LocaleProvider>,
  );
  return { ...page, list, options };
}

async function review() {
  fireEvent.click(await screen.findByRole("button", { name: "Add cashier" }));
  const section = screen.getByRole("region", { name: "Add cashier" });
  const cashierForm = within(section);
  expect(section.querySelector('input[name="roles"], input[type="password"]')).toBeNull();
  fireEvent.change(cashierForm.getByLabelText(/first name/i), {
    target: { value: " Ari " },
  });
  fireEvent.change(cashierForm.getByLabelText(/last name/i), {
    target: { value: " Test " },
  });
  fireEvent.change(cashierForm.getByLabelText(/email/i), {
    target: { value: "ARI@EXAMPLE.TEST" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Review cashier details" }));
  return screen.getByRole("button", { name: "Confirm cashier creation" });
}

it("requires review and explicit confirmation before a single identity-only cashier write", async () => {
  const writes = vi.fn();
  const ordinaryWrite = vi.fn();
  server.use(
    http.post(`${api}.create_staff`, () => {
      ordinaryWrite();
      return HttpResponse.error();
    }),
    http.post(`${api}.create_cashier`, async ({ request }) => {
      writes(await request.json(), request.headers.get("x-frappe-csrf-token"));
      return HttpResponse.json({
        message: { ...identity, userId: identity.email, enabled: true, roles: [cashier.role] },
      });
    }),
  );
  const { list } = openOwnerStaff();
  const confirm = await review();
  expect(screen.getByText(identity.email)).toBeInTheDocument();
  expect(writes).not.toHaveBeenCalled();
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  expect(await screen.findByText("Cashier account created.")).toBeInTheDocument();
  expect(screen.getByText("Sign-in is not set up here.")).toBeInTheDocument();
  expect(writes).toHaveBeenCalledExactlyOnceWith(identity, "test-csrf");
  expect(ordinaryWrite).not.toHaveBeenCalled();
  await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
});

it("treats an unverified receipt as uncertain and refreshes only the directory", async () => {
  const writes = vi.fn();
  server.use(http.post(`${api}.create_cashier`, () => {
    writes();
    return HttpResponse.json({
      message: { ...identity, userId: identity.email, enabled: true, roles: ["Accounts User"] },
    });
  }));
  const { list } = openOwnerStaff();
  fireEvent.click(await review());
  const section = within(screen.getByRole("region", { name: "Add cashier" }));
  expect(await section.findByRole("alert")).toHaveTextContent("Could not verify whether");
  expect(screen.queryByRole("button", { name: "Confirm cashier creation" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Refresh staff directory" }));
  await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  expect(writes).toHaveBeenCalledTimes(1);
});

it("returns focus to the email field when Frappe reports that the address is already used", async () => {
  const writes = vi.fn();
  server.use(http.post(`${api}.create_cashier`, () => {
    writes();
    return HttpResponse.json({ code: "EMAIL_IN_USE" }, { status: 409 });
  }));
  const { list } = openOwnerStaff();
  fireEvent.click(await review());
  const section = within(screen.getByRole("region", { name: "Add cashier" }));
  expect(await section.findByRole("alert")).toHaveTextContent("already in use");
  const email = section.getByRole("textbox", { name: "Email address" });
  expect(email).toHaveFocus();
  expect(email).toHaveAccessibleDescription(/already in use/);
  const reviewButton = section.getByRole("button", { name: "Review cashier details" });
  expect(reviewButton).toBeDisabled();
  fireEvent.change(email, { target: { value: "other@example.test" } });
  expect(reviewButton).toBeEnabled();
  expect(writes).toHaveBeenCalledTimes(1);
  expect(list).toHaveBeenCalledTimes(1);
});

it("keeps ordinary staff available if the options endpoint does not attest Clinic Cashier", async () => {
  const { options } = openOwnerStaff({ choice: { role: "Accounts User", label: cashier.label } });
  await waitFor(() => expect(options).toHaveBeenCalledTimes(1));
  expect(await screen.findByRole("checkbox", { name: "Receptionist" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Add cashier" })).not.toBeInTheDocument();
});

it("shows cashier entry in Thai", async () => {
  openOwnerStaff({ locale: "th" });
  expect(await screen.findByRole("button", { name: "เพิ่มแคชเชียร์" })).toBeInTheDocument();
});

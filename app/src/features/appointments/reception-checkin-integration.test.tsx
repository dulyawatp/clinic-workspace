import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { I18nextProvider } from "react-i18next";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "../../i18n";
import { installDialogMethods } from "../../test/dialog";
import { setClinicRequestContext } from "../../transport/native/frappe";
import { ReceptionCheckInController } from "./ReceptionCheckInController";

vi.mock("../../transport/native/session", () => ({
  nativeCsrfToken: () => "csrf-token",
}));

let restoreDialog: () => void;
beforeEach(() => {
  restoreDialog = installDialogMethods();
  setClinicRequestContext({ workspace: "REC", sessionEpoch: "epoch" });
});
afterEach(() => {
  cleanup();
  restoreDialog();
  vi.unstubAllGlobals();
  setClinicRequestContext(undefined);
});
function renderCheckIn(id: string) {
  render(
    <I18nextProvider i18n={initI18n("en")}>
      <ReceptionCheckInController
        appointmentId={id}
        modified="version-1"
        owner="session"
      />
    </I18nextProvider>,
  );
}
function response(message: unknown) {
  return new Response(JSON.stringify({ message }), { status: 200 });
}
it("requires confirmation and shows success only after an exact acknowledgement", async () => {
  let acknowledge!: (response: Response) => void;
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(
      response({ eligible: true, confirmation: "review-token" }),
    )
    .mockReturnValueOnce(
      new Promise<Response>((resolve) => {
        acknowledge = resolve;
      }),
    );
  vi.stubGlobal("fetch", fetchMock);
  const user = userEvent.setup();
  renderCheckIn("integration-success");
  const open = await screen.findByRole("button", { name: "Check in" });
  await user.click(open);
  await user.click(
    within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }),
  );
  expect(fetchMock).toHaveBeenCalledTimes(1);
  await user.click(open);
  await user.click(
    within(screen.getByRole("dialog")).getByRole("button", {
      name: "Confirm check-in",
    }),
  );
  expect(fetchMock).toHaveBeenCalledTimes(2);
  const call = fetchMock.mock.calls[1];
  if (!call) throw new Error("missing submit request");
  const [url, init] = call;
  expect(url).toBe("/api/method/clinic_ui.api.reception_checkin.submit");
  expect(init.method).toBe("POST");
  expect(init.headers["X-Frappe-CSRF-Token"]).toBe("csrf-token");
  expect(JSON.parse(init.body)).toEqual({
    appointment_id: "integration-success",
    confirmation: "review-token",
  });
  expect(screen.getByRole("status")).toHaveTextContent(
    "Checking in this appointment…",
  );
  expect(screen.queryByText("Checked in")).not.toBeInTheDocument();
  acknowledge(
    response({ appointment_id: "integration-success", status: "Checked In" }),
  );
  expect(await screen.findByText("Checked in")).toBeInTheDocument();
  expect(fetchMock).toHaveBeenCalledTimes(2);
});
it("treats an incomplete acknowledgement as uncertain and offers no retry", async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(
      response({ eligible: true, confirmation: "review-token" }),
    )
    .mockResolvedValueOnce(response({ status: "Checked In" }));
  vi.stubGlobal("fetch", fetchMock);
  const user = userEvent.setup();
  renderCheckIn("integration-uncertain");
  await user.click(await screen.findByRole("button", { name: "Check in" }));
  await user.click(
    within(screen.getByRole("dialog")).getByRole("button", {
      name: "Confirm check-in",
    }),
  );
  expect(
    await screen.findByText(/Check-in could not be confirmed/),
  ).toBeInTheDocument();
  expect(screen.queryByText("Checked in")).not.toBeInTheDocument();
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

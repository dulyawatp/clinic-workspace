import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { server } from "../../test/msw/server";
import { renderWithFixtures } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { PatientCreatePage } from "./PatientCreatePage";
import { PatientDirectoryPage } from "./PatientDirectoryPage";

const base = "/api/method/clinic_ui.api.";
function registrationSession(enabled: boolean, epoch = "registration-epoch", ordinary = false) {
  return HttpResponse.json({
    message: {
      mode: "live",
      sessionEpoch: epoch,
      user: {
        id: "registration-rec",
        displayName: "Reception",
        roles: ["REC"],
      },
      capabilities: {
        "read.patient": "enabled",
        ...(enabled ? { "write.patient.register": "enabled" } : {}),
      },
      ...(ordinary ? { eligibleWorkspaces: ["REC"], patientContacts: true } : {}),
      csrfToken: "registration-csrf",
    },
  });
}

afterEach(() => {
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
});

function ChangeSession() {
  const { refresh } = useSession();
  return (
    <button type="button" onClick={() => void refresh()}>
      Refresh test session
    </button>
  );
}

function setup(
  enabled: boolean,
  path: string = ROUTES.patientNew,
  committed = true,
  ordinary = false,
) {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  const genders = vi.fn();
  const submit = vi.fn();
  const view = vi.fn();
  const status = vi.fn();
  server.use(
    http.get(`${base}session.bootstrap`, () => registrationSession(enabled, undefined, ordinary)),
    http.get(`${base}directory.synthetic_patients`, () =>
      HttpResponse.json({ message: { items: [] } }),
    ),
    http.get(`${base}patients.registration_genders`, () => {
      genders();
      return HttpResponse.json({
        message: { items: [{ value: "SiteValue", label: "Site option" }] },
      });
    }),
    http.post(`${base}patients.register`, async ({ request }) => {
      submit(await request.json());
      if (!committed) return HttpResponse.error();
      return HttpResponse.json({
        message: {
          status: "committed",
          workspace_patient_id: "cpr1_saved",
          native_patient_id: "MP-000042",
        },
      });
    }),
    http.post(`${base}patients.registration_status`, async ({ request }) => {
      status(await request.json());
      return HttpResponse.json({
        message: { status: "committed", workspace_patient_id: "cpr1_saved" },
      });
    }),
    http.get(`${base}patients.view`, ({ request }) => {
      view(new URL(request.url).searchParams.get("workspace_patient_id"));
      return HttpResponse.json({
        message: {
          workspace_patient_id: "cpr1_saved",
          display_name: "Saved row",
        },
      });
    }),
  );
  renderWithFixtures(
    <>
      <ChangeSession />
      <Routes>
        <Route path={ROUTES.patientNew} element={<PatientCreatePage />} />
        <Route path={ROUTES.patients} element={<PatientDirectoryPage />} />
      </Routes>
    </>,
    { role: "REC", sessionMode: "live", path },
  );
  return { genders, submit, status, view, user: userEvent.setup() };
}

async function fillAndSubmit(user: ReturnType<typeof userEvent.setup>) {
  await screen.findByRole("option", { name: "Site option" });
  const gender = await screen.findByLabelText("เพศ");
  await user.selectOptions(gender, "SiteValue");
  await user.type(screen.getByLabelText("ชื่อ"), "อารีย์");
  await user.type(screen.getByLabelText("เบอร์โทรศัพท์"), "0812345678");
  await user.click(screen.getByRole("button", { name: "ตรวจสอบและลงทะเบียน" }));
}

it("keeps the prior live form and never requests strict registration with capability absent", async () => {
  const { genders, submit, view } = setup(false);
  expect(
    await screen.findByRole("button", { name: "บันทึกฉบับร่าง" }),
  ).toBeVisible();
  expect(screen.queryByLabelText("ชื่อเล่น (ไม่จำเป็น)")).not.toBeInTheDocument();
  expect(genders).not.toHaveBeenCalled();
  expect(submit).not.toHaveBeenCalled();
  expect(view).not.toHaveBeenCalled();
});

it.each(["02-345-6789", ""])("uses a separate optional ordinary telephone (%s)", async (phone) => {
  const { submit, user } = setup(true, ROUTES.patientNew, true, true);
  await screen.findByRole("option", { name: "Site option" });
  const mobile = screen.getByLabelText("โทรศัพท์มือถือ");
  const telephone = screen.getByLabelText("โทรศัพท์ (ไม่จำเป็น)");
  expect(mobile).toBeRequired();
  expect(telephone).not.toBeRequired();
  expect(telephone).toHaveAttribute("type", "tel");
  await user.selectOptions(screen.getByLabelText("เพศ"), "SiteValue");
  await user.type(screen.getByLabelText("ชื่อ"), "อารีย์");
  await user.type(mobile, "0812345678");
  if (phone) await user.type(telephone, phone);
  await user.click(screen.getByRole("button", { name: "ตรวจสอบและลงทะเบียน" }));
  await waitFor(() => expect(submit).toHaveBeenCalledTimes(1));
  const payload = submit.mock.calls[0]?.[0];
  expect(payload.mobile).toBe("0812345678");
  if (phone) expect(payload.phone).toBe(phone);
  else expect(payload).not.toHaveProperty("phone");
});

it("offers Add patient on an empty live list and reveals the authorized saved row only on request", async () => {
  const { user, genders, submit, view } = setup(true, ROUTES.patients);
  const add = await screen.findByRole("link", { name: "เพิ่มผู้ป่วย" });
  expect(add).toHaveAttribute("href", ROUTES.patientNew);
  expect(genders).not.toHaveBeenCalled();
  await user.click(add);
  expect(screen.queryByLabelText("โทรศัพท์ (ไม่จำเป็น)")).not.toBeInTheDocument();
  await fillAndSubmit(user);
  await waitFor(() => expect(submit).toHaveBeenCalledTimes(1));
  expect(submit).toHaveBeenCalledWith(
    expect.objectContaining({
      first_name: "อารีย์",
      last_name: "",
      mobile: "0812345678",
      sex: "SiteValue",
    }),
  );
  expect(await screen.findByText("MP-000042")).toBeVisible();
  expect(screen.queryByText("Saved row")).not.toBeInTheDocument();
  expect(view).not.toHaveBeenCalled();
  await user.click(
    await screen.findByRole("button", { name: "แสดงผู้ป่วยที่บันทึก" }),
  );
  expect(await screen.findByText("Saved row")).toBeVisible();
  expect(view).toHaveBeenCalledExactlyOnceWith("cpr1_saved");
});

it("ordinary status after write capability loss: pending-link control before withdrawal", async () => {
  const { user, genders, submit, status, view } = setup(
    true,
    ROUTES.patientNew,
    false,
  );
  await fillAndSubmit(user);
  expect(
    await screen.findByRole("button", { name: "ตรวจสอบสถานะการลงทะเบียน" }),
  ).toBeVisible();
  await user.click(screen.getByRole("link", { name: "ทะเบียนผู้ป่วย" }));
  await user.click(
    await screen.findByRole("link", { name: "ตรวจสอบสถานะการลงทะเบียน" }),
  );
  expect(
    screen.getByRole("button", { name: "ตรวจสอบและลงทะเบียน" }),
  ).toBeDisabled();
  expect(screen.getByLabelText("ชื่อ")).toHaveValue("");
  await user.click(
    screen.getByRole("button", { name: "ตรวจสอบสถานะการลงทะเบียน" }),
  );
  expect(
    await screen.findByText("เพิ่มผู้ป่วยแล้ว — ไม่อยู่ในผลการค้นหาปัจจุบัน"),
  ).toBeVisible();
  expect(status).toHaveBeenCalledExactlyOnceWith({
    operation_key: submit.mock.calls[0]?.[0].operation_key,
  });
  expect(submit).toHaveBeenCalledTimes(1);
  expect(genders).toHaveBeenCalledTimes(1);
  expect(view).not.toHaveBeenCalled();
  expect(screen.queryByText("MP-000042")).not.toBeInTheDocument();
});

it("restores status only after confirming the same session through refresh", async () => {
  const { user, genders, submit, status } = setup(
    true,
    ROUTES.patientNew,
    false,
  );
  await fillAndSubmit(user);
  const statusLabel = "ตรวจสอบสถานะการลงทะเบียน";
  expect(
    await screen.findByRole("button", { name: statusLabel }),
  ).toBeVisible();
  let confirm: () => void = () => {};
  const recheck = new Promise<void>((resolve) => {
    confirm = resolve;
  });
  server.use(
    http.get(`${base}session.bootstrap`, async () => {
      await recheck;
      return registrationSession(true);
    }),
  );
  await user.click(
    screen.getByRole("button", { name: "Refresh test session" }),
  );
  expect(
    screen.queryByRole("button", { name: statusLabel }),
  ).not.toBeInTheDocument();
  expect(screen.queryByLabelText("ชื่อ")).not.toBeInTheDocument();
  expect(status).not.toHaveBeenCalled();
  confirm();
  const check = await screen.findByRole("button", { name: statusLabel });
  expect(screen.getByLabelText("ชื่อ")).toHaveValue("");
  expect(
    screen.getByRole("button", { name: "ตรวจสอบและลงทะเบียน" }),
  ).toBeDisabled();
  await user.click(check);
  expect(
    await screen.findByText("เพิ่มผู้ป่วยแล้ว — ไม่อยู่ในผลการค้นหาปัจจุบัน"),
  ).toBeVisible();
  expect(status).toHaveBeenCalledExactlyOnceWith({
    operation_key: submit.mock.calls[0]?.[0].operation_key,
  });
  expect(genders).toHaveBeenCalledTimes(1);
  expect(submit).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("MP-000042")).not.toBeInTheDocument();
});

it("does not carry an unresolved key to a different epoch for the same actor", async () => {
  const { user, submit, status } = setup(true, ROUTES.patientNew, false);
  await fillAndSubmit(user);
  const statusLabel = "ตรวจสอบสถานะการลงทะเบียน";
  await screen.findByRole("button", { name: statusLabel });
  server.use(
    http.get(`${base}session.bootstrap`, () =>
      registrationSession(true, "new-registration-epoch"),
    ),
  );
  await user.click(
    screen.getByRole("button", { name: "Refresh test session" }),
  );
  expect(
    await screen.findByRole("option", { name: "Site option" }),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: statusLabel }),
  ).not.toBeInTheDocument();
  expect(screen.getByLabelText("ชื่อ")).toBeEnabled();
  expect(screen.getByLabelText("ชื่อ")).toHaveValue("");
  expect(submit).toHaveBeenCalledTimes(1);
  expect(status).not.toHaveBeenCalled();
});

it("allows ordinary status after write capability loss and re-entry through Patients", async () => {
  const { user, genders, submit, status, view } = setup(
    true,
    ROUTES.patientNew,
    false,
  );
  const statusLabel = "ตรวจสอบสถานะการลงทะเบียน";
  await fillAndSubmit(user);
  await screen.findByRole("button", { name: statusLabel });
  const operationKey = submit.mock.calls[0]?.[0].operation_key;
  expect(operationKey).toEqual(expect.any(String));

  await user.click(screen.getByRole("link", { name: "ทะเบียนผู้ป่วย" }));
  const pendingLink = await screen.findByRole("link", { name: statusLabel });
  expect(
    screen.queryByRole("link", { name: "เพิ่มผู้ป่วย" }),
  ).not.toBeInTheDocument();
  await user.click(pendingLink);

  server.use(
    http.get(`${base}session.bootstrap`, () => registrationSession(false)),
    http.post(`${base}patients.registration_status`, async ({ request }) => {
      status(await request.json());
      return HttpResponse.json({
        message: {
          status: "committed",
          workspace_patient_id: "cpr1_saved",
          native_patient_id: "MP-000042",
        },
      });
    }),
  );
  await user.click(screen.getByRole("button", { name: "Refresh test session" }));
  expect(await screen.findByRole("button", { name: statusLabel })).toBeVisible();
  expect(screen.queryByLabelText("ชื่อ")).not.toBeInTheDocument();
  expect(screen.queryByText("อารีย์")).not.toBeInTheDocument();

  await user.click(screen.getByRole("link", { name: "ทะเบียนผู้ป่วย" }));
  const reenter = await screen.findByRole("link", { name: statusLabel });
  expect(reenter).toHaveAttribute("href", ROUTES.patientNew);
  expect(
    screen.queryByRole("link", { name: "เพิ่มผู้ป่วย" }),
  ).not.toBeInTheDocument();
  expect(status).not.toHaveBeenCalled();
  await user.click(reenter);
  expect(screen.queryByLabelText("ชื่อ")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("เพศ")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "ตรวจสอบและลงทะเบียน" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "บันทึกฉบับร่าง" }),
  ).not.toBeInTheDocument();

  await user.click(await screen.findByRole("button", { name: statusLabel }));
  expect(
    await screen.findByText("เพิ่มผู้ป่วยแล้ว — ไม่อยู่ในผลการค้นหาปัจจุบัน"),
  ).toBeVisible();
  expect(
    screen.queryByRole("link", { name: "เพิ่มผู้ป่วย" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: statusLabel }),
  ).not.toBeInTheDocument();
  expect(screen.queryByText("MP-000042")).not.toBeInTheDocument();
  expect(view).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "แสดงผู้ป่วยที่บันทึก" }));
  expect(await screen.findByText("Saved row")).toBeVisible();
  expect(view).toHaveBeenCalledExactlyOnceWith("cpr1_saved");
  expect(screen.queryByText("MP-000042")).not.toBeInTheDocument();
  expect(status).toHaveBeenCalledExactlyOnceWith({ operation_key: operationKey });
  expect(submit).toHaveBeenCalledTimes(1);
  expect(genders).toHaveBeenCalledTimes(1);
});

it("keeps ordinary status after write capability loss if write later returns", async () => {
  const { user, genders, submit, status } = setup(true, ROUTES.patientNew, false);
  const statusLabel = "ตรวจสอบสถานะการลงทะเบียน";
  await fillAndSubmit(user);
  await screen.findByRole("button", { name: statusLabel });

  server.use(
    http.get(`${base}session.bootstrap`, () => registrationSession(false)),
  );
  await user.click(screen.getByRole("button", { name: "Refresh test session" }));
  expect(await screen.findByRole("button", { name: statusLabel })).toBeVisible();
  expect(screen.queryByLabelText("ชื่อ")).not.toBeInTheDocument();

  server.use(
    http.get(`${base}session.bootstrap`, () => registrationSession(true)),
  );
  await user.click(screen.getByRole("button", { name: "Refresh test session" }));
  const check = await screen.findByRole("button", { name: statusLabel });
  expect(screen.queryByLabelText("ชื่อ")).not.toBeInTheDocument();
  await user.click(check);
  expect(await screen.findByRole("link", { name: "เพิ่มผู้ป่วย" })).toBeVisible();
  expect(status).toHaveBeenCalledExactlyOnceWith({
    operation_key: submit.mock.calls[0]?.[0].operation_key,
  });
  expect(genders).toHaveBeenCalledTimes(1);
  expect(submit).toHaveBeenCalledTimes(1);
});

it("blocks ordinary status after write capability loss if the epoch changed", async () => {
  const { user, genders, submit, status } = setup(true, ROUTES.patientNew, false);
  const statusLabel = "ตรวจสอบสถานะการลงทะเบียน";
  await fillAndSubmit(user);
  await screen.findByRole("button", { name: statusLabel });

  server.use(
    http.get(`${base}session.bootstrap`, () =>
      registrationSession(false, "new-registration-epoch"),
    ),
  );
  await user.click(screen.getByRole("button", { name: "Refresh test session" }));
  expect(
    await screen.findByRole("button", { name: "บันทึกฉบับร่าง" }),
  ).toBeVisible();
  expect(
    screen.queryByRole("button", { name: statusLabel }),
  ).not.toBeInTheDocument();
  await user.click(screen.getByRole("link", { name: "ทะเบียนผู้ป่วย" }));
  await screen.findByRole("searchbox");
  expect(
    screen.queryByRole("link", { name: statusLabel }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: "เพิ่มผู้ป่วย" }),
  ).not.toBeInTheDocument();
  expect(status).not.toHaveBeenCalled();
  expect(genders).toHaveBeenCalledTimes(1);
  expect(submit).toHaveBeenCalledTimes(1);
});

it("drops the verified handoff on a new authenticated session", async () => {
  const { user } = setup(true);
  await fillAndSubmit(user);
  expect(await screen.findByText("MP-000042")).toBeVisible();
  server.use(
    http.get(`${base}session.bootstrap`, () =>
      HttpResponse.json({
        message: {
          mode: "live",
          sessionEpoch: "different-registration-epoch",
          user: {
            id: "different-registration-rec",
            displayName: "Other Reception",
            roles: ["REC"],
          },
          capabilities: {
            "read.patient": "enabled",
            "write.patient.register": "enabled",
          },
          csrfToken: "new-registration-csrf",
        },
      }),
    ),
  );
  await user.click(
    screen.getByRole("button", { name: "Refresh test session" }),
  );
  expect(await screen.findByRole("link", { name: "เพิ่มผู้ป่วย" })).toBeVisible();
  expect(screen.queryByText("MP-000042")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "แสดงผู้ป่วยที่บันทึก" }),
  ).not.toBeInTheDocument();
});

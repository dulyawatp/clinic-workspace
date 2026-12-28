import { useQueryClient } from "@tanstack/react-query";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { Link, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { useSession } from "../../app/SessionProvider";
import { server } from "../../test/msw/server";
import { renderWithFixtures } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { PatientDirectoryPage } from "./PatientDirectoryPage";
import { PatientProfilePage } from "./PatientProfilePage";

afterEach(() => {
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
});

const NATIVE_GENDERS = "/api/method/clinic_ui.api.patients.genders";

/** The isolated site offers only these values; there is no "Male". */
function nativeGenders() {
  return http.get(NATIVE_GENDERS, () =>
    HttpResponse.json({ message: { items: ["Female", "Other"] } }),
  );
}

function EnrolledProfileTest() {
  const client = useQueryClient();
  const { refresh } = useSession();
  return <>
    <button type="button" onClick={() => void client.invalidateQueries({ queryKey: ["live-patient"] })}>Refresh profile</button>
    <button type="button" onClick={() => void refresh()}>Refresh workspace</button>
    <Link to="/clinic/patients/cpr1_second">Another patient</Link>
    <Link to="/clinic/patients/cpr1_first">Original patient</Link>
    <Routes><Route path="/clinic/patients/:id" element={<PatientProfilePage />} /></Routes>
  </>;
}

function enrolledProfile(outcome?: "stale" | "unknown", dob: string | null = null, contacts?: Record<string, unknown>) {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  let modified = "v1";
  let firstName = "Original";
  let readError: boolean | "malformed" = false;
  let role = "REC";
  let selected = true;
  const writes: unknown[] = [];
  renderWithFixtures(<EnrolledProfileTest />, { path: "/clinic/patients/cpr1_first" });
  server.use(
    http.get("/api/method/clinic_ui.api.session.bootstrap", () => HttpResponse.json({ message: {
      mode: "live", sessionEpoch: "epoch", user: { id: "u", displayName: "Reception", roles: [role] },
      ...(selected ? { eligibleWorkspaces: ["REC", "DOC"] } : {}),
      capabilities: { "read.patient": "enabled", "write.patient.update": "enabled" }, csrfToken: "csrf",
    } })),
    http.get("/api/method/clinic_ui.api.patients.view", ({ request }) => {
      if (readError === "malformed") return HttpResponse.json({ message: {} });
      if (readError) return new HttpResponse(null, { status: 503 });
      const ref = new URL(request.url).searchParams.get("workspace_patient_id");
      const name = ref === "cpr1_second" ? "Second" : firstName;
      return HttpResponse.json({ message: {
        workspace_patient_id: ref, display_name: name, first_name: name,
        last_name: null, sex: "Other", dob, status: "Active", modified, editable: true,
        ...contacts,
      } });
    }),
    nativeGenders(),
    http.post("/api/method/clinic_ui.api.patients.update", async ({ request }) => {
      const body = await request.json() as Record<string, unknown>;
      writes.push(body);
      if (writes.length === 1 && outcome === "stale")
        return HttpResponse.json({ message: { code: "STALE_VERSION" } }, { status: 409 });
      if (writes.length === 1 && outcome === "unknown") return HttpResponse.error();
      return HttpResponse.json({ message: { status: "updated", patient: {
        workspace_patient_id: body.workspace_patient_id, display_name: body.first_name, status: "Active", modified: "v3",
      } } });
    }),
  );
  return {
    writes,
    refresh: () => { modified = "v2"; firstName = "Current"; },
    failRead: (fail: typeof readError) => { readError = fail; },
    setWorkspace: (next: string, explicit = true) => { role = next; selected = explicit; },
  };
}

async function openEnrolled(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole("button", { name: /^แก้ไข.*ผู้ป่วย/ }));
  await waitFor(() => expect(screen.getByLabelText("เพศ")).toHaveValue("Other"));
}

it("keeps the enrolled reference in the history route without displaying a reference row", async () => {
  enrolledProfile();
  await screen.findByRole("heading", { name: "Original" });
  expect(screen.queryByTestId("patient-id")).not.toBeInTheDocument();
  expect(screen.queryByText("cpr1_first")).not.toBeInTheDocument();
  expect(screen.queryByText("รหัสอ้างอิงพื้นที่ทำงาน")).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: /ประวัติ/ })).toHaveAttribute(
    "href", "/clinic/patients/cpr1_first?view=history",
  );
});

it("uses enrolled copy and accepts missing optional last name and DOB", async () => {
  const { writes } = enrolledProfile();
  const user = userEvent.setup();
  await openEnrolled(user);
  expect(screen.queryByText("สำหรับข้อมูลผู้ป่วยจำลองเท่านั้น")).toBeNull();
  expect(screen.getByLabelText(/นามสกุล/)).not.toBeRequired();
  expect(screen.getByLabelText(/วันเกิด/)).not.toBeRequired();
  await user.click(screen.getByRole("button", { name: "บันทึก" }));
  expect(await screen.findByText("บันทึกข้อมูลผู้ป่วยแล้ว")).toBeVisible();
  expect(writes).toEqual([expect.objectContaining({
    workspace_patient_id: "cpr1_first", base_modified: "v1", first_name: "Original",
    last_name: "", dob: "", sex: "Other",
  })]);
});

it("distinguishes absent, empty and read-only contacts and sends only changed visible contacts", async () => {
  const { writes } = enrolledProfile(undefined, null, {
    mobile: "0812345678", phone: null, editable_contact_fields: ["mobile", "email"],
  });
  const user = userEvent.setup();
  await screen.findByRole("heading", { name: "Original" });
  expect(screen.getByText("0812345678")).toBeVisible();
  expect(screen.getByText("โทรศัพท์", { selector: "dt" })).toBeVisible();
  expect(screen.getByText("ยังไม่ได้ระบุ")).toBeVisible();
  expect(screen.queryByText("อีเมล", { selector: "dt" })).not.toBeInTheDocument();
  await openEnrolled(user);
  const mobile = screen.getByRole("textbox", { name: "โทรศัพท์มือถือ" });
  expect(mobile).toHaveValue("0812345678");
  expect(screen.queryByRole("textbox", { name: "โทรศัพท์" })).not.toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "อีเมล" })).not.toBeInTheDocument();
  expect(screen.getByText(/ผู้ติดต่อที่เชื่อมโยง/)).toBeVisible();
  await user.clear(mobile);
  await user.click(screen.getByRole("button", { name: "บันทึก" }));
  await waitFor(() => expect(writes).toHaveLength(1));
  expect(writes[0]).toEqual(expect.objectContaining({ mobile: "", base_modified: "v1" }));
  expect(writes[0]).not.toHaveProperty("phone");
  expect(writes[0]).not.toHaveProperty("email");
});

it("discards stale contact edits and omits fresh unchanged contacts after review", async () => {
  const contacts = { mobile: "0812345678", phone: "", email: null, editable_contact_fields: ["mobile", "phone", "email"] };
  const { writes, refresh } = enrolledProfile("stale", null, contacts);
  const user = userEvent.setup();
  await openEnrolled(user);
  await user.type(screen.getByRole("textbox", { name: "โทรศัพท์" }), "023456789");
  await user.click(screen.getByRole("button", { name: "บันทึก" }));
  const reload = await screen.findByRole("button", { name: "โหลดข้อมูลผู้ป่วยล่าสุด" });
  expect(writes[0]).toEqual(expect.objectContaining({ phone: "023456789", base_modified: "v1" }));
  expect(writes[0]).not.toHaveProperty("mobile");
  contacts.phone = "02-999-9999";
  refresh();
  await user.click(reload);
  await waitFor(() => expect(screen.getByRole("textbox", { name: "โทรศัพท์" })).toHaveValue(contacts.phone));
  await user.click(screen.getByRole("button", { name: "บันทึก" }));
  await waitFor(() => expect(writes).toHaveLength(2));
  expect(writes[1]).toEqual(expect.objectContaining({ base_modified: "v2" }));
  expect(writes[1]).not.toHaveProperty("phone");
  expect(writes[1]).not.toHaveProperty("mobile");
  expect(writes[1]).not.toHaveProperty("email");
});

it("drops contact edit access withdrawn on a same-revision read", async () => {
  const contacts: Record<string, unknown> = {
    phone: "02-345-6789", editable_contact_fields: ["phone"],
  };
  const { writes } = enrolledProfile(undefined, null, contacts);
  const user = userEvent.setup();
  await openEnrolled(user);
  const phone = screen.getByRole("textbox", { name: "โทรศัพท์" });
  await user.clear(phone);
  await user.type(phone, "02-999-9999");
  delete contacts.phone;
  contacts.email = "readable@example.test";
  await user.click(screen.getByRole("button", { name: "Refresh profile" }));
  expect(await screen.findByText("readable@example.test")).toBeVisible();
  expect(screen.queryByRole("textbox", { name: "โทรศัพท์" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "บันทึก" }));
  await waitFor(() => expect(writes).toHaveLength(1));
  expect(writes[0]).not.toHaveProperty("phone");
});

it.each([["DOC", true], ["REC", false]] as const)("does not reuse contact values in %s (selected: %s)", async (role, explicit) => {
  const { setWorkspace } = enrolledProfile(undefined, null, {
    email: "private@example.test", editable_contact_fields: ["email"],
  });
  const user = userEvent.setup();
  expect(await screen.findByText("private@example.test")).toBeVisible();
  await openEnrolled(user);
  expect(screen.getByRole("textbox", { name: "อีเมล" })).toHaveValue("private@example.test");
  setWorkspace(role, explicit);
  await user.click(screen.getByRole("button", { name: "Refresh workspace" }));
  expect(await screen.findByRole("button", { name: "ลองใหม่" })).toBeVisible();
  expect(screen.queryByText("private@example.test")).not.toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "อีเมล" })).not.toBeInTheDocument();
});

it.each([true, "malformed"] as const)("does not display cached demographics when a revisit fails (%s)", async (failure) => {
  const { failRead, refresh } = enrolledProfile(undefined, "2000-01-01");
  const user = userEvent.setup();
  await screen.findByRole("heading", { name: "Original" });
  expect(screen.getByText("วันเกิด")).toBeVisible();
  await user.click(screen.getByRole("link", { name: "Another patient" }));
  await screen.findByRole("heading", { name: "Second" });

  failRead(failure);
  await user.click(screen.getByRole("link", { name: "Original patient" }));
  await waitFor(() => {
    expect(
      screen.queryByRole("button", { name: "ลองใหม่" }) ??
      screen.getByText("โหลดข้อมูลผู้ป่วยล่าสุดไม่ได้ กรุณาลองอีกครั้ง"),
    ).toBeVisible();
  });
  expect(screen.queryByRole("heading", { name: "Original" })).not.toBeInTheDocument();
  expect(screen.queryByText("วันเกิด")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "แก้ไขข้อมูลผู้ป่วย" })).not.toBeInTheDocument();

  failRead(false);
  refresh();
  await user.click(screen.getByRole("button", { name: "ลองใหม่" }));
  expect(await screen.findByRole("heading", { name: "Current" })).toBeVisible();
});

it("rejects an incomplete native date but accepts deliberately clearing it", async () => {
  const { writes } = enrolledProfile(undefined, "2000-01-01");
  const user = userEvent.setup();
  await openEnrolled(user);
  const date = screen.getByLabelText(/วันเกิด/);
  expect(date).toHaveValue("2000-01-01");
  fireEvent.change(date, { target: { value: "" } });
  // jsdom cannot type individual segments of a native date input. Both
  // states return an empty value; only the incomplete one reports badInput.
  const badInput = vi.spyOn((date as HTMLInputElement).validity, "badInput", "get").mockReturnValue(true);
  await user.click(screen.getByRole("button", { name: "บันทึก" }));
  expect(screen.queryByRole("alert")).toHaveTextContent("หากระบุวันเกิด");
  expect(writes).toEqual([]);

  badInput.mockReturnValue(false);
  await user.click(screen.getByRole("button", { name: "บันทึก" }));
  expect(await screen.findByText("บันทึกข้อมูลผู้ป่วยแล้ว")).toBeVisible();
  expect(writes).toEqual([expect.objectContaining({ dob: "" })]);
});

it("never attaches a refreshed revision to the open draft", async () => {
  const { writes, refresh } = enrolledProfile();
  const user = userEvent.setup();
  await openEnrolled(user);
  await user.type(screen.getByLabelText("ชื่อ"), " draft");
  refresh();
  await user.click(screen.getByRole("button", { name: "Refresh profile" }));
  await screen.findByRole("heading", { name: "Current" });
  expect(screen.getByLabelText("ชื่อ")).toHaveValue("Original draft");
  expect(screen.getByRole("button", { name: "บันทึก" })).toBeDisabled();
  expect(writes).toEqual([]);
  await user.click(screen.getByRole("button", { name: "โหลดข้อมูลผู้ป่วยล่าสุด" }));
  expect(screen.getByLabelText("ชื่อ")).toHaveValue("Current");
  await user.click(screen.getByRole("button", { name: "บันทึก" }));
  expect(await screen.findByText("บันทึกข้อมูลผู้ป่วยแล้ว")).toBeVisible();
  expect(writes).toEqual([expect.objectContaining({ base_modified: "v2", first_name: "Current" })]);
});

it("does not carry an open draft to another patient", async () => {
  const { writes } = enrolledProfile();
  const user = userEvent.setup();
  await openEnrolled(user);
  await user.type(screen.getByLabelText("ชื่อ"), " draft");
  await user.click(screen.getByRole("link", { name: "Another patient" }));
  await screen.findByRole("heading", { name: "Second" });
  expect(screen.queryByLabelText("ชื่อ")).toBeNull();
  await openEnrolled(user);
  expect(screen.getByLabelText("ชื่อ")).toHaveValue("Second");
  expect(writes).toEqual([]);
});

it.each(["stale", "unknown"] as const)("requires successful fresh review after %s", async (outcome) => {
  const { writes, refresh, failRead } = enrolledProfile(outcome);
  const user = userEvent.setup();
  await openEnrolled(user);
  await user.type(screen.getByLabelText("ชื่อ"), " draft");
  await user.click(screen.getByRole("button", { name: "บันทึก" }));
  const notice = outcome === "stale" ? /ข้อมูลผู้ป่วยมีการเปลี่ยนแปลง/ : /ยังไม่ยืนยันผลการบันทึก/;
  expect(await screen.findByText(notice)).toHaveAttribute("role", "alert");
  expect(screen.getByRole("button", { name: "บันทึก" })).toBeDisabled();
  failRead(true);
  await user.click(screen.getByRole("button", { name: "โหลดข้อมูลผู้ป่วยล่าสุด" }));
  expect(await screen.findByText("โหลดข้อมูลผู้ป่วยล่าสุดไม่ได้ กรุณาลองอีกครั้ง")).toHaveAttribute("role", "alert");
  expect(screen.getByRole("button", { name: "บันทึก" })).toBeDisabled();
  expect(writes).toHaveLength(1);
  failRead(false);
  refresh();
  await user.click(screen.getByRole("button", { name: "โหลดข้อมูลผู้ป่วยล่าสุด" }));
  await waitFor(() => expect(screen.getByLabelText("ชื่อ")).toHaveValue("Current"));
  expect(writes).toHaveLength(1);
  await user.click(screen.getByRole("button", { name: "บันทึก" }));
  expect(await screen.findByText("บันทึกข้อมูลผู้ป่วยแล้ว")).toBeVisible();
  expect(writes[0]).toEqual(expect.objectContaining({ base_modified: "v1", first_name: "Original draft" }));
  expect(writes[1]).toEqual(expect.objectContaining({ base_modified: "v2", first_name: "Current" }));
});

it.each([
  ["enabled", "read_only", true, false],
  ["read_only", "enabled", false, true],
  ["read_only", "read_only", false, false],
  ["enabled", "enabled", true, true],
] as const)("shows native create/edit only for each enabled capability (%s, %s)", async (create, update, showCreate, showEdit) => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  renderWithFixtures(<Routes>
    <Route path="/" element={<PatientDirectoryPage />} />
    <Route path="/clinic/patients/:id" element={<PatientProfilePage />} />
  </Routes>, { path: "/" });
  server.use(
    http.get("/api/method/clinic_ui.api.session.bootstrap", () => HttpResponse.json({ message: {
      mode: "live", sessionEpoch: "epoch", user: { id: "u", displayName: "User", roles: ["DOC"] },
      capabilities: { "read.patient": "enabled", "write.patient.create": create, "write.patient.update": update }, csrfToken: "csrf",
    } })),
    http.get("/api/method/clinic_ui.api.directory.synthetic_patients", () => HttpResponse.json({ message: { items: [{ workspace_patient_id: "WS-1", display_name: "Patient One" }] } })),
    http.get("/api/method/clinic_ui.api.patients.view", () => HttpResponse.json({ message: {
      workspace_patient_id: "WS-1", display_name: "Patient One", first_name: "Patient", last_name: "One",
      sex: "Female", dob: "1990-01-02", status: "Active", modified: "version", editable: true,
    } })),
  );
  await screen.findByText("Patient One");
  expect(Boolean(screen.queryByRole("button", { name: "เพิ่มผู้ป่วยจำลอง" }))).toBe(showCreate);
  const link = screen.getByRole("link", { name: /Patient One/ });
  await userEvent.click(link);
  await screen.findByRole("heading", { name: "Patient One" });
  expect(screen.getByTestId("patient-id")).toHaveTextContent("WS-1");
  expect(Boolean(screen.queryByRole("button", { name: "แก้ไขผู้ป่วยจำลอง" }))).toBe(showEdit);
});

it.each([false, undefined])("keeps profile visible without edit when editable is %s", async (editable) => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  renderWithFixtures(<Routes><Route path="/clinic/patients/:id" element={<PatientProfilePage />} /></Routes>, { path: "/clinic/patients/WS-1" });
  server.use(
    http.get("/api/method/clinic_ui.api.session.bootstrap", () => HttpResponse.json({ message: {
      mode: "live", sessionEpoch: "epoch", user: { id: "other", displayName: "Other", roles: ["DOC"] },
      capabilities: { "read.patient": "enabled", "write.patient.update": "enabled" }, csrfToken: "csrf",
    } })),
    http.get("/api/method/clinic_ui.api.patients.view", () => HttpResponse.json({ message: {
      workspace_patient_id: "WS-1", display_name: "Patient One", first_name: "Patient", last_name: "One",
      sex: "Female", dob: "1990-01-02", status: "Active", modified: "version",
      ...(editable === undefined ? {} : { editable }),
    } })),
  );
  expect(await screen.findByRole("heading", { name: "Patient One" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "แก้ไขผู้ป่วยจำลอง" })).toBeNull();
  if (editable === false)
    expect(screen.getByText("ไม่สามารถแก้ไขข้อมูลรายการนี้ได้")).toHaveAttribute("role", "status");
  else
    expect(screen.queryByText("ไม่สามารถแก้ไขข้อมูลรายการนี้ได้")).toBeNull();
});

it("refreshes the native directory after a confirmed creation without an acknowledgement", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.clear();
  let created = false;
  let directoryReads = 0;
  const requests: string[] = [];
  renderWithFixtures(<PatientDirectoryPage />);
  server.use(
    http.get("/api/method/clinic_ui.api.session.bootstrap", () => HttpResponse.json({ message: {
      mode: "live", sessionEpoch: "epoch", user: { id: "u", displayName: "User", roles: ["DOC"] },
      capabilities: { "read.patient": "enabled", "write.patient.create": "enabled" }, csrfToken: "csrf",
    } })),
    http.get("/api/method/clinic_ui.api.directory.synthetic_patients", () => {
      directoryReads += 1;
      return HttpResponse.json({ message: { items: created ? [{ workspace_patient_id: "WS-new", display_name: "Test Patient" }] : [] } });
    }),
    http.post("/api/method/clinic_ui.api.patients.create", () => {
      requests.push("create");
      created = true;
      // Canonical backend fields need not repeat what the form submitted.
      return HttpResponse.json({ message: { status: "created", patient: {
        workspace_patient_id: "PAT-0001", display_name: "TEST PATIENT", first_name: "TEST", last_name: "PATIENT", sex: "Female", dob: "2000-01-01", status: "Active", modified: "v1",
      } } });
    }),
    http.post("/api/method/clinic_ui.api.patients.ack", () => {
      requests.push("ack");
      return HttpResponse.json({ message: { acknowledged: true } });
    }),
    nativeGenders(),
  );
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "เพิ่มผู้ป่วยจำลอง" }));
  await user.type(screen.getByLabelText("ชื่อ"), "Test");
  await user.type(screen.getByLabelText("นามสกุล"), "Patient");
  const sex = screen.getByLabelText("เพศ");
  await waitFor(() =>
    expect(
      Array.from((sex as HTMLSelectElement).options).map(
        (option) => option.value,
      ),
    ).toContain("Other"),
  );
  await user.selectOptions(sex, "Other");
  await user.type(screen.getByLabelText("วันเกิด"), "2000-01-01");
  await user.click(screen.getByRole("button", { name: "บันทึก" }));
  expect(await screen.findByText("Test Patient")).toBeVisible();
  expect(directoryReads).toBe(2);
  expect(requests).toEqual(["create"]);
});

it("renders a stale refusal as a known failure without retrying", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.clear();
  let directoryReads = 0;
  const creates: string[] = [];
  renderWithFixtures(<PatientDirectoryPage />);
  server.use(
    http.get("/api/method/clinic_ui.api.session.bootstrap", () => HttpResponse.json({ message: {
      mode: "live", sessionEpoch: "epoch", user: { id: "u", displayName: "User", roles: ["DOC"] },
      capabilities: { "read.patient": "enabled", "write.patient.create": "enabled" }, csrfToken: "csrf",
    } })),
    http.get("/api/method/clinic_ui.api.directory.synthetic_patients", () => {
      directoryReads += 1;
      return HttpResponse.json({ message: { items: [] } });
    }),
    http.post("/api/method/clinic_ui.api.patients.create", () => {
      creates.push("create");
      return HttpResponse.json({ message: { code: "STALE_VERSION" } }, { status: 409 });
    }),
    nativeGenders(),
  );
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "เพิ่มผู้ป่วยจำลอง" }));
  await user.type(screen.getByLabelText("ชื่อ"), "Test");
  await user.type(screen.getByLabelText("นามสกุล"), "Patient");
  const sex = screen.getByLabelText("เพศ");
  await waitFor(() =>
    expect(
      Array.from((sex as HTMLSelectElement).options).map(
        (option) => option.value,
      ),
    ).toContain("Other"),
  );
  await user.selectOptions(sex, "Other");
  await user.type(screen.getByLabelText("วันเกิด"), "2000-01-01");
  await user.click(screen.getByRole("button", { name: "บันทึก" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("ข้อมูลผู้ป่วยมีการเปลี่ยนแปลงตั้งแต่เปิดรายการนี้");
  expect(screen.getByRole("alert")).not.toHaveTextContent("ยังไม่ยืนยันผลการบันทึก");
  expect(directoryReads).toBe(2);
  expect(creates).toHaveLength(1);
  expect(screen.getByRole("button", { name: "บันทึก" })).toBeEnabled();
});

it("reports an unknown outcome and refreshes records before a repeat", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.clear();
  let directoryReads = 0;
  const creates: string[] = [];
  renderWithFixtures(<PatientDirectoryPage />);
  server.use(
    http.get("/api/method/clinic_ui.api.session.bootstrap", () => HttpResponse.json({ message: {
      mode: "live", sessionEpoch: "epoch", user: { id: "u", displayName: "User", roles: ["DOC"] },
      capabilities: { "read.patient": "enabled", "write.patient.create": "enabled" }, csrfToken: "csrf",
    } })),
    http.get("/api/method/clinic_ui.api.directory.synthetic_patients", () => {
      directoryReads += 1;
      return HttpResponse.json({ message: { items: [] } });
    }),
    http.post("/api/method/clinic_ui.api.patients.create", () => {
      creates.push("create");
      // Malformed success: the browser cannot tell whether the row was written.
      return HttpResponse.json({ message: { status: "created" } });
    }),
    nativeGenders(),
  );
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "เพิ่มผู้ป่วยจำลอง" }));
  await user.type(screen.getByLabelText("ชื่อ"), "Test");
  await user.type(screen.getByLabelText("นามสกุล"), "Patient");
  const sex = screen.getByLabelText("เพศ");
  await waitFor(() =>
    expect(
      Array.from((sex as HTMLSelectElement).options).map(
        (option) => option.value,
      ),
    ).toContain("Other"),
  );
  await user.selectOptions(sex, "Other");
  await user.type(screen.getByLabelText("วันเกิด"), "2000-01-01");
  await user.click(screen.getByRole("button", { name: "บันทึก" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("ข้อมูลผู้ป่วยล่าสุด");
  expect(directoryReads).toBe(2);
  expect(creates).toHaveLength(1);
  expect(screen.getByRole("button", { name: "บันทึก" })).toBeEnabled();
});

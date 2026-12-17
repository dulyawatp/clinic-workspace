import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP, nativeSession, postSpy } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { PharmacyMovementsPage } from "./PharmacyMovementsPage";
import { PharmacyReceivePage } from "./PharmacyReceivePage";

const RECEIVE = "/api/method/clinic_ui.api.stock_write.receive";
const TRANSFER = "/api/method/clinic_ui.api.stock_write.transfer";
const ADJUST = "/api/method/clinic_ui.api.stock_write.adjust";
const ACK = "/api/method/clinic_ui.api.stock_write.ack";
const ITEMS = "/api/resource/Item";
const WAREHOUSES = "/api/resource/Warehouse";
const TOKEN = "a".repeat(64);

const ENABLED_STOCK = {
  "write.stock.receive": "enabled",
  "write.stock.transfer": "enabled",
  "write.stock.adjust": "enabled",
} as const;

function serve(caps: Record<string, string>, role: "PHA" | "ADM" = "PHA") {
  server.use(
    http.get(NATIVE_BOOTSTRAP, () => nativeSession(role, caps)),
    http.get("/api/resource/Stock%20Ledger%20Entry", () => HttpResponse.json({ data: [] })),
  );
}

function ack() {
  return HttpResponse.json({ message: { acknowledged: true } });
}

beforeEach(() => {
  localStorage.clear();
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
});

afterEach(() => {
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
  vi.restoreAllMocks();
});

const item = { name: "ITEM-1", item_code: "ITEM-1", item_name: "Fictional gauze", stock_uom: "Box",
  is_stock_item: 1, has_batch_no: 0, disabled: 0 };

async function searchItem(user: ReturnType<typeof userEvent.setup>) {
  await user.type(await screen.findByRole("searchbox"), "ITEM-1");
  await user.click(screen.getByRole("button", { name: "ค้นหา" }));
}

it("lets staff select an exact stock item when receipt posting is unavailable without posting", async () => {
  serve({ "read.patient": "enabled" });
  const write = vi.fn();
  server.use(
    http.get("/api/resource/Item", ({ request }) => {
      const params = new URL(request.url).searchParams;
      expect(JSON.parse(params.get("filters")!)).toEqual({ is_stock_item: 1, disabled: 0 });
      expect(JSON.parse(params.get("or_filters")!)).toEqual([
        ["item_code", "like", "%ITEM-1%"], ["item_name", "like", "%ITEM-1%"],
      ]);
      return HttpResponse.json({ data: [item] });
    }),
    http.post(RECEIVE, write), http.post(ACK, write),
  );
  renderWithFixtures(<PharmacyReceivePage />, {
    role: "PHA",
    sessionMode: "live",
    path: ROUTES.pharmacyReceive,
  });
  const user = userEvent.setup();
  await searchItem(user);
  await user.click(await screen.findByRole("button", { name: /Fictional gauze.*ITEM-1/ }));
  expect(screen.getByRole("status", { name: "สินค้าที่เลือก" })).toHaveTextContent(/Fictional gauze.*ITEM-1/);
  expect(screen.getByText(/ยังบันทึกการรับสินค้าไม่ได้/)).toBeVisible();
  expect(screen.queryByTestId("stock-write-form")).toBeNull();
  expect(write).not.toHaveBeenCalled();
});

it.each([200, 503])("separates an empty item search from unavailable results (HTTP %s)", async (status) => {
  serve({});
  server.use(http.get("/api/resource/Item", () => HttpResponse.json({ data: [] }, { status })));
  renderWithFixtures(<PharmacyReceivePage />, { role: "PHA", sessionMode: "live", path: ROUTES.pharmacyReceive });
  await searchItem(userEvent.setup());
  const empty = "ไม่พบสินค้าที่ตรงกับการค้นหา";
  const unavailable = "ค้นหาสินค้าไม่ได้ในขณะนี้";
  expect(await screen.findByText(status === 200 ? empty : unavailable)).toBeVisible();
  expect(screen.queryByText(status === 200 ? unavailable : empty)).not.toBeInTheDocument();
});

it("receives one line, acks once, and hides the native reference", async () => {
  const user = userEvent.setup();
  const bodies: Record<string, unknown>[] = [];
  serve(ENABLED_STOCK);
  server.use(
    http.get("/api/resource/Item", () => HttpResponse.json({ data: [item] })),
    http.post(RECEIVE, async ({ request }) => {
      bodies.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({
        message: {
          status: "received",
          movement: {
            kind: "stock_receive",
            item_code: "ITEM-1",
            warehouse: "WH-1",
            qty: 4,
            batch: "BATCH-1",
          },
          ackToken: TOKEN,
        },
      });
    }),
    http.post(ACK, ack),
  );
  renderWithFixtures(<PharmacyReceivePage />, {
    role: "PHA",
    sessionMode: "live",
    path: ROUTES.pharmacyReceive,
  });
  expect(within(await screen.findByTestId("stock-write-form"))
    .getByRole("button", { name: "ยืนยันรับสินค้า" })).toBeDisabled();
  await searchItem(user);
  await user.click(await screen.findByRole("button", { name: /Fictional gauze.*ITEM-1/ }));
  expect(bodies).toHaveLength(0);
  const form = screen.getByTestId("stock-write-form");
  expect(within(form).getByLabelText("รหัสสินค้า")).toHaveValue("ITEM-1");
  await user.type(within(form).getByLabelText("จำนวน"), "4");
  await user.type(within(form).getByLabelText("คลัง"), "WH-1");
  await user.type(within(form).getByLabelText("ผู้จำหน่าย"), "SUP-1");
  await user.type(within(form).getByLabelText("เลขล็อต"), "BATCH-1");
  await user.click(
    within(form).getByRole("button", { name: "ยืนยันรับสินค้า" }),
  );

  await waitFor(() => expect(bodies).toHaveLength(1));
  expect(bodies[0]).toMatchObject({
    item_code: "ITEM-1",
    qty: 4,
    warehouse: "WH-1",
    supplier: "SUP-1",
    batch_id: "BATCH-1",
  });
  expect(typeof bodies[0]?.operation_key).toBe("string");
  expect(bodies[0]).not.toHaveProperty("docstatus");
  expect(await screen.findByText("รับสินค้าแล้ว")).toBeTruthy();
  expect(within(form).queryByText(/PR-/)).toBeNull();
});

it("transfers between two warehouses and shows the native reference", async () => {
  const user = userEvent.setup();
  const bodies: Record<string, unknown>[] = [];
  serve(ENABLED_STOCK);
  server.use(
    http.post(TRANSFER, async ({ request }) => {
      bodies.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({
        message: {
          status: "transferred",
          stock_entry: { stock_entry_id: "STE-1", docstatus: 1 },
        },
      });
    }),
    http.post(ACK, ack),
  );
  renderWithFixtures(<PharmacyMovementsPage />, {
    role: "PHA",
    sessionMode: "live",
    path: ROUTES.pharmacyMovements,
  });
  const form = await screen.findByRole("region", {
    name: "โอนย้ายสินค้าระหว่างคลัง",
  });
  await user.type(within(form).getByLabelText("บริษัท"), "Clinic");
  await user.type(within(form).getByLabelText("รหัสสินค้า"), "ITEM-1");
  await user.type(within(form).getByLabelText("จำนวน"), "2");
  await user.type(within(form).getByLabelText("คลังต้นทาง"), "WH-1");
  await user.type(within(form).getByLabelText("คลังปลายทาง"), "WH-2");
  await user.type(within(form).getByLabelText("เลขล็อต"), "BATCH-1");
  await user.click(
    within(form).getByRole("button", { name: "ยืนยันโอนย้าย" }),
  );

  await waitFor(() => expect(bodies).toHaveLength(1));
  expect(bodies[0]).toMatchObject({
    company: "Clinic",
    item_code: "ITEM-1",
    qty: 2,
    source_warehouse: "WH-1",
    target_warehouse: "WH-2",
    batch_id: "BATCH-1",
  });
  expect(await screen.findByText("โอนย้ายแล้ว: STE-1")).toBeTruthy();
});

const catalogItem = { name: "ITEM-2", item_code: "ITEM-2", item_name: "Sterile Gauze", stock_uom: "Pack",
  disabled: 0, is_stock_item: 1, has_batch_no: 0 };

async function openTransferSearch() {
  localStorage.setItem(LOCALE_KEY, "en");
  serve({ ...ENABLED_STOCK, "read.inventory": "read_only" });
  server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({ message: {
    mode: "live", sessionEpoch: "transfer-epoch",
    user: { id: "native|pha", displayName: "Pharmacy staff", roles: ["PHA"] },
    eligibleWorkspaces: ["PHA", "ADM"],
    capabilities: { ...ENABLED_STOCK, "read.inventory": "read_only" },
    csrfToken: "native-csrf",
  } })));
  renderWithFixtures(<PharmacyMovementsPage />, {
    role: "PHA", sessionMode: "live", path: ROUTES.pharmacyMovements,
  });
  const form = within(await screen.findByRole("region", { name: "Transfer stock between warehouses" }));
  const user = userEvent.setup();
  return { form, user };
}

it("looks up catalogue items only on request and copies only the explicitly chosen exact code", async () => {
  const queries: URL[] = [];
  server.use(http.get(ITEMS, ({ request }) => {
    queries.push(new URL(request.url));
    return HttpResponse.json({ data: [
      catalogItem, { ...catalogItem, name: "ITEM-3", item_code: "ITEM-3", disabled: 1 },
    ] });
  }));
  const { form, user } = await openTransferSearch();
  const exact = form.getByRole("textbox", { name: /item code/i });
  const batch = form.getByRole("textbox", { name: /batch/i });
  await user.type(exact, "ITEM-1");
  await user.type(batch, "BATCH-1");
  await user.click(form.getByRole("button", { name: "Find stock item" }));
  const query = form.getByRole("searchbox", { name: "Item name or code" });
  expect(query).toHaveFocus();
  await user.type(query, "gauze");
  expect(queries).toHaveLength(0);
  await user.keyboard("{Enter}");
  const choice = await form.findByRole("button", { name: /Sterile Gauze.*ITEM-2/ });
  expect(queries).toHaveLength(1);
  expect(queries.map((url) => JSON.parse(url.searchParams.get("filters") ?? "null")))
    .toEqual([{ is_stock_item: 1, disabled: 0 }]);
  expect(exact).toHaveValue("ITEM-1");
  expect(form.queryByRole("button", { name: /ITEM-3/ })).toBeNull();
  await user.click(choice);
  expect(exact).toHaveValue("ITEM-2");
  expect(exact).toHaveFocus();
  expect(batch).toHaveValue("");
  expect(form.queryByRole("searchbox")).toBeNull();
});

it("finds Saline 0.9% by literal name and selects its exact item code", async () => {
  server.use(http.get(ITEMS, ({ request }) => {
    const params = new URL(request.url).searchParams;
    const names: [string, string, string][] = JSON.parse(params.get("or_filters") ?? "[]");
    const matchesName = names.some(([field, operator, value]) => field === "item_name" &&
      ((operator === "=" && value === "Saline 0.9%") ||
        (operator === "like" && value === "%Saline 0.9\\%%")));
    return HttpResponse.json({ data: matchesName ? [{
      ...catalogItem, name: "SALINE-009", item_code: "SALINE-009", item_name: "Saline 0.9%",
    }] : [] });
  }));
  const { form, user } = await openTransferSearch();
  await user.click(form.getByRole("button", { name: "Find stock item" }));
  await user.type(form.getByRole("searchbox", { name: "Item name or code" }), "Saline 0.9%{Enter}");
  const result = await form.findByRole("button", { name: "Saline 0.9% · SALINE-009" });
  expect(form.getByRole("textbox", { name: "Item code" })).toHaveValue("");
  await user.click(result);
  expect(form.getByRole("textbox", { name: "Item code" })).toHaveValue("SALINE-009");
});

it.each([
  [403, "You do not have access to search stock items."],
  [503, "Could not search stock items. Try again or enter the exact code."],
  [200, "No stock items found."],
] as const)("keeps manual entry available when item search returns %s", async (status, message) => {
  server.use(http.get(ITEMS, () => HttpResponse.json({ data: [] }, { status })));
  const { form, user } = await openTransferSearch();
  await user.click(form.getByRole("button", { name: "Find stock item" }));
  await user.type(form.getByRole("searchbox", { name: "Item name or code" }), "gauze");
  await user.click(form.getByRole("button", { name: "Search items" }));
  expect(await form.findByText(message)).toBeVisible();
  const exact = form.getByRole("textbox", { name: /item code/i });
  await user.type(exact, "MANUAL");
  expect(exact).toHaveValue("MANUAL");
});

it("discards an in-flight result as soon as its search term changes", async () => {
  let signal: AbortSignal | undefined;
  let finish!: () => void;
  const pending = new Promise<void>((resolve) => { finish = resolve; });
  server.use(http.get(ITEMS, async ({ request }) => {
    if (request.url.includes("gauze")) {
      signal = request.signal;
      await pending;
      return HttpResponse.json({ data: [catalogItem] });
    }
    return HttpResponse.json({ data: [{ ...catalogItem, item_name: "Syringe" }] });
  }));
  const { form, user } = await openTransferSearch();
  try {
    await user.click(form.getByRole("button", { name: "Find stock item" }));
    const query = form.getByRole("searchbox");
    await user.type(query, "gauze{Enter}");
    await waitFor(() => expect(signal).toBeDefined());
    await user.clear(query);
    expect(signal?.aborted).toBe(true);
    await user.type(query, "syringe{Enter}");
    expect(await form.findByRole("button", { name: /Syringe/ })).toBeVisible();
  } finally {
    await act(async () => finish());
  }
  expect(form.queryByRole("button", { name: /Sterile Gauze/ })).toBeNull();
});

it("searches warehouse names only after company entry and applies each choice to its own field", async () => {
  const companies: string[] = [];
  server.use(http.get(WAREHOUSES, ({ request }) => {
    const filters = new URL(request.url).searchParams.get("filters") ?? "";
    companies.push(filters);
    const name = filters.includes("Dispatch") ? "Dispatch Warehouse" : "Receiving Warehouse";
    return HttpResponse.json({ data: [{ name, company: "Clinic A", disabled: 0 }] });
  }));
  const { form, user } = await openTransferSearch();
  const sourceSearch = form.getByRole("button", { name: "Find source warehouse" });
  const targetSearch = form.getByRole("button", { name: "Find destination warehouse" });
  expect(sourceSearch).toBeDisabled();
  expect(targetSearch).toBeDisabled();
  expect(companies).toHaveLength(0);
  await user.type(form.getByRole("textbox", { name: "Company" }), "Clinic A");
  const source = form.getByRole("textbox", { name: "Source warehouse" });
  const target = form.getByRole("textbox", { name: "Target warehouse" });
  await user.type(source, "Unconfirmed Source");
  await user.type(form.getByRole("textbox", { name: /batch/i }), "BATCH-1");
  await user.click(form.getByRole("button", { name: "Find source warehouse" }));
  await user.type(form.getByRole("searchbox", { name: "Warehouse name" }), "Dispatch{Enter}");
  const sourceChoice = await form.findByRole("button", { name: "Dispatch Warehouse" });
  expect(source).toHaveValue("Unconfirmed Source");
  await user.click(sourceChoice);
  expect(source).toHaveValue("Dispatch Warehouse");
  expect(target).toHaveValue("");
  expect(form.getByRole("textbox", { name: /batch/i })).toHaveValue("");
  await user.click(form.getByRole("button", { name: "Find destination warehouse" }));
  await user.type(form.getByRole("searchbox", { name: "Warehouse name" }), "Receiving{Enter}");
  await user.click(await form.findByRole("button", { name: "Receiving Warehouse" }));
  expect(target).toHaveValue("Receiving Warehouse");
  expect(source).toHaveValue("Dispatch Warehouse");
  expect(companies).toHaveLength(2);
  expect(companies.every((filters) => filters.includes("Clinic A"))).toBe(true);
});

it("does not keep an old warehouse choice or an in-flight search after company change", async () => {
  let signal: AbortSignal | undefined;
  let finish!: () => void;
  const pending = new Promise<void>((resolve) => { finish = resolve; });
  server.use(http.get(WAREHOUSES, async ({ request }) => {
    if (request.url.includes("Slow")) {
      signal = request.signal;
      await pending;
    }
    return HttpResponse.json({ data: [{ name: "Clinic A Warehouse", company: "Clinic A", disabled: 0 }] });
  }));
  const { form, user } = await openTransferSearch();
  const company = form.getByRole("textbox", { name: "Company" });
  await user.type(company, "Clinic A");
  try {
    await user.click(form.getByRole("button", { name: "Find source warehouse" }));
    await user.type(form.getByRole("searchbox"), "Clinic{Enter}");
    await user.click(await form.findByRole("button", { name: "Clinic A Warehouse" }));
    await user.click(form.getByRole("button", { name: "Find destination warehouse" }));
    await user.type(form.getByRole("searchbox"), "Slow{Enter}");
    await waitFor(() => expect(signal).toBeDefined());
    await user.clear(company);
    await user.type(company, "Clinic B");
    expect(signal?.aborted).toBe(true);
    expect(form.getByRole("textbox", { name: "Source warehouse" })).toHaveValue("");
    expect(form.queryByRole("searchbox")).toBeNull();
  } finally {
    await act(async () => finish());
  }
  expect(form.queryByRole("button", { name: "Clinic A Warehouse" })).toBeNull();
});

it("clears a previously entered batch when the exact item or source warehouse changes", async () => {
  serve(ENABLED_STOCK);
  renderWithFixtures(<PharmacyMovementsPage />, {
    role: "PHA", sessionMode: "live", path: ROUTES.pharmacyMovements,
  });
  const form = within(await screen.findByRole("region", { name: "โอนย้ายสินค้าระหว่างคลัง" }));
  const user = userEvent.setup();
  const item = form.getByLabelText("รหัสสินค้า");
  const source = form.getByLabelText("คลังต้นทาง");
  const batch = form.getByLabelText("เลขล็อต");
  await user.type(item, "ITEM");
  await user.type(source, "WH-1");
  await user.type(batch, "BATCH-1");
  await user.type(item, "-2");
  expect(batch).toHaveValue("");
  await user.type(batch, "BATCH-2");
  await user.type(source, "-2");
  expect(batch).toHaveValue("");
});

it("shows an unknown transfer outcome for a malformed success without retrying", async () => {
  const user = userEvent.setup();
  serve(ENABLED_STOCK);
  server.use(
    http.post(TRANSFER, () =>
      HttpResponse.json({
        message: {
          status: "transferred",
          stock_entry: { stock_entry_id: "STE-1" },
        },
      }),
    ),
  );
  const { posts, stop } = postSpy();
  try {
    renderWithFixtures(<PharmacyMovementsPage />, {
      role: "PHA",
      sessionMode: "live",
      path: ROUTES.pharmacyMovements,
    });
    const form = await screen.findByRole("region", {
      name: "โอนย้ายสินค้าระหว่างคลัง",
    });
    await user.type(within(form).getByLabelText("บริษัท"), "Clinic");
    await user.type(within(form).getByLabelText("รหัสสินค้า"), "ITEM-1");
    await user.type(within(form).getByLabelText("จำนวน"), "2");
    await user.type(within(form).getByLabelText("คลังต้นทาง"), "WH-1");
    await user.type(within(form).getByLabelText("คลังปลายทาง"), "WH-2");
    await user.click(
      within(form).getByRole("button", { name: "ยืนยันโอนย้าย" }),
    );
    expect(
      await within(form).findByText(
        /ไม่ทราบผลการโอนย้าย ตรวจสอบรายการเคลื่อนไหวสต็อกก่อนส่งอีกครั้ง/,
      ),
    ).toBeVisible();
    expect(screen.queryByText(/โอนย้ายแล้ว|STE-1/)).not.toBeInTheDocument();
    expect(posts.map((url) => new URL(url).pathname)).toEqual([TRANSFER]);
  } finally {
    stop();
  }
});
it("sends native reconciliation fields and shows server validation", async () => {
  const user = userEvent.setup();
  const bodies: Record<string, unknown>[] = [];
  serve(ENABLED_STOCK, "ADM");
  server.use(
    http.post(ADJUST, async ({ request }) => {
      bodies.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json(
        { message: { code: "VALIDATION" } },
        { status: 417 },
      );
    }),
  );
  renderWithFixtures(<PharmacyMovementsPage />, {
    role: "ADM",
    sessionMode: "live",
    path: ROUTES.pharmacyMovements,
  });
  const form = await screen.findByRole("region", {
    name: "กระทบยอดสินค้าบนเซิร์ฟเวอร์",
  });
  expect(screen.queryByText(/แบบฟอร์มนี้เก็บข้อมูลตัวอย่างในเบราว์เซอร์เท่านั้น/)).not.toBeInTheDocument();
  expect(within(form).getByText(/ส่งรายการกระทบยอดไปยังเซิร์ฟเวอร์และเปลี่ยนสต็อก/)).toBeTruthy();
  expect(within(form).getByRole("option", { name: "รายการปรับปรุง" })).toBeTruthy();
  await user.type(within(form).getByLabelText("รหัสสินค้า"), "ITEM-1");
  await user.type(within(form).getByLabelText("จำนวนที่นับได้"), "3");
  await user.type(within(form).getByLabelText("คลัง"), "WH-1");
  await user.selectOptions(within(form).getByLabelText("วัตถุประสงค์"), "Opening Stock");
  await user.type(within(form).getByLabelText("บริษัท"), "Clinic");
  await user.type(within(form).getByLabelText("ราคาประเมิน (ไม่บังคับ)"), "5");
  await user.type(within(form).getByLabelText("บัญชีค่าใช้จ่าย / ส่วนต่าง (ไม่บังคับ)"), "Opening - C");
  await user.click(
    within(form).getByRole("button", { name: "ยืนยันกระทบยอด" }),
  );

  await waitFor(() => expect(bodies).toHaveLength(1));
  expect(bodies[0]).toMatchObject({
    item_code: "ITEM-1",
    qty: 3,
    warehouse: "WH-1",
    purpose: "Opening Stock",
    company: "Clinic",
    valuation_rate: 5,
    expense_account: "Opening - C",
  });
  expect(bodies[0]).not.toHaveProperty("reason");
  expect(
    await screen.findByText(
      /เซิร์ฟเวอร์ปฏิเสธรายการนี้ ตรวจสินค้า ล็อต คลัง จำนวน หรือเอกสารอ้างอิง/,
    ),
  ).toBeTruthy();
});

it("reconciles with one POST and no acknowledgement or persisted lock", async () => {
  const user = userEvent.setup();
  const bodies: Record<string, unknown>[] = [];
  let acks = 0;
  serve(ENABLED_STOCK, "ADM");
  server.use(
    http.post(ADJUST, async ({ request }) => {
      bodies.push((await request.json()) as Record<string, unknown>);
      return HttpResponse.json({
        message: {
          status: "adjusted",
          reconciliation: { reconciliation_id: "SR-1", docstatus: 1 },
        },
      });
    }),
    http.post(ACK, () => {
      acks += 1;
      return ack();
    }),
  );
  renderWithFixtures(<PharmacyMovementsPage />, {
    role: "ADM",
    sessionMode: "live",
    path: ROUTES.pharmacyMovements,
  });
  const form = await screen.findByRole("region", {
    name: "กระทบยอดสินค้าบนเซิร์ฟเวอร์",
  });
  await user.selectOptions(within(form).getByLabelText("วัตถุประสงค์"), "Adjustment Entry");
  await user.type(within(form).getByLabelText("รหัสสินค้า"), "ITEM-1");
  await user.type(within(form).getByLabelText("จำนวนที่นับได้"), "3");
  await user.type(within(form).getByLabelText("คลัง"), "WH-1");
  await user.type(within(form).getByLabelText("บริษัท"), "Clinic");
  await user.click(
    within(form).getByRole("button", { name: "ยืนยันกระทบยอด" }),
  );

  expect(await screen.findByText("กระทบยอดแล้ว · SR-1")).toBeTruthy();
  expect(bodies).toHaveLength(1);
  expect(bodies[0]).toMatchObject({ purpose: "Adjustment Entry" });
  expect(bodies[0]).not.toHaveProperty("valuation_rate");
  expect(bodies[0]).not.toHaveProperty("expense_account");
  expect(acks).toBe(0);
  expect(
    Object.keys(localStorage).filter((key) =>
      key.includes("stock-write.pending"),
    ),
  ).toEqual([]);
});

it("shows an unknown outcome for a malformed success without retry or lock", async () => {
  const user = userEvent.setup();
  let calls = 0;
  serve(ENABLED_STOCK, "ADM");
  server.use(
    http.post(ADJUST, () => {
      calls += 1;
      return HttpResponse.json({ message: { status: "adjusted" } });
    }),
  );
  renderWithFixtures(<PharmacyMovementsPage />, {
    role: "ADM",
    sessionMode: "live",
    path: ROUTES.pharmacyMovements,
  });
  const form = await screen.findByRole("region", {
    name: "กระทบยอดสินค้าบนเซิร์ฟเวอร์",
  });
  await user.type(within(form).getByLabelText("รหัสสินค้า"), "ITEM-1");
  await user.type(within(form).getByLabelText("จำนวนที่นับได้"), "3");
  await user.type(within(form).getByLabelText("คลัง"), "WH-1");
  await user.type(within(form).getByLabelText("บริษัท"), "Clinic");
  await user.type(within(form).getByLabelText("ราคาประเมิน (ไม่บังคับ)"), "5");
  const submit = within(form).getByRole("button", { name: "ยืนยันกระทบยอด" });
  await user.click(submit);

  expect(
    await screen.findByText(
      /ผลลัพธ์ไม่แน่นอน ตรวจสอบรายการกระทบยอดสินค้าในระบบ Frappe ก่อนลองอีกครั้ง/,
    ),
  ).toBeTruthy();
  expect((submit as HTMLButtonElement).disabled).toBe(false);
  expect(within(form).queryByText(/กระทบยอดแล้ว/)).toBeNull();
  expect(calls).toBe(1);
});

it("keeps the lock on an uncertain outcome and never retries", async () => {
  const user = userEvent.setup();
  let calls = 0;
  serve(ENABLED_STOCK);
  server.use(
    http.get("/api/resource/Item", () => HttpResponse.json({ data: [item] })),
    http.post(RECEIVE, () => {
      calls += 1;
      return HttpResponse.json(
        { message: { code: "WRITE_LOCKED" } },
        { status: 409 },
      );
    }),
    http.post(ACK, ack),
  );
  renderWithFixtures(<PharmacyReceivePage />, {
    role: "PHA",
    sessionMode: "live",
    path: ROUTES.pharmacyReceive,
  });
  await searchItem(user);
  await user.click(await screen.findByRole("button", { name: /Fictional gauze.*ITEM-1/ }));
  const form = screen.getByTestId("stock-write-form");
  await user.type(within(form).getByLabelText("จำนวน"), "4");
  await user.type(within(form).getByLabelText("คลัง"), "WH-1");
  await user.type(within(form).getByLabelText("ผู้จำหน่าย"), "SUP-1");
  await user.click(
    within(form).getByRole("button", { name: "ยืนยันรับสินค้า" }),
  );

  expect(
    await screen.findByText(
      /ผลลัพธ์ไม่แน่นอน ห้ามลองซ้ำ ให้ผู้ปฏิบัติงานตรวจสอบก่อน/,
    ),
  ).toBeTruthy();
  expect(within(form).getByRole("button", { name: "ยืนยันรับสินค้า" })).toBeDisabled();
  await user.click(
    within(form).getByRole("button", { name: "ยืนยันรับสินค้า" }),
  );
  expect(calls).toBe(1);
});

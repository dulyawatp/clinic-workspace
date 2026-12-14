import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { LOCALE_KEY } from "../../i18n/locale-storage";
import { server } from "../../test/msw/server";
import { NATIVE_BOOTSTRAP } from "../../test/network-spy";
import { renderWithFixtures } from "../../test/render";
import {
  mapPurchaseReceiptFromOrder,
  readNativeProcurementDraft,
  readPurchaseOrderReceiptSource,
} from "../../transport/native/native-procurement-mapping";
import { readPurchasePermission } from "../../transport/native/purchase-permission";
import { clearNativeCsrfToken } from "../../transport/native/session";
import { PharmacyReceivePage } from "./PharmacyReceivePage";

vi.mock("../../transport/native/native-procurement-mapping");
vi.mock("../../transport/native/purchase-permission");
vi.mock("./NativeReceiptWorkspace", () => ({
  NativeReceiptWorkspace: () => <h2>Existing receipt workspace</h2>,
}));
vi.mock("./NativeReceiptItems", () => ({
  NativeReceiptItems: () => <h2>Legacy receipt items</h2>,
}));

const read = vi.mocked(readPurchaseOrderReceiptSource);
const permission = vi.mocked(readPurchasePermission);
const map = vi.mocked(mapPurchaseReceiptFromOrder);
const snapshot = vi.mocked(readNativeProcurementDraft);
const source = {
  purchaseOrder: "PO-1",
  supplier: "SUP-NATIVE",
  items: [
    { lineId: "LINE-1", itemCode: "GAUZE", label: "Warehouse order" },
    { lineId: "LINE-2", itemCode: "GAUZE" },
  ],
};
const title = "Prepare receipt from purchase order";
const draft = { doctype: "Purchase Receipt", docstatus: 0 } as const;

beforeEach(() => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "1");
  localStorage.setItem(LOCALE_KEY, "en");
  vi.resetAllMocks();
  read.mockResolvedValue(source);
  permission.mockResolvedValue(true);
  map.mockResolvedValue(draft);
  snapshot.mockReturnValue({ items: [{
    purchase_order: "PO-1", purchase_order_item: "LINE-2", item_code: "GAUZE",
    qty: 1.25, uom: "Box", warehouse: "WH-NATIVE",
  }] });
});

afterEach(() => {
  vi.unstubAllEnvs();
  clearNativeCsrfToken();
  localStorage.removeItem(LOCALE_KEY);
});

function SessionReady() {
  const { status } = useSession();
  return status === "authenticated" ? <output>Native session authenticated</output> : null;
}

function open({
  query = "", role = "PHA", enrolled = true,
}: { query?: string; role?: "PHA" | "MGR"; enrolled?: boolean } = {}) {
  server.use(http.get(NATIVE_BOOTSTRAP, () => HttpResponse.json({ message: {
    mode: "live",
    sessionEpoch: "po-review-epoch",
    user: { id: "receipt-review@example.test", displayName: "Receipt reviewer", roles: [role] },
    ...(enrolled ? { eligibleWorkspaces: ["PHA", "MGR"] } : {}),
    capabilities: {},
    csrfToken: "native-csrf",
  } })));
  renderWithFixtures(<><SessionReady /><PharmacyReceivePage /></>, {
    role,
    sessionMode: "live",
    path: ROUTES.pharmacyReceive + query,
  });
}

async function findSource(user: ReturnType<typeof userEvent.setup>) {
  const panel = within(await screen.findByRole("region", { name: title }));
  expect(read).not.toHaveBeenCalled();
  expect(map).not.toHaveBeenCalled();
  await user.type(panel.getByLabelText("Purchase order number"), "  PO-1  ");
  await user.click(panel.getByRole("button", { name: "Find purchase order" }));
  expect(await panel.findByText("SUP-NATIVE")).toBeVisible();
  return panel;
}

it("uses the exact selected native line even for duplicate item codes, and displays only mapped review facts", async () => {
  const user = userEvent.setup();
  let finishPermission!: (allowed: boolean) => void;
  permission.mockImplementationOnce(() => new Promise((resolve) => { finishPermission = resolve; }));
  open();
  expect(await screen.findByRole("heading", { name: "Existing receipt workspace" })).toBeVisible();
  const panel = await findSource(user);
  expect(read).toHaveBeenCalledExactlyOnceWith("PO-1", expect.any(AbortSignal));
  const lines = panel.getByLabelText("Purchase order line");
  expect(within(lines).getByRole("option", { name: /Line 1 · GAUZE · Warehouse order/ })).toBeVisible();
  await user.selectOptions(lines, within(lines).getByRole("option", { name: "Line 2 · GAUZE" }));
  expect(map).not.toHaveBeenCalled();
  const prepare = panel.getByRole("button", { name: "Prepare review" });
  await user.click(prepare);
  try {
    expect(permission).toHaveBeenCalledExactlyOnceWith("Purchase Receipt", "create", undefined, expect.any(AbortSignal));
    expect(map).not.toHaveBeenCalled();
  } finally {
    finishPermission(true);
  }
  expect(await panel.findByText("WH-NATIVE")).toBeVisible();
  expect(map).toHaveBeenCalledExactlyOnceWith("PO-1", "LINE-2", expect.any(AbortSignal));
  expect(panel.getByText("1.25")).toBeVisible();
  expect(panel.getByText("Box")).toBeVisible();
  expect(panel.getByText("Not saved or received into stock")).toBeVisible();
  expect(panel.queryByRole("button", { name: /save|submit|receive stock/i })).not.toBeInTheDocument();

  await user.selectOptions(lines, "LINE-1");
  expect(panel.queryByText("WH-NATIVE")).not.toBeInTheDocument();
  expect(map).toHaveBeenCalledTimes(1);
});

it("does not call the mapper without an explicit native create allow", async () => {
  const user = userEvent.setup();
  permission.mockResolvedValue(false);
  open();
  const panel = await findSource(user);
  await user.selectOptions(panel.getByLabelText("Purchase order line"), "LINE-2");
  await user.click(panel.getByRole("button", { name: "Prepare review" }));
  expect(await panel.findByRole("alert")).toHaveTextContent("Could not confirm permission to prepare a purchase receipt.");
  expect(map).not.toHaveBeenCalled();
  expect(snapshot).not.toHaveBeenCalled();
});

it("cancels a superseded exact search and only renders the latest response", async () => {
  const user = userEvent.setup();
  let finishFirst!: (result: typeof source) => void;
  read.mockImplementationOnce(() => new Promise((resolve) => { finishFirst = resolve; }))
    .mockResolvedValueOnce({ ...source, purchaseOrder: "PO-2", supplier: "SUP-2" });
  open();
  const panel = within(await screen.findByRole("region", { name: title }));
  const input = panel.getByLabelText("Purchase order number");
  const find = panel.getByRole("button", { name: "Find purchase order" });
  await user.type(input, "PO-1");
  await user.click(find);
  const signal = read.mock.calls[0]?.[1];
  await user.clear(input);
  expect(signal?.aborted).toBe(true);
  await user.type(input, "PO-2");
  await user.click(find);
  expect(await panel.findByText("SUP-2")).toBeVisible();
  await act(async () => { finishFirst(source); });
  expect(panel.queryByText("SUP-NATIVE")).not.toBeInTheDocument();
  expect(map).not.toHaveBeenCalled();
});

it.each([
  ["alternate PO route", { query: "?po=PO-1" }],
  ["new receipt / repeat delivery", { query: "?view=new" }],
  ["receipt detail", { query: "?receipt=PR-1" }],
  ["legacy Pharmacy", { enrolled: false }],
  ["selected Manager", { role: "MGR" }],
] as const)("does not mount on %s", async (_, options) => {
  open(options);
  await screen.findByText("Native session authenticated");
  expect(screen.queryByRole("region", { name: title })).not.toBeInTheDocument();
  expect(read).not.toHaveBeenCalled();
});

it("does not mount on the fixture page", async () => {
  vi.stubEnv("VITE_CLINIC_NATIVE", "0");
  renderWithFixtures(<PharmacyReceivePage />, { role: "PHA", path: ROUTES.pharmacyReceive });
  await screen.findByTestId("pharmacy-receive");
  expect(screen.queryByRole("region", { name: title })).not.toBeInTheDocument();
  expect(read).not.toHaveBeenCalled();
});

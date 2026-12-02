import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { I18nextProvider } from "react-i18next";
import { describe, expect, it, vi } from "vitest";
import { initI18n, type Locale } from "../../i18n";
import type { DeliveryEditReview } from "../../transport/native/delivery-receipts";
import { NativeDeliveryLotEditor, type NativeDeliveryLotEditorProps } from "./NativeDeliveryLotEditor";

const snapshot: DeliveryEditReview = {
  name: "PR-0042", company: "Clinic", supplier: "Supply Co", supplier_delivery_note: "DN-8",
  warehouse: "Main Pharmacy", currency: "THB", posting_date: "2030-02-13", net_total: 385, grand_total: 385,
  docstatus: 0, can_save: true, can_submit: false, version: "a".repeat(64),
  items: [
    { line_id: "row-a", item_code: "GAUZE", stock_uom: "boxes", qty: 10, rate: 25, allocation_state: "allocated",
      lots: [{ batch_no: "LOT-A", qty: 6, expiry_date: null }, { batch_no: "LOT-B", qty: 4, expiry_date: "2031-01-01" }] },
    { line_id: "row-b", item_code: "GAUZE", stock_uom: "boxes", qty: 4, rate: 25, allocation_state: "unallocated", lots: [] },
    { line_id: "row-c", item_code: "GLOVES", stock_uom: "boxes", qty: 1, rate: 35, allocation_state: "not_required", lots: [] },
  ],
};
const search = async () => ({ choices: [{ lot: "LOT-C", expiry: null }], hasMore: false });
function renderEditor(props: Partial<NativeDeliveryLotEditorProps> & { locale?: Locale } = {}) {
  const { locale = "en", ...overrides } = props;
  const defaults = {
    snapshot, busy: false, onCancel: vi.fn(), onSave: vi.fn<NativeDeliveryLotEditorProps["onSave"]>(),
    searchLots: vi.fn<NativeDeliveryLotEditorProps["searchLots"]>(search),
  };
  const i18n = initI18n(locale);
  const renderWith = (next: Partial<NativeDeliveryLotEditorProps>) => <I18nextProvider i18n={i18n}>
    <NativeDeliveryLotEditor {...defaults} {...overrides} {...next} />
  </I18nextProvider>;
  const { rerender } = render(renderWith({}));
  return { ...defaults, rerender: (next: Partial<NativeDeliveryLotEditorProps>) => rerender(renderWith(next)) };
}
const save = () => screen.getByRole("button", { name: "Save draft" });
const line = (name: string) => within(screen.getByRole("group", { name }));

describe("saved delivery lot editor", () => {
  it("changes a 6+4 split to 7+3 on the same line without changing the rest of the native snapshot", async () => {
    const user = userEvent.setup();
    const onDirtyChange = vi.fn();
    const { onSave, searchLots } = renderEditor({ onDirtyChange });
    expect(screen.getByRole("heading", { name: /PR-0042/ })).toHaveFocus();
    expect(screen.getByText("Main Pharmacy")).toBeInTheDocument();
    expect(save()).toBeDisabled();
    const allocated = line("GAUZE · row-a");
    await user.click(allocated.getByText("Edit lot quantities"));
    expect(allocated.getByText("Expiry unavailable")).toBeInTheDocument();
    const [a, b] = allocated.getAllByRole("spinbutton", { name: "Assigned quantity (boxes)" });
    await user.clear(a!); await user.type(a!, "7");
    expect(save()).toBeDisabled();
    expect(onDirtyChange).toHaveBeenLastCalledWith(true);
    await user.clear(b!); await user.type(b!, "3");
    expect(allocated.getByText("Lot assignments not saved.")).toBeVisible();
    expect(onSave).not.toHaveBeenCalled();
    expect(searchLots).not.toHaveBeenCalled();
    expect(allocated.queryByRole("button", { name: /Add lot|Change lot|Remove from receipt|Change received quantity/i })).not.toBeInTheDocument();
    expect(line("GLOVES · row-c").queryByRole("spinbutton")).not.toBeInTheDocument();
    save().focus();
    await user.keyboard("{Enter}");
    expect(onSave).toHaveBeenCalledExactlyOnceWith({ items: [
      { line_id: "row-a", item_code: "GAUZE", qty: 10, rate: 25, lots: [{ batch_no: "LOT-A", qty: 7 }, { batch_no: "LOT-B", qty: 3 }] },
      { line_id: "row-b", item_code: "GAUZE", qty: 4, rate: 25, lots: [] },
      { line_id: "row-c", item_code: "GLOVES", qty: 1, rate: 35, lots: [] },
    ] });
  });

  it("offers existing-lot search only on request for an unallocated row, with local removal and Undo", async () => {
    const user = userEvent.setup();
    const { onSave, searchLots } = renderEditor();
    const first = line("GAUZE · row-b");
    await user.click(first.getByText("Assign lots"));
    expect(searchLots).not.toHaveBeenCalled();
    await user.click(first.getByRole("button", { name: "Add lot" }));
    await user.type(first.getByRole("searchbox", { name: "Printed lot ID" }), "LOT-C{Enter}");
    expect(searchLots).toHaveBeenCalledExactlyOnceWith("GAUZE", "LOT-C", expect.any(AbortSignal), "boxes");
    await user.click(await first.findByRole("button", { name: /LOT-C.*Expiry unavailable/ }));
    const qty = first.getByRole("spinbutton", { name: "Assigned quantity (boxes)" });
    expect(qty).toHaveValue(4);
    expect(qty).toHaveFocus();
    await user.clear(qty); await user.type(qty, "3");
    expect(first.getByText("1 boxes still to assign")).toBeInTheDocument();
    expect(first.queryByRole("button", { name: /Change received quantity/i })).not.toBeInTheDocument();
    expect(save()).toBeDisabled();
    await user.click(first.getByRole("button", { name: "Remove from receipt" }));
    expect(first.getByRole("button", { name: "Add lot" })).toHaveFocus();
    await user.click(first.getByRole("button", { name: "Undo" }));
    expect(first.getByRole("spinbutton", { name: "Assigned quantity (boxes)" })).toHaveValue(3);
    await user.clear(first.getByRole("spinbutton", { name: "Assigned quantity (boxes)" }));
    await user.type(first.getByRole("spinbutton", { name: "Assigned quantity (boxes)" }), "4");
    await user.click(save());
    expect(onSave.mock.calls[0]?.[0]?.items[1]).toEqual({
      line_id: "row-b", item_code: "GAUZE", qty: 4, rate: 25, lots: [{ batch_no: "LOT-C", qty: 4 }],
    });
  });

  it("aborts the previous line's lookup when switching lines and keeps working quantities", async () => {
    const user = userEvent.setup();
    const searchLots = vi.fn<NativeDeliveryLotEditorProps["searchLots"]>(
      () => new Promise(() => { /* Pending request until the line changes. */ }),
    );
    renderEditor({ searchLots });
    const allocated = line("GAUZE · row-a");
    const unallocated = line("GAUZE · row-b");
    await user.click(allocated.getByText("Edit lot quantities"));
    const quantity = allocated.getAllByRole("spinbutton")[0]!;
    await user.clear(quantity);
    await user.type(quantity, "7");
    await user.click(unallocated.getByText("Assign lots"));
    await user.click(unallocated.getByRole("button", { name: "Add lot" }));
    await user.type(unallocated.getByRole("searchbox", { name: "Printed lot ID" }), "OLD{Enter}");
    await user.click(allocated.getByText("Edit lot quantities"));
    expect(searchLots.mock.calls[0]?.[2].aborted).toBe(true);
    expect(unallocated.queryByRole("searchbox", { name: "Printed lot ID" })).not.toBeInTheDocument();
    expect(allocated.getAllByRole("spinbutton")[0]).toHaveValue(7);
  });

  it("disables Save after reverting a change, and never saves through Cancel or while busy", async () => {
    const user = userEvent.setup();
    const onDirtyChange = vi.fn();
    const { onSave, onCancel, rerender } = renderEditor({ onDirtyChange });
    const allocated = line("GAUZE · row-a");
    await user.click(allocated.getByText("Edit lot quantities"));
    const first = allocated.getAllByRole("spinbutton")[0]!;
    await user.clear(first); await user.type(first, "7");
    expect(onDirtyChange).toHaveBeenLastCalledWith(true);
    await user.clear(first); await user.type(first, "6");
    expect(onDirtyChange).toHaveBeenLastCalledWith(false);
    expect(save()).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onCancel).toHaveBeenCalledTimes(1);
    rerender({ busy: true });
    expect(first).toBeDisabled();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
    await user.click(save());
    expect(onSave).not.toHaveBeenCalled();
  });

  it("localizes Save and moves keyboard focus to the Thai receipt heading", () => {
    renderEditor({ locale: "th" });
    expect(screen.getByRole("heading", { name: /PR-0042/ })).toHaveFocus();
    expect(screen.getByRole("button", { name: "บันทึกฉบับร่าง" })).toBeDisabled();
  });
});

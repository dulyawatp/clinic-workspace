import { useState } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { I18nextProvider } from "react-i18next";
import { describe, expect, it, vi } from "vitest";
import { initI18n, type Locale } from "../../i18n";
import { NativeDeliveryItems, type NativeDeliveryItemRow } from "./NativeDeliveryItems";

const ordinary: NativeDeliveryItemRow = {
  key: "gloves-1", nativeLineId: "line-a", itemCode: "GLOVE", itemName: "Exam gloves",
  stockUnit: "boxes", qty: "3", rate: "25", tracking: "ordinary", lots: [],
};
const tracked: NativeDeliveryItemRow = {
  key: "gauze-1", nativeLineId: "line-b", itemCode: "GAUZE", itemName: "Sterile gauze",
  stockUnit: "boxes", qty: "10", rate: "40", tracking: "batch", lots: [
    { key: 1, lot: "LOT-A", expiry: null, qty: "6" },
    { key: 2, lot: "LOT-B", expiry: "2031-03-01", qty: "4" },
  ],
};
const repeated = { ...tracked, key: "gauze-2", nativeLineId: "line-c", qty: "2", lots: [] };
const searchLots = vi.fn(async (_row: NativeDeliveryItemRow, _query: string, _signal: AbortSignal) => ({
  choices: [{ lot: "LOT-C", expiry: null }], hasMore: false,
}));

function Panel({ initial = [ordinary, tracked, repeated], readOnly, disabled, locale = "en" }: {
  initial?: NativeDeliveryItemRow[]; readOnly?: boolean; disabled?: boolean; locale?: Locale;
}) {
  const [rows, setRows] = useState(initial);
  const [activeKey, setActive] = useState<string>();
  const [removed, setRemoved] = useState<{ row: NativeDeliveryItemRow; index: number }>();
  const [i18n] = useState(() => initI18n(locale));
  return <I18nextProvider i18n={i18n}><NativeDeliveryItems rows={rows} activeKey={activeKey}
    onActiveKeyChange={setActive} onRowChange={(key, patch) => {
      setRows((current) => current.map((row) => row.key === key ? { ...row, ...patch } : row));
    }} onRemove={(key) => {
      const index = rows.findIndex((row) => row.key === key);
      setRemoved({ row: rows[index]!, index });
      setRows(rows.filter((row) => row.key !== key));
      if (activeKey === key) setActive(undefined);
    }} removedRow={removed?.row} onUndo={() => {
      if (!removed) return;
      const restored = rows.slice();
      restored.splice(removed.index, 0, removed.row);
      setRows(restored);
      setRemoved(undefined);
    }} searchLots={searchLots} readOnly={readOnly} disabled={disabled} /></I18nextProvider>;
}

const lines = () => screen.getAllByRole("group", { name: /Exam gloves|Sterile gauze/ }).map((line) => within(line));

describe("delivery items", () => {
  it("distinguishes ordinary, allocated and tracked-unallocated lines without merging repeated codes", async () => {
    const user = userEvent.setup();
    render(<Panel />);
    const [first, second, third] = lines();
    expect(first!.getByText("No lot tracking")).toBeInTheDocument();
    expect(first!.queryByRole("button", { name: /lots/i })).not.toBeInTheDocument();
    expect(second!.getByText("Lots assigned")).toBeInTheDocument();
    expect(third!.getByText("Lots not assigned")).toBeInTheDocument();
    await user.click(third!.getByRole("button", { name: "Assign lots" }));
    await user.click(third!.getByRole("button", { name: "Add lot" }));
    await user.type(third!.getByRole("searchbox", { name: "Printed lot ID" }), "LOT-C{Enter}");
    expect(await third!.findByRole("button", { name: /LOT-C.*Expiry unavailable/ })).toBeInTheDocument();
    expect(searchLots).toHaveBeenLastCalledWith(repeated, "LOT-C", expect.any(AbortSignal));
    expect(second!.queryByRole("button", { name: "Add lot" })).not.toBeInTheDocument();
  });

  it("changes the active native line's quantities and lots without touching other lines", async () => {
    const user = userEvent.setup();
    render(<Panel />);
    const [first, second, third] = lines();
    await user.click(second!.getByRole("button", { name: "Edit lots" }));
    expect(second!.getByText("Expiry unavailable")).toBeInTheDocument();
    const [a, b] = second!.getAllByRole("spinbutton", { name: "Assigned quantity (boxes)" });
    await user.clear(a!); await user.type(a!, "7");
    await user.clear(b!); await user.type(b!, "3");
    expect(second!.getByText("10 of 10 boxes assigned")).toBeInTheDocument();
    const received = second!.getByRole("spinbutton", { name: "Received quantity (boxes)" });
    await user.click(second!.getAllByRole("button", { name: "Remove from receipt" })[1]!);
    expect(second!.getByText("3 boxes still to assign")).toBeInTheDocument();
    expect(received).toHaveValue(10);
    await user.click(second!.getByRole("button", { name: "Undo" }));
    expect(second!.getByText("10 of 10 boxes assigned")).toBeInTheDocument();
    const cost = second!.getByRole("spinbutton", { name: "Unit purchase cost" });
    await user.clear(cost); await user.type(cost, "41.5");
    await user.clear(received); await user.type(received, "12");
    expect(second!.getByText("2 boxes still to assign")).toBeInTheDocument();
    expect(first!.getByRole("spinbutton", { name: "Received quantity (boxes)" })).toHaveValue(3);
    expect(third!.getByRole("spinbutton", { name: "Received quantity (boxes)" })).toHaveValue(2);
    expect(third!.getByRole("spinbutton", { name: "Unit purchase cost" })).toHaveValue(40);
    expect(third!.getByText("Lots not assigned")).toBeInTheDocument();
  });

  it("removes one line, focuses Undo, then focuses the restored line without changing its neighbors", async () => {
    const user = userEvent.setup();
    render(<Panel />);
    const [first, second, third] = lines();
    await user.click(second!.getByRole("button", { name: "Remove item" }));
    expect(lines()).toHaveLength(2);
    expect(first!.getByRole("spinbutton", { name: "Received quantity (boxes)" })).toHaveValue(3);
    expect(third!.getByRole("spinbutton", { name: "Received quantity (boxes)" })).toHaveValue(2);
    const undo = screen.getByRole("button", { name: "Undo" });
    expect(undo).toHaveFocus();
    await user.keyboard("{Enter}");
    const restored = lines()[1]!;
    expect(restored.getByRole("spinbutton", { name: "Received quantity (boxes)" })).toHaveFocus();
    await user.click(restored.getByRole("button", { name: "Edit lots" }));
    expect(restored.getByText("10 of 10 boxes assigned")).toBeInTheDocument();
  });

  it("shows missing setup only after staff indicate a printed lot, without offering a lot picker", async () => {
    const user = userEvent.setup();
    render(<Panel />);
    const first = lines()[0]!;
    expect(first.queryByText("Batch tracking not set up")).not.toBeInTheDocument();
    await user.click(first.getByRole("checkbox", { name: "This item has a printed lot number" }));
    expect(first.getByText("Batch tracking not set up")).toBeInTheDocument();
    expect(first.queryByRole("button", { name: /add|assign/i })).not.toBeInTheDocument();
    await user.click(first.getByRole("checkbox"));
    expect(first.queryByText("Batch tracking not set up")).not.toBeInTheDocument();
  });

  it("disables row edits but lets staff inspect the allocation", async () => {
    const user = userEvent.setup();
    render(<Panel disabled />);
    const [first, second] = lines();
    expect(first!.getByRole("checkbox")).toBeDisabled();
    expect(second!.getByRole("spinbutton", { name: "Unit purchase cost" })).toBeDisabled();
    expect(second!.getByRole("button", { name: "Remove item" })).toBeDisabled();
    await user.click(second!.getByRole("button", { name: "View lots" }));
    expect(second!.getByText("10 of 10 boxes assigned")).toBeInTheDocument();
    expect(second!.queryByRole("button", { name: "Add lot" })).not.toBeInTheDocument();
  });

  it("lets the caller suppress removal for just one editable row", async () => {
    render(<Panel initial={[ordinary, { ...tracked, canRemove: false }]} />);
    const [first, second] = lines();
    expect(first!.getByRole("button", { name: "Remove item" })).toBeEnabled();
    expect(second!.queryByRole("button", { name: "Remove item" })).not.toBeInTheDocument();
    expect(second!.getByRole("spinbutton", { name: "Unit purchase cost" })).toBeEnabled();
    expect(second!.getByRole("button", { name: "Edit lots" })).toBeEnabled();
  });

  it("keeps posted lot details inspectable without editing controls", async () => {
    const user = userEvent.setup();
    render(<Panel readOnly />);
    const second = lines()[1]!;
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(second.queryByRole("spinbutton")).not.toBeInTheDocument();
    expect(second.queryByRole("button", { name: "Remove item" })).not.toBeInTheDocument();
    await user.click(second.getByRole("button", { name: "View lots" }));
    expect(second.getByText("LOT-A")).toBeInTheDocument();
    expect(second.queryByRole("button", { name: "Add lot" })).not.toBeInTheDocument();
  });

  it("uses Thai labels and supports keyboard entry", async () => {
    const user = userEvent.setup();
    render(<Panel initial={[ordinary]} locale="th" />);
    await user.tab();
    expect(screen.getByRole("spinbutton", { name: "จำนวนที่รับ (boxes)" })).toHaveFocus();
    await user.clear(document.activeElement!);
    await user.keyboard("5");
    expect(screen.getByRole("spinbutton", { name: "จำนวนที่รับ (boxes)" })).toHaveValue(5);
    await user.tab();
    await user.tab();
    await user.keyboard(" ");
    expect(screen.getByText("ยังไม่ได้ตั้งค่าการติดตามล็อต")).toBeInTheDocument();
  });
});

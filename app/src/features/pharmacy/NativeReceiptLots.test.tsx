import { useState } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { I18nextProvider } from "react-i18next";
import { describe, expect, it, vi } from "vitest";
import { initI18n, type Locale } from "../../i18n";
import { NativeReceiptLots, canSaveReceiptLots, type LotWorkingCopy } from "./NativeReceiptLots";
import { NativeLotRecordDetails } from "./NativeLotRecordDetails";

const initial: LotWorkingCopy = { received: 2, rows: [
  { key: 1, lot: "LOT-A", expiry: "2030-03-01", qty: "6" },
  { key: 2, lot: "LOT-B", expiry: "2030-04-01", qty: "4" },
] };
const search = vi.fn(async () => ({ choices: [{ lot: "LOT-C", expiry: "2031-01-01" }], hasMore: false }));

function Editor({ readOnly = false, factor = 5, locale = "en" }: {
  readOnly?: boolean; factor?: number; locale?: Locale;
}) {
  const [value, setValue] = useState(initial);
  const [i18n] = useState(() => initI18n(locale));
  return <I18nextProvider i18n={i18n}><NativeReceiptLots value={value} onChange={setValue} search={search}
    stockUnit="boxes" receiveUnit="packs" factor={factor} readOnly={readOnly} /></I18nextProvider>;
}

describe("receipt lot assignments", () => {
  it("removes only the assignment, leaves received quantity alone, and supports Undo and refill", async () => {
    const user = userEvent.setup();
    render(<Editor />);
    await user.click(screen.getAllByRole("button", { name: "Remove from receipt" })[1]!);
    expect(screen.getByText("6 of 10 boxes assigned")).toBeInTheDocument();
    expect(screen.getByText("4 boxes still to assign")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(screen.getByText("10 of 10 boxes assigned")).toBeInTheDocument();
    await user.click(screen.getAllByRole("button", { name: "Remove from receipt" })[1]!);
    await user.click(screen.getByRole("button", { name: "Add lot" }));
    await user.type(screen.getByRole("searchbox"), "LOT-C");
    await user.click(screen.getByRole("button", { name: "Search lots" }));
    await user.click(await screen.findByRole("button", { name: /LOT-C.*2031-01-01/ }));
    expect(screen.getByText("10 of 10 boxes assigned")).toBeInTheDocument();
    expect(screen.queryByLabelText("Expiry date", { selector: "input" })).not.toBeInTheDocument();
  });

  it("requires explicit reduction confirmation and expresses both units", async () => {
    const user = userEvent.setup();
    render(<Editor />);
    expect(screen.getByText("1 packs = 5 boxes")).toBeInTheDocument();
    await user.click(screen.getAllByRole("button", { name: "Remove from receipt" })[1]!);
    await user.click(screen.getByRole("button", { name: "Change received quantity to 1.2 packs" }));
    expect(screen.getByText("6 of 10 boxes assigned")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Confirm quantity change" }));
    expect(screen.getByText("6 of 6 boxes assigned")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(screen.getByText("10 of 6 boxes assigned")).toBeInTheDocument();
  });

  it("edits the split in place and can replace a lot without changing the quantity", async () => {
    const user = userEvent.setup();
    render(<Editor />);
    const quantities = screen.getAllByRole("spinbutton");
    await user.clear(quantities[0]!);
    await user.type(quantities[0]!, "7");
    await user.clear(quantities[1]!);
    await user.type(quantities[1]!, "3");
    expect(screen.getByText("10 of 10 boxes assigned")).toBeInTheDocument();
    await user.click(screen.getAllByRole("button", { name: "Change lot" })[1]!);
    await user.type(screen.getByRole("searchbox"), "LOT-C{Enter}");
    await user.click(await screen.findByRole("button", { name: /LOT-C.*2031-01-01/ }));
    expect(screen.getAllByRole("spinbutton")[1]).toHaveValue(3);
    expect(screen.getAllByRole("spinbutton")[1]).toHaveFocus();
    expect(screen.queryByText("LOT-B")).not.toBeInTheDocument();
  });

  it("keeps posted lots read-only", () => {
    render(<Editor readOnly />);
    expect(within(screen.getByRole("list")).getByText("LOT-A")).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
  });

  it("does not offer Batch creation without verified authority", async () => {
    const user = userEvent.setup();
    render(<Editor />);
    await user.click(screen.getByRole("button", { name: "Add lot" }));
    expect(screen.queryByRole("button", { name: "Create lot" })).not.toBeInTheDocument();
  });

  it("opens Thai search with keyboard focus", async () => {
    const user = userEvent.setup();
    render(<Editor locale="th" />);
    await user.tab();
    expect(screen.getByRole("button", { name: "เพิ่มล็อต" })).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(screen.getByRole("searchbox", { name: "ค้นหาด้วยรหัสล็อต" })).toHaveFocus();
  });

  it("refuses empty, partial, overallocated and unverified splits", () => {
    expect(canSaveReceiptLots(initial, 5)).toBe(true);
    expect(canSaveReceiptLots(initial, Number.NaN)).toBe(false);
    expect(canSaveReceiptLots({ ...initial, rows: [] }, 5)).toBe(false);
    expect(canSaveReceiptLots({ ...initial, rows: [initial.rows[0]!] }, 5)).toBe(false);
    expect(canSaveReceiptLots(initial, 4)).toBe(false);
  });

  it("requires a separate, authorized confirmation for deleting the exact lot record", async () => {
    const user = userEvent.setup();
    const deleteRecord = vi.fn(async () => "linked" as const);
    const onClose = vi.fn();
    const i18n = initI18n("en");
    const record = { lot: "LOT-A", itemCode: "GAUZE", expiry: "2030-03-01" };
    const { rerender } = render(<I18nextProvider i18n={i18n}>
      <NativeLotRecordDetails record={record} onClose={onClose} />
    </I18nextProvider>);
    expect(screen.queryByRole("button", { name: "Delete lot record" })).not.toBeInTheDocument();
    rerender(<I18nextProvider i18n={i18n}>
      <NativeLotRecordDetails record={record} onClose={onClose} deleteRecord={deleteRecord} />
    </I18nextProvider>);
    await user.click(screen.getByRole("button", { name: "Delete lot record" }));
    expect(screen.getByText(/Delete lot LOT-A for item GAUZE/)).toBeInTheDocument();
    expect(deleteRecord).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Confirm lot record deletion" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("linked to another record");
    expect(screen.queryByRole("button", { name: /delete/i })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Back to receipt" }));
    expect(onClose).toHaveBeenCalledWith(false);
  });
});

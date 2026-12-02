import { useState } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { I18nextProvider } from "react-i18next";
import { describe, expect, it, vi } from "vitest";
import { initI18n, type Locale } from "../../i18n";
import { NativeDeliveryEntry, type NativeDeliveryEntryProps } from "./NativeDeliveryEntry";
import type { NativeDeliveryItemRow } from "./NativeDeliveryItems";

const header = { deliveryReference: "DN-014", supplier: "s1", company: "c1", warehouse: "w1" };
const ordinary: NativeDeliveryItemRow = {
  key: "a", itemCode: "GLOVE", itemName: "Exam gloves", stockUnit: "box",
  qty: "3", rate: "25", tracking: "ordinary", lots: [],
};
const tracked: NativeDeliveryItemRow = {
  ...ordinary, key: "b", itemCode: "GAUZE", itemName: "Sterile gauze", qty: "10", tracking: "batch",
};
const lot = { key: 1, lot: "LOT-A", expiry: null, qty: "6" };
const full = { ...tracked, lots: [lot, { key: 2, lot: "LOT-B", expiry: null, qty: "4" }] };
const draft: NonNullable<NativeDeliveryEntryProps["review"]> = {
  status: "draft", receiptId: "PR-2030-00007", header,
  rows: [{ ...full, nativeLineId: "native-b" }],
  postingDate: "2030-02-13", currency: "THB", netTotal: "112.125", grandTotal: "119.875",
};

function Entry({ initial = header, initialRows = [ordinary, tracked], locale = "en",
  searchLots = async () => ({ choices: [], hasMore: false }), ...props }: {
  initial?: typeof header; initialRows?: NativeDeliveryItemRow[]; locale?: Locale;
  searchLots?: NativeDeliveryEntryProps["items"]["searchLots"];
} & Partial<Pick<NativeDeliveryEntryProps, "canRecord" | "busy" | "onRecord" | "review" | "reviewActions">>) {
  const [value, setValue] = useState(initial);
  const [rows, setRows] = useState(initialRows);
  const [activeKey, setActive] = useState<string>();
  const [i18n] = useState(() => initI18n(locale));
  return <I18nextProvider i18n={i18n}><NativeDeliveryEntry value={value} onChange={setValue}
    suppliers={[{ id: "s1", label: "Clinic Supply" }]}
    companies={[{ id: "c1", label: "Central Clinic" }, { id: "c2", label: "East Clinic" }]}
    warehouses={[{ id: "w1", label: "Central Pharmacy", company: "c1" },
      { id: "w2", label: "East Pharmacy", company: "c2" }]}
    items={{
      rows, activeKey, onActiveKeyChange: setActive,
      onRowChange: (key, patch) => setRows((current) => current.map(row => row.key === key ? { ...row, ...patch } : row)),
      onRemove: (key) => setRows((current) => current.filter(row => row.key !== key)),
      onUndo: () => {},
      searchLots,
    }}
    onAddItem={() => setRows((current) => [...current, { ...ordinary, key: "new" }])}
    onRecord={() => {}} canRecord busy={false} {...props} /></I18nextProvider>;
}

const record = () => screen.getByRole("button", { name: "Record delivery" });

describe("delivery entry", () => {
  it("records the exact controlled header and rows, including an unallocated tracked row", async () => {
    const user = userEvent.setup();
    const onRecord = vi.fn();
    render(<Entry onRecord={onRecord} />);
    const reference = screen.getByRole("textbox", { name: "Supplier’s delivery reference" });
    expect(screen.getByText("Recording this delivery saves a draft. It does not add stock.")).toBeInTheDocument();
    await user.clear(reference); await user.type(reference, "DN-015");
    await user.keyboard("{Enter}");
    expect(onRecord).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Add item" }));
    expect(screen.getAllByRole("group", { name: /exam gloves/i })).toHaveLength(2);
    await user.click(record());
    expect(onRecord).toHaveBeenCalledExactlyOnceWith({
      header: { ...header, deliveryReference: "DN-015" },
      rows: [ordinary, tracked, { ...ordinary, key: "new" }],
    });
  });

  it("keeps the receipt input while company changes invalidate the old warehouse", async () => {
    const user = userEvent.setup();
    const onRecord = vi.fn();
    render(<Entry onRecord={onRecord} />);
    const warehouse = screen.getByRole("combobox", { name: "Destination warehouse" });
    expect(within(warehouse).queryByRole("option", { name: "East Pharmacy" })).not.toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: "Company" }), "c2");
    expect(record()).toBeDisabled();
    expect(warehouse).toHaveValue("");
    expect(warehouse).toHaveAccessibleDescription("Choose a warehouse for this company.");
    expect(screen.getByRole("textbox")).toHaveValue("DN-014");
    await user.selectOptions(warehouse, "w2");
    await user.click(record());
    expect(onRecord).toHaveBeenCalledExactlyOnceWith({
      header: { ...header, company: "c2", warehouse: "w2" }, rows: [ordinary, tracked],
    });
  });

  it.each([
    ["missing reference", { ...header, deliveryReference: "  " }, [ordinary]],
    ["unauthorized supplier", { ...header, supplier: "not-listed" }, [ordinary]],
    ["unauthorized company", { ...header, company: "not-listed" }, [ordinary]],
    ["wrong company warehouse", { ...header, warehouse: "w2" }, [ordinary]],
    ["no rows", header, []],
    ["invalid quantity", header, [{ ...ordinary, qty: "0" }]],
    ["invalid purchase cost", header, [{ ...ordinary, rate: "-1" }]],
    ["unknown unit conversion", header, [{ ...ordinary, receiveUnit: "pack" }]],
    ["a partial allocation", header, [{ ...tracked, lots: [lot] }]],
  ] satisfies [string, typeof header, NativeDeliveryItemRow[]][])("blocks recording with %s", async (_case, initial, initialRows) => {
    const user = userEvent.setup();
    const onRecord = vi.fn();
    render(<Entry initial={initial} initialRows={[...initialRows]} onRecord={onRecord} />);
    expect(record()).toBeDisabled();
    await user.click(record());
    expect(onRecord).not.toHaveBeenCalled();
  });

  it("keeps a printed-lot ordinary row in the working copy and explains what blocks recording", async () => {
    const user = userEvent.setup();
    render(<Entry />);
    await user.click(screen.getByRole("checkbox", { name: "This item has a printed lot number" }));
    expect(record()).toBeDisabled();
    expect(screen.getByText("Resolve this item’s lot tracking before recording the delivery.")).toBeInTheDocument();
    expect(screen.getByRole("textbox")).toHaveValue("DN-014");
    expect(screen.getAllByRole("spinbutton", { name: "Received quantity (box)" })[0]).toHaveValue(3);
    await user.click(screen.getByRole("checkbox", { name: "This item has a printed lot number" }));
    expect(record()).toBeEnabled();
  });

  it("accepts a complete native-unit allocation", async () => {
    const user = userEvent.setup();
    const onRecord = vi.fn();
    render(<Entry initialRows={[full]} onRecord={onRecord} />);
    await user.click(record());
    expect(onRecord).toHaveBeenCalledExactlyOnceWith({ header, rows: [full] });
  });

  it.each([{ canRecord: false, busy: false }, { canRecord: true, busy: true }])(
    "requires caller permission and idle state (%o)", async (gates) => {
      const user = userEvent.setup();
      const onRecord = vi.fn();
      render(<Entry onRecord={onRecord} {...gates} />);
      expect(record()).toBeDisabled();
      if (gates.busy) {
        expect(screen.getByRole("textbox")).toBeDisabled();
        expect(screen.getByRole("button", { name: "Add item" })).toBeDisabled();
      }
      await user.click(record());
      expect(onRecord).not.toHaveBeenCalled();
    },
  );

  it("focuses native review, shows exact native facts, and inspects lots without searching", async () => {
    const user = userEvent.setup();
    const searchLots = vi.fn(async () => ({ choices: [], hasMore: false }));
    const { rerender } = render(<Entry />);
    rerender(<Entry searchLots={searchLots} review={{
      receiptId: "PR-2030-00007", header: { ...header, deliveryReference: "NATIVE-REF" },
      rows: [{ ...full, key: "native-b", nativeLineId: "native-b" }, tracked],
      postingDate: "2030-02-13", currency: "THB", netTotal: "112.125", grandTotal: "119.875",
    }} />);
    expect(screen.getByRole("heading", { name: /PR-2030-00007/ })).toHaveFocus();
    expect(screen.getByText("2030-02-13")).toBeInTheDocument();
    expect(screen.getByText("112.125 THB")).toBeInTheDocument();
    expect(screen.getByText("119.875 THB")).toBeInTheDocument();
    expect(screen.getByText("NATIVE-REF")).toBeInTheDocument();
    expect(screen.getByText("Draft")).toBeInTheDocument();
    expect(screen.getByText("Lots not assigned")).toBeInTheDocument();
    expect(screen.queryByText("DN-014")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /record|post|edit|add item/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
    await user.click(screen.getAllByRole("button", { name: "View lots" })[0]!);
    expect(screen.getByText("LOT-A")).toBeInTheDocument();
    expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
    expect(searchLots).not.toHaveBeenCalled();
  });

  it("starts keyboard entry at the Thai delivery reference, before item fields", async () => {
    const user = userEvent.setup();
    render(<Entry locale="th" />);
    await user.tab();
    expect(screen.getByRole("textbox", { name: "เลขที่ใบส่งของจากผู้จำหน่าย" })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole("combobox", { name: "ผู้จำหน่าย" })).toHaveFocus();
  });

  it("keeps a draft without supplied capabilities read-only, including missing-lot status", () => {
    render(<Entry review={{ ...draft, rows: [tracked] }} />);
    expect(screen.getByText("Lots not assigned")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /edit|review|post|save/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
  });

  it("does not infer authorization from callbacks when the native status is absent", () => {
    render(<Entry review={{ ...draft, status: undefined }}
      reviewActions={{ mode: "overview", onEditDraft: vi.fn(), onReviewPost: vi.fn() }} />);
    expect(screen.queryByRole("button", { name: /edit|review|post|save/i })).not.toBeInTheDocument();
  });

  it("exposes Edit draft lots and Review for posting separately, without exposing Post receipt", async () => {
    const user = userEvent.setup();
    const onEditDraft = vi.fn();
    const onReviewPost = vi.fn();
    render(<Entry review={draft} reviewActions={{ mode: "overview", onEditDraft, onReviewPost }} />);
    expect(screen.queryByRole("button", { name: "Post receipt" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Edit draft lots" }));
    expect(onEditDraft).toHaveBeenCalledTimes(1);
    expect(onReviewPost).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Review for posting" }));
    expect(onReviewPost).toHaveBeenCalledTimes(1);
    expect(onEditDraft).toHaveBeenCalledTimes(1);
  });

  it("never shows unsupported overview actions", () => {
    const { rerender } = render(<Entry review={draft} reviewActions={{ mode: "overview", onEditDraft: vi.fn() }} />);
    expect(screen.getByRole("button", { name: "Edit draft lots" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review for posting" })).not.toBeInTheDocument();
    expect(screen.getByText("Posting isn’t available for this draft.")).toHaveAttribute("role", "status");
    rerender(<Entry review={draft} reviewActions={{ mode: "overview", onReviewPost: vi.fn() }} />);
    expect(screen.getByRole("button", { name: "Review for posting" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit draft lots" })).not.toBeInTheDocument();
    expect(screen.queryByText("Posting isn’t available for this draft.")).not.toBeInTheDocument();
  });

  it("focuses confirmation for the same receipt and posts only after explicit keyboard activation", async () => {
    const user = userEvent.setup();
    const onPostReceipt = vi.fn();
    const onCancel = vi.fn();
    const overview = { mode: "overview", onReviewPost: vi.fn() } as const;
    const { rerender } = render(<Entry review={draft} reviewActions={overview} />);
    await user.click(screen.getByRole("button", { name: "Review for posting" }));
    expect(onPostReceipt).not.toHaveBeenCalled();
    const actions = { mode: "confirmPost", onPostReceipt, onCancel } as const;
    rerender(<Entry review={draft} reviewActions={actions} />);
    const title = screen.getByRole("heading", { name: /PR-2030-00007/ });
    expect(title).toHaveFocus();
    expect(screen.getByText("w1")).toBeVisible();
    const details = screen.getByText("Receipt details and costs", { selector: "summary" });
    expect(details.closest("details")).not.toHaveAttribute("open");
    await user.tab();
    expect(details).toHaveFocus();
    await user.click(details);
    expect(details.closest("details")).toHaveAttribute("open");
    expect(screen.getByText("2030-02-13")).toBeVisible();
    expect(screen.getByText("119.875 THB")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Edit draft lots" })).not.toBeInTheDocument();
    const post = screen.getByRole("button", { name: "Post receipt" });
    expect(post).toHaveAccessibleDescription("Posting adds the received quantities to stock in the destination warehouse.");
    await user.click(screen.getByRole("button", { name: "Back to draft" }));
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onPostReceipt).not.toHaveBeenCalled();
    post.focus();
    await user.keyboard("{Enter}");
    expect(onPostReceipt).toHaveBeenCalledTimes(1);
    rerender(<Entry review={draft} reviewActions={actions} busy />);
    expect(post).toBeDisabled();
    await user.click(post);
    expect(onPostReceipt).toHaveBeenCalledTimes(1);
  });

  it.each([
    { mode: "overview", onEditDraft: vi.fn(), onReviewPost: vi.fn() },
    { mode: "confirmPost", onPostReceipt: vi.fn(), onCancel: vi.fn() },
  ] satisfies NonNullable<NativeDeliveryEntryProps["reviewActions"]>[])(
    "makes posted receipts read-only even with supplied $mode callbacks", (reviewActions) => {
      render(<Entry review={{ ...draft, status: "posted" }} reviewActions={reviewActions} />);
      expect(screen.getByText("Posted · Read-only")).toBeInTheDocument();
      expect(screen.getByRole("heading", { name: /PR-2030-00007/ })).toBeVisible();
      expect(screen.getByText("w1")).toBeVisible();
      expect(screen.queryByText(/No stock was added/)).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /edit|review|post|save|back to draft/i })).not.toBeInTheDocument();
      expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
    },
  );

  it("explains an unverified posting in Thai without exposing posting actions", () => {
    render(<Entry locale="th" review={{ ...draft, status: "posted", postedVerification: "unverified" }}
      reviewActions={{ mode: "confirmPost", onPostReceipt: vi.fn(), onCancel: vi.fn() }} />);
    expect(screen.getByText("ตรวจสอบการเปลี่ยนแปลงสต็อกและรายการบัญชีของใบรับสินค้านี้ไม่ได้"))
      .toHaveAttribute("role", "status");
    expect(screen.queryByRole("button", { name: "ยืนยันใบรับสินค้า" })).not.toBeInTheDocument();
  });

  it("labels the final posting action and inventory effect in Thai", () => {
    render(<Entry locale="th" review={draft}
      reviewActions={{ mode: "confirmPost", onPostReceipt: vi.fn(), onCancel: vi.fn() }} />);
    const post = screen.getByRole("button", { name: "ยืนยันใบรับสินค้า" });
    expect(post).toHaveAccessibleDescription("เมื่อยืนยันแล้ว จำนวนที่รับจะถูกเพิ่มเข้าในสต็อกของคลังปลายทาง");
    expect(screen.getByRole("region", { name: "สินค้าที่จะเพิ่มเข้าสต็อก" })).toBeVisible();
    expect(screen.getByText("รายละเอียดใบรับสินค้าและต้นทุน", { selector: "summary" })).toBeVisible();
  });
});

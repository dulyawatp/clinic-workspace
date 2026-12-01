import { type ReactNode, useId, useLayoutEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Button } from "../../design/components";
import { NativeDeliveryItems, type NativeDeliveryItemRow, type NativeDeliveryItemsProps } from "./NativeDeliveryItems";
import { canSaveReceiptLots } from "./NativeReceiptLots";
import "./delivery-entry.css";

export type NativeDeliveryHeader = {
  deliveryReference: string;
  supplier: string;
  company: string;
  warehouse: string;
};
export type NativeDeliveryChoice = { id: string; label: string };
export type NativeDeliveryWarehouse = NativeDeliveryChoice & { company: string };
export type NativeDeliverySnapshot = {
  header: NativeDeliveryHeader;
  rows: readonly NativeDeliveryItemRow[];
};
export type NativeDeliveryReview = NativeDeliverySnapshot & {
  status?: "draft" | "posted";
  receiptId: string;
  postingDate: string;
  currency: string;
  netTotal: number | string;
  grandTotal: number | string;
};
export type NativeDeliveryReviewActions =
  | { mode: "overview"; onEditDraft?: () => void; onReviewPost?: () => void }
  | { mode: "confirmPost"; onCancel: () => void; onPostReceipt: () => void };
export type NativeDeliveryEntryProps = {
  value: NativeDeliveryHeader;
  onChange: (value: NativeDeliveryHeader) => void;
  suppliers: readonly NativeDeliveryChoice[];
  companies: readonly NativeDeliveryChoice[];
  warehouses: readonly NativeDeliveryWarehouse[];
  items: Omit<NativeDeliveryItemsProps, "readOnly" | "disabled" | "lotMasterForRow">;
  onAddItem: () => void;
  itemPicker?: ReactNode;
  canRecord: boolean;
  busy: boolean;
  onRecord: (snapshot: NativeDeliverySnapshot) => void;
  review?: NativeDeliveryReview;
  reviewActions?: NativeDeliveryReviewActions;
};

const MAX_ITEMS = 50;
const MAX_REFERENCE_LENGTH = 140;
const positive = (value: string) => Number.isFinite(Number(value)) && Number(value) > 0;
const available = (choices: readonly NativeDeliveryChoice[], id: string) => !!id && choices.some((choice) => choice.id === id);
const noSearch: NativeDeliveryItemsProps["searchLots"] = async () => ({ choices: [], hasMore: false });

function rowProblem(row: NativeDeliveryItemRow) {
  if (row.nativeLineId !== undefined || !row.itemCode.trim()) return "newItemOnly";
  if (!positive(row.qty)) return "positiveQuantity";
  if (!positive(row.rate)) return "positiveCost";
  if (!row.stockUnit.trim() || (row.receiveUnit ?? row.stockUnit) !== row.stockUnit || (row.factor ?? 1) !== 1) {
    return "stockUnitOnly";
  }
  if (row.tracking === "ordinary") {
    if (row.printedLot) return "setupFirst";
    if (row.lots.length) return "ordinaryLots";
  } else if (row.lots.length && !canSaveReceiptLots({ received: Number(row.qty), rows: row.lots }, 1)) {
    return "completeLots";
  }
  return undefined;
}

export function NativeDeliveryEntry({ value, onChange, suppliers, companies, warehouses, items, onAddItem,
  itemPicker, canRecord, busy, onRecord, review, reviewActions }: NativeDeliveryEntryProps) {
  const { t } = useTranslation();
  const copy = (key: string) => t(`deliveryEntry.${key}`);
  const id = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const receiptId = review?.receiptId;
  const posted = review?.status === "posted";
  const actions = review?.status === "draft" ? reviewActions : undefined;
  const confirming = actions?.mode === "confirmPost";

  useLayoutEffect(() => {
    if (receiptId !== undefined) heading.current?.focus();
  }, [receiptId, posted, confirming]);

  if (review) {
    const { header } = review;
    return <section className="delivery-entry" aria-labelledby={`${id}-title`}>
      <header className="delivery-entry__intro">
        <div className="delivery-entry__title">
          <h1 id={`${id}-title`} ref={heading} tabIndex={-1}>
            {copy("receipt")}{" "}<bdi>{review.receiptId}</bdi>
          </h1>
          <Badge tone={posted ? "success" : "info"}>{copy(posted ? "posted" : "draft")}</Badge>
        </div>
        {!posted && <p className="pc-note">{copy(confirming ? "confirmHint" : "recordedNoStock")}</p>}
      </header>
      <dl className="delivery-entry__facts">
        {[
          [copy("reference"), header.deliveryReference],
          [t("receiptDraft.supplier"), header.supplier],
          [t("receiptDraft.company"), header.company],
          [copy("warehouse"), header.warehouse],
          [copy("postingDate"), review.postingDate],
          [copy("netTotal"), `${review.netTotal} ${review.currency}`],
          [copy("grandTotal"), `${review.grandTotal} ${review.currency}`],
        ].map(([label, fact]) => <div key={label}><dt>{label}</dt><dd><bdi>{fact}</bdi></dd></div>)}
      </dl>
      <NativeDeliveryItems {...items} rows={review.rows} removedRow={undefined} searchLots={noSearch}
        lotMasterForRow={undefined} readOnly />
      {actions?.mode === "overview" && (actions.onEditDraft || actions.onReviewPost) &&
        <footer className="delivery-entry__record">
          <div className="delivery-entry__review-actions">
            {actions.onEditDraft && <Button disabled={busy} onClick={actions.onEditDraft}>{copy("editDraft")}</Button>}
            {actions.onReviewPost && <Button variant="primary" disabled={busy} onClick={actions.onReviewPost}>
              {copy("reviewReceipt")}
            </Button>}
          </div>
        </footer>}
      {actions?.mode === "confirmPost" && <footer className="delivery-entry__record">
        <p id={`${id}-post-effect`}>{copy("postEffect")}</p>
        <div className="delivery-entry__review-actions">
          <Button variant="ghost" disabled={busy} onClick={actions.onCancel}>{copy("backToDraft")}</Button>
          <Button variant="primary" disabled={busy} aria-describedby={`${id}-post-effect`}
            onClick={actions.onPostReceipt}>{copy("postReceipt")}</Button>
        </div>
      </footer>}
    </section>;
  }

  const referenceValid = !!value.deliveryReference && value.deliveryReference === value.deliveryReference.trim() &&
    value.deliveryReference.length <= MAX_REFERENCE_LENGTH && !/\p{C}/u.test(value.deliveryReference);
  const companyValid = available(companies, value.company);
  const destinationChoices = companyValid ? warehouses.filter(({ company }) => company === value.company) : [];
  const warehouseValid = available(destinationChoices, value.warehouse);
  const supplierValid = available(suppliers, value.supplier);
  const rowCountValid = items.rows.length > 0 && items.rows.length <= MAX_ITEMS;
  const keysUnique = new Set(items.rows.map(({ key }) => key)).size === items.rows.length;
  const rows = items.rows.map(row => {
    const problem = rowProblem(row);
    return problem && !row.error ? { ...row, error: copy(problem) } : row;
  });
  const rowsValid = rowCountValid && keysUnique && rows.every(({ error }) => !error);
  const ready = referenceValid && companyValid && warehouseValid && supplierValid && rowsValid;
  const actionHint = busy ? "recording" : !canRecord ? "unavailable" : !ready ? "notReady" : undefined;
  const choices = [
    { field: "supplier", label: t("receiptDraft.supplier"), options: suppliers, valid: supplierValid, hint: "chooseSupplier" },
    { field: "company", label: t("receiptDraft.company"), options: companies, valid: companyValid, hint: "chooseCompany" },
    { field: "warehouse", label: copy("warehouse"), options: destinationChoices, valid: warehouseValid, hint: "chooseWarehouse" },
  ] as const;
  const referenceIssue = !!value.deliveryReference && !referenceValid;

  return <section className="delivery-entry" aria-labelledby={`${id}-title`}>
    <header className="delivery-entry__intro">
      <h1 id={`${id}-title`}>{copy("title")}</h1>
      <p className="pc-note">{copy("hint")}</p>
    </header>
    <fieldset className="delivery-entry__header" disabled={busy} aria-label={copy("deliveryDetails")}>
      <label className="pc-field delivery-entry__reference">
        <span className="pc-field__label" id={`${id}-reference-label`}>{copy("reference")}</span>
        <input required maxLength={MAX_REFERENCE_LENGTH} value={value.deliveryReference}
          aria-labelledby={`${id}-reference-label`}
          aria-invalid={referenceIssue || undefined} aria-describedby={referenceIssue ? `${id}-reference` : undefined}
          onChange={(event) => onChange({ ...value, deliveryReference: event.target.value })} />
        {referenceIssue && <span id={`${id}-reference`} className="pc-note delivery-entry__error">{copy("referenceIssue")}</span>}
      </label>
      {choices.map(({ field, label, options, valid, hint }) => {
        const issue = !!value[field] && !valid;
        const unavailable = !options.length;
        return <label className="pc-field" key={field}>
          <span className="pc-field__label" id={`${id}-${field}-label`}>{label}</span>
          <select required value={valid ? value[field] : ""} disabled={unavailable}
            aria-labelledby={`${id}-${field}-label`}
            aria-invalid={issue || undefined} aria-describedby={issue || unavailable ? `${id}-${field}` : undefined}
            onChange={(event) => onChange({ ...value, [field]: event.target.value })}>
            <option value="">{copy(hint)}</option>
            {options.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
          </select>
          {(issue || unavailable) && <span id={`${id}-${field}`} className={`pc-note${issue ? " delivery-entry__error" : ""}`}>
            {copy(field === "warehouse" && !companyValid ? "companyFirst" :
              unavailable ? "noChoices" : field === "warehouse" ? "warehouseMismatch" : hint)}
          </span>}
        </label>;
      })}
    </fieldset>
    <div className="delivery-entry__add">
      <Button onClick={onAddItem} disabled={busy || items.rows.length >= MAX_ITEMS}>{copy("addItem")}</Button>
      {items.rows.length >= MAX_ITEMS && <p className="pc-note">{copy("itemLimit")}</p>}
    </div>
    {itemPicker && <fieldset className="delivery-entry__picker" disabled={busy} aria-label={copy("addItem")}>{itemPicker}</fieldset>}
    <NativeDeliveryItems {...items} rows={rows} lotMasterForRow={undefined} readOnly={false} disabled={busy} />
    <footer className="delivery-entry__record">
      <div>
        <p id={`${id}-no-stock`}>{copy("noStock")}</p>
        {actionHint && <p id={`${id}-action-hint`} role="status" className="pc-note">{copy(actionHint)}</p>}
      </div>
      <Button variant="primary" disabled={!canRecord || busy || !ready}
        aria-describedby={`${id}-no-stock${actionHint ? ` ${id}-action-hint` : ""}`}
        onClick={() => { if (canRecord && !busy && ready) onRecord({ header: value, rows: items.rows }); }}>
        {copy("record")}
      </Button>
    </footer>
  </section>;
}

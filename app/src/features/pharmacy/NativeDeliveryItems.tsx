import { type ComponentProps, useId, useLayoutEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Button } from "../../design/components";
import { canSaveReceiptLots, type LotAllocation, NativeReceiptLots, ReceiptLotProgress } from "./NativeReceiptLots";
import "./delivery-items.css";

export type NativeDeliveryItemRow = {
  key: string;
  nativeLineId?: string;
  itemCode: string;
  itemName: string;
  stockUnit: string;
  receiveUnit?: string;
  factor?: number;
  currency?: string;
  qty: string;
  rate: string;
  tracking: "ordinary" | "batch";
  lots: LotAllocation[];
  printedLot?: boolean;
  error?: string;
  canRemove?: boolean;
};

export type NativeDeliveryItemPatch = Partial<Pick<NativeDeliveryItemRow, "qty" | "rate" | "lots" | "printedLot">>;
type LotEditorProps = ComponentProps<typeof NativeReceiptLots>;
export type NativeDeliveryItemsProps = {
  idPrefix?: string;
  rows: readonly NativeDeliveryItemRow[];
  activeKey?: string;
  onActiveKeyChange: (key: string | undefined) => void;
  onRowChange: (key: string, patch: NativeDeliveryItemPatch) => void;
  onRemove: (key: string) => void;
  removedRow?: NativeDeliveryItemRow;
  onUndo: () => void;
  searchLots: (row: NativeDeliveryItemRow, ...args: Parameters<LotEditorProps["search"]>) =>
    ReturnType<LotEditorProps["search"]>;
  lotMasterForRow?: (row: NativeDeliveryItemRow) => LotEditorProps["master"];
  readOnly?: boolean;
  disabled?: boolean;
};

export function NativeDeliveryItems({
  idPrefix, rows, activeKey, onActiveKeyChange, onRowChange, onRemove, removedRow, onUndo, searchLots,
  lotMasterForRow, readOnly = false, disabled = false,
}: NativeDeliveryItemsProps) {
  const { t } = useTranslation();
  const copy = (key: string, data?: Record<string, string>) => t(`deliveryItems.${key}`, data);
  const generatedId = useId();
  const id = idPrefix ?? generatedId;
  const heading = useRef<HTMLHeadingElement>(null);
  const undo = useRef<HTMLDivElement>(null);
  const pendingFocus = useRef<{ action: "remove" | "undo"; key: string }>();
  const removedKey = removedRow?.key;
  const locked = readOnly || disabled;
  const rowId = (key: string) => `${id}-${encodeURIComponent(key)}`;

  useLayoutEffect(() => {
    const pending = pendingFocus.current;
    if (!pending || rows.some((row) => row.key === pending.key) !== (pending.action === "undo")) return;
    pendingFocus.current = undefined;
    const target = pending.action === "remove" ? undo.current?.querySelector("button") :
      document.getElementById(`${id}-${encodeURIComponent(pending.key)}-quantity`);
    (locked ? heading.current : target ?? heading.current)?.focus();
  }, [id, locked, removedKey, rows]);

  return <section className="delivery-items" aria-labelledby={`${id}-title`}>
    <h2 id={`${id}-title`} ref={heading} tabIndex={-1}>{copy("title")}</h2>
    {rows.length === 0 && <p className="pc-note">{copy("empty")}</p>}
    {rows.length > 0 && <ol className="delivery-items__list" role="list">
      {rows.map((row, index) => {
        const lineId = rowId(row.key);
        const errorId = row.error ? `${lineId}-error` : undefined;
        const receiveUnit = row.receiveUnit ?? row.stockUnit;
        const factor = row.factor ?? (receiveUnit === row.stockUnit ? 1 : 0);
        const tracked = row.tracking === "batch";
        const setupMissing = !tracked && row.printedLot;
        const value = { received: Number(row.qty), rows: row.lots };
        const assigned = tracked && canSaveReceiptLots(value, factor);
        const status = setupMissing ? "setupMissing" : !tracked ? "ordinary" :
          assigned ? "allocated" : row.lots.length ? "incomplete" : "unallocated";
        const expanded = tracked && activeKey === row.key;
        const qtyLabel = copy("received", { unit: receiveUnit });
        const rateLabel = row.currency ? copy("costCurrency", { currency: row.currency }) : copy("cost");
        return <li key={row.key} className="delivery-items__line">
           <div id={lineId} role="group" tabIndex={-1} aria-labelledby={`${lineId}-title`} aria-describedby={errorId}>
            <div className="delivery-items__summary">
              <div className="delivery-items__identity">
                <h3 id={`${lineId}-title`}><span className="delivery-items__number">{index + 1}.</span>{" "}
                  <bdi>{row.itemName || row.itemCode}</bdi></h3>
                <p className="pc-note"><bdi>{row.itemCode}</bdi>{" · "}
                  {copy("stockUnit", { unit: row.stockUnit })}</p>
                <Badge tone={setupMissing || (tracked && !assigned) ? "warning" : assigned ? "success" : "neutral"}>
                  {copy(status)}
                </Badge>
              </div>
              <div className="delivery-items__fields">
                {readOnly ? <dl className="delivery-items__values">
                  <div><dt>{qtyLabel}</dt><dd><bdi>{row.qty || "—"}</bdi></dd></div>
                  <div><dt>{rateLabel}</dt><dd><bdi>{row.rate || "—"}</bdi></dd></div>
                </dl> : <>
                  <label className="pc-field">
                    <span className="pc-field__label">{qtyLabel}</span>
                    <input id={`${lineId}-quantity`} type="number" inputMode="decimal" step="any" min="0"
                      value={row.qty} disabled={disabled} aria-describedby={errorId}
                      onChange={(event) => onRowChange(row.key, { qty: event.target.value })} />
                  </label>
                  <label className="pc-field">
                    <span className="pc-field__label">{rateLabel}</span>
                     <input id={`${lineId}-cost`} type="number" inputMode="decimal" step="any" min="0"
                      value={row.rate} disabled={disabled} aria-describedby={errorId}
                      onChange={(event) => onRowChange(row.key, { rate: event.target.value })} />
                  </label>
                </>}
              </div>
            </div>
            {row.error && <p id={errorId} className="pc-note delivery-items__issue">{row.error}</p>}
             {tracked && !expanded && <ReceiptLotProgress value={value} stockUnit={row.stockUnit}
               receiveUnit={receiveUnit} factor={factor} readOnly={locked} unsaved={!locked && row.lots.length > 0} />}
            <div className="delivery-items__actions">
              {tracked && <Button variant="secondary" aria-expanded={expanded} aria-controls={`${lineId}-lots`}
                onClick={() => onActiveKeyChange(expanded ? undefined : row.key)}>
                {copy(expanded ? "hideLots" : locked ? "viewLots" : row.lots.length ? "editLots" : "assignLots")}
              </Button>}
              {!tracked && !readOnly && <label className="delivery-items__printed">
                <input type="checkbox" checked={row.printedLot ?? false} disabled={disabled}
                  onChange={(event) => onRowChange(row.key, { printedLot: event.target.checked })} />
                <span>{copy("printedLot")}</span>
              </label>}
              {!readOnly && row.canRemove !== false && <Button variant="ghost" disabled={disabled}
                onClick={() => {
                  pendingFocus.current = { action: "remove", key: row.key };
                  onRemove(row.key);
                }}>
                {copy("remove")}
              </Button>}
            </div>
            {setupMissing && <p className="pc-note delivery-items__issue" role="status">{copy("setupHelp")}</p>}
            {tracked && <div id={`${lineId}-lots`} hidden={!expanded}>
              {expanded && <NativeReceiptLots value={value} stockUnit={row.stockUnit} receiveUnit={receiveUnit}
                 factor={factor} exactLookup inlineActions unsaved={!locked && row.lots.length > 0}
                 search={(query, signal) => searchLots(row, query, signal)}
                readOnly={locked} master={locked ? undefined : lotMasterForRow?.(row)}
                onChange={(next) => onRowChange(row.key, {
                  lots: next.rows,
                  ...(next.received !== value.received && { qty: String(next.received) }),
                })} />}
            </div>}
          </div>
        </li>;
      })}
    </ol>}
    {!readOnly && removedRow && <div className="delivery-items__undo" ref={undo}>
      <p role="status">{copy("removed", { item: removedRow.itemName || removedRow.itemCode })}</p>
      <Button disabled={disabled} onClick={() => {
        pendingFocus.current = { action: "undo", key: removedRow.key };
        onUndo();
      }}>{t("receiptLots.undo")}</Button>
    </div>}
  </section>;
}

import { type ComponentProps, type ReactNode, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Button } from "../../design/components";
import type { DeliveryEditInput, DeliveryEditReview } from "../../transport/native/delivery-receipts";
import { canSaveReceiptLots, type LotAllocation, NativeReceiptLots, type ReceiptLotChoice, ReceiptLotProgress } from "./NativeReceiptLots";
import "./delivery-lot-editor.css";

export type NativeDeliveryLotEditorProps = {
  snapshot: DeliveryEditReview;
  busy: boolean;
  onCancel: () => void;
  onSave: (input: DeliveryEditInput) => void;
  searchLots: (itemCode: string, query: string, signal: AbortSignal, stockUnit: string) =>
    Promise<{ choices: ReceiptLotChoice[]; hasMore: boolean; mayHaveMore?: boolean }>;
  lotMasterForRow?: (itemCode: string, stockUnit: string) => ComponentProps<typeof NativeReceiptLots>["master"];
  onDirtyChange?: (dirty: boolean) => void;
};

function Facts({ facts }: { facts: [string, ReactNode][] }) {
  return <dl className="delivery-lot-editor__facts">
    {facts.map(([label, fact]) => <div key={label}><dt>{label}</dt><dd><bdi>{fact}</bdi></dd></div>)}
  </dl>;
}

export function NativeDeliveryLotEditor(props: NativeDeliveryLotEditorProps) {
  return <LotEditor key={`${props.snapshot.name}:${props.snapshot.version}`} {...props} />;
}

function LotEditor({ snapshot, busy, onCancel, onSave, searchLots, lotMasterForRow, onDirtyChange }: NativeDeliveryLotEditorProps) {
  const { t } = useTranslation();
  const copy = (key: string) => t(`deliveryLotEditor.${key}`);
  const id = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const [activeLine, setActiveLine] = useState<string>();
  const [working, setWorking] = useState(() => Object.fromEntries(snapshot.items.map((row) => [
    row.line_id, row.lots.map<LotAllocation>((lot, index) => ({
      key: index + 1, lot: lot.batch_no, qty: String(lot.qty), expiry: lot.expiry_date,
    })),
  ])));
  const draftRows = snapshot.items.map((row) => {
    const lots = working[row.line_id] ?? [];
    const unchanged = row.lots.length === lots.length && row.lots.every((lot, index) =>
      lots[index]?.lot === lot.batch_no && Number(lots[index].qty) === lot.qty);
    const tracked = row.allocation_state !== "not_required";
    const complete = tracked && canSaveReceiptLots({ received: row.qty, rows: lots }, 1);
    const sameSet = row.lots.length === lots.length && row.lots.every((lot) =>
      lots.some((current) => current.lot === lot.batch_no));
    const valid = row.allocation_state === "allocated" ? sameSet && complete :
      row.allocation_state === "unallocated" ? lots.length === 0 || complete : lots.length === 0;
    return { row, lots, unchanged, tracked, complete, valid };
  });
  const dirty = draftRows.some(({ unchanged }) => !unchanged);
  const valid = draftRows.every((row) => row.valid);

  useLayoutEffect(() => { heading.current?.focus(); }, []);
  useEffect(() => { onDirtyChange?.(dirty); }, [dirty, onDirtyChange]);

  return <section className="delivery-lot-editor" aria-labelledby={`${id}-title`}>
    <header>
      <h1 id={`${id}-title`} ref={heading} tabIndex={-1}>{copy("title")}{" · "}<bdi>{snapshot.name}</bdi></h1>
      <p className="pc-note">{copy("intro")}</p>
    </header>
    <Facts facts={[
      [t("deliveryEntry.reference"), snapshot.supplier_delivery_note],
      [t("receiptDraft.supplier"), snapshot.supplier],
      [t("receiptDraft.company"), snapshot.company],
      [t("deliveryEntry.warehouse"), snapshot.warehouse],
      [t("deliveryEntry.postingDate"), snapshot.posting_date],
      [t("deliveryEntry.netTotal"), `${snapshot.net_total} ${snapshot.currency}`],
      [t("deliveryEntry.grandTotal"), `${snapshot.grand_total} ${snapshot.currency}`],
    ]} />
    <ol className="delivery-lot-editor__lines" aria-label={t("deliveryItems.title")} role="list">
      {draftRows.map(({ row, lots, tracked, complete, unchanged }, index) => {
        const lineTitle = `${id}-line-${index}`;
        const allocation = !tracked ? "ordinary" : complete ? "allocated" : lots.length ? "incomplete" : "unallocated";
        const assigned = row.allocation_state === "allocated";
        const expanded = activeLine === row.line_id;
        return <li key={row.line_id}>
          <div role="group" aria-labelledby={lineTitle} className="delivery-lot-editor__line">
            <div className="delivery-lot-editor__row-header">
              <h2 id={lineTitle}><bdi>{row.item_code}</bdi>{" · "}<bdi>{row.line_id}</bdi></h2>
              <Badge tone={!tracked ? "neutral" : complete ? "success" : "warning"}>{t(`deliveryItems.${allocation}`)}</Badge>
            </div>
            <Facts facts={[
              [t("deliveryItems.received", { unit: row.stock_uom }), row.qty],
              [t("deliveryItems.costCurrency", { currency: snapshot.currency }), row.rate],
            ]} />
             {tracked && !expanded && <ReceiptLotProgress value={{ received: row.qty, rows: lots }} stockUnit={row.stock_uom}
               receiveUnit={row.stock_uom} factor={1} unsaved={!unchanged} />}
            {tracked && <details className="delivery-lot-editor__details" open={expanded}>
              <summary onClick={(event) => {
                event.preventDefault();
                setActiveLine(expanded ? undefined : row.line_id);
              }}>{copy(assigned ? "editSplit" : "assign")}</summary>
              {expanded && <NativeReceiptLots value={{ received: row.qty, rows: lots }} stockUnit={row.stock_uom}
                receiveUnit={row.stock_uom} factor={1} disabled={busy}
                editMode={assigned ? "quantitiesOnly" : "fixedReceived"}
                 exactLookup inlineActions unsaved={!unchanged}
                 search={(query, signal) => searchLots(row.item_code, query, signal, row.stock_uom)}
                master={assigned ? undefined : lotMasterForRow?.(row.item_code, row.stock_uom)}
                onChange={({ rows }) => { if (!busy) setWorking((current) => ({ ...current, [row.line_id]: rows })); }} />}
            </details>}
          </div>
        </li>;
      })}
    </ol>
    <footer className="delivery-lot-editor__actions">
      <div>
        <p>{copy("noStock")}</p>
        {dirty && !valid && <p className="pc-note" role="status">{copy("finishSplit")}</p>}
      </div>
      <div className="delivery-lot-editor__buttons">
        <Button variant="ghost" disabled={busy} onClick={onCancel}>{t("action.cancel")}</Button>
        <Button variant="primary" disabled={busy || !dirty || !valid} onClick={() => {
          if (busy || !dirty || !valid) return;
          onSave({ items: draftRows.map(({ row, lots }) => ({
            line_id: row.line_id, item_code: row.item_code, qty: row.qty, rate: row.rate,
            lots: lots.map(({ lot, qty }) => ({ batch_no: lot, qty: Number(qty) })),
          })) });
        }}>{copy("save")}</Button>
      </div>
    </footer>
  </section>;
}

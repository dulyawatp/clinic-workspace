import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "../../design/components";
import { decimalQuantityRemaining, decimalQuantitySum, quantityNumber } from "../../domain/receipt-quantity";
import type { ReceiptBatchCreationPolicy } from "../../transport/native/receipt-batch-master";
import "./receipt-lots.css";

export type ReceiptLotChoice = { lot: string; expiry: string | null };
export type LotAllocation = ReceiptLotChoice & { key: number; qty: string };
export type LotWorkingCopy = { received: number; rows: LotAllocation[] };
type LotSearchPage = { choices: ReceiptLotChoice[]; hasMore: boolean; mayHaveMore?: boolean };
type LotLookup = (query: string, signal: AbortSignal) => Promise<LotSearchPage>;
type Props = {
  value: LotWorkingCopy; onChange: (value: LotWorkingCopy) => void;
  stockUnit: string; receiveUnit: string; factor: number;
  search: LotLookup; exactLookup?: boolean; readOnly?: boolean; disabled?: boolean; onPicking?: (open: boolean) => void;
  inlineActions?: boolean;
  unsaved?: boolean;
  editMode?: "fixedReceived" | "quantitiesOnly";
  master?: {
    readPolicy: (signal: AbortSignal) => Promise<ReceiptBatchCreationPolicy | undefined>;
    create: (policy: ReceiptBatchCreationPolicy, choose: (lot: ReceiptLotChoice) => boolean, close: () => void,
      initialBatchId?: string) => ReactNode;
    details?: (lot: ReceiptLotChoice, close: () => void) => ReactNode;
  };
};

function positive(n: number) { return Number.isFinite(n) && n > 0; }
function equal(a: number, b: number) {
  return Number.isFinite(a) && Number.isFinite(b) && Math.abs(a - b) <= Number.EPSILON * 16 * Math.max(Math.abs(a), Math.abs(b));
}
function assigned(rows: LotAllocation[]) {
  return decimalQuantitySum(rows, (row) => {
    const qty = Number(row.qty);
    return positive(qty) ? qty : 0;
  });
}
function remainingFromAssigned(total: ReturnType<typeof assigned>, received: number, factor: number) {
  return equal(quantityNumber(total), received * factor) ? 0 : decimalQuantityRemaining(total, received, factor);
}
export function remainingReceiptLots({ received, rows }: LotWorkingCopy, factor: number) {
  return remainingFromAssigned(assigned(rows), received, factor);
}
export function canSaveReceiptLots(value: LotWorkingCopy, factor: number) {
  return positive(factor) && positive(value.received) && value.rows.length > 0 &&
    new Set(value.rows.map((row) => row.lot.trim())).size === value.rows.length &&
    value.rows.every((row) => row.lot.trim() && positive(Number(row.qty))) &&
    equal(quantityNumber(assigned(value.rows)), value.received * factor);
}

export function ReceiptLotProgress({ value, factor, stockUnit, receiveUnit, readOnly, unsaved, action }: {
  value: LotWorkingCopy; factor: number; stockUnit: string; receiveUnit: string; readOnly?: boolean; unsaved?: boolean;
  action?: ReactNode;
}) {
  const { t, i18n } = useTranslation();
  const copy = (key: string, data?: Record<string, string>) => t(`receiptLots.${key}`, data);
  if (!positive(factor)) return <div className="receipt-lots__progress">
    <p className="pc-note">{copy("conversionUnknown")}</p>{action}
  </div>;
  const allocation = assigned(value.rows);
  const total = quantityNumber(allocation);
  const required = value.received * factor;
  const remaining = remainingFromAssigned(allocation, value.received, factor);
  const format = new Intl.NumberFormat(i18n.language, { maximumSignificantDigits: 14 });
  const unit = stockUnit;
  const summary = <div className="receipt-lots__summary" role="status">
      <strong>{copy("assigned", { unit, assigned: format.format(total), required: format.format(required) })}</strong>
      {remaining !== 0 && !readOnly && <span>{copy(remaining > 0 ? "remaining" : "over",
        { unit, qty: format.format(Math.abs(remaining)) })}</span>}
      {(factor !== 1 || receiveUnit !== stockUnit) &&
        <span>{copy("conversion", { unit, receiveUnit, factor: format.format(factor) })}</span>}
      {unsaved && <span>{copy("unsaved")}</span>}
    </div>;
  return action ? <div className="receipt-lots__progress">{summary}{action}</div> : summary;
}

export function NativeReceiptLots({ value, onChange, stockUnit, receiveUnit, factor, search, readOnly, disabled,
  exactLookup, master, onPicking, editMode, inlineActions, unsaved }: Props) {
  const { t, i18n } = useTranslation();
  const copy = (key: string, data?: Record<string, string>) => t(`receiptLots.${key}`, data);
  const id = useId();
  const add = useRef<HTMLSpanElement>(null);
  const focusAdd = () => add.current?.querySelector("button")?.focus();
  const searchField = useRef<HTMLInputElement>(null);
  const section = useRef<HTMLElement>(null);
  const pendingFocus = useRef<string>();
  const request = useRef<AbortController>();
  const policyRequest = useRef<AbortController>();
  const [adding, setAdding] = useState(false);
  const [masterView, setMasterView] = useState<"create" | ReceiptLotChoice>();
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<LotSearchPage>();
  const [creationPolicy, setCreationPolicy] = useState<ReceiptBatchCreationPolicy>();
  const [lookup, setLookup] = useState<"loading" | "failed">();
  const [replacing, setReplacing] = useState<number>();
  const [removed, setRemoved] = useState<{ row: LotAllocation; index: number }>();
  const [reduce, setReduce] = useState(false);
  useEffect(() => () => { request.current?.abort(); policyRequest.current?.abort(); }, []);
  useEffect(() => {
    if (adding && !masterView) searchField.current?.focus();
  }, [adding, masterView]);
  useEffect(() => {
    if (!adding) return;
    onPicking?.(true);
    return () => onPicking?.(false);
  }, [adding, onPicking]);
  useEffect(() => {
    if (pendingFocus.current) {
      const fieldId = pendingFocus.current;
      pendingFocus.current = undefined;
      const field = document.getElementById(fieldId);
      if (section.current?.contains(field)) field?.focus();
    }
  }, [value.rows]);

  const canChange = !readOnly && positive(factor) && !disabled;
  const editable = canChange && !masterView;
  const canChoose = !readOnly && editMode !== "quantitiesOnly";
  const allocation = assigned(value.rows);
  const total = quantityNumber(allocation);
  const remaining = remainingFromAssigned(allocation, value.received, factor);
  const format = new Intl.NumberFormat(i18n.language, { maximumSignificantDigits: 14 });
  const qty = (n: number) => format.format(n);
  const units = { unit: stockUnit };
  const expiryText = (expiry: string | null) => expiry ? copy("expiryValue", { expiry }) : copy("expiryUnavailable");
  const canReduce = editMode === undefined && remaining > 0 && positive(total) &&
    canSaveReceiptLots({ ...value, received: total / factor }, factor);

  function update(rows: LotAllocation[], received = value.received) {
    setReduce(false);
    onChange({ rows, received });
  }
  function replace(key: number, next: LotAllocation) {
    update(value.rows.map((row) => row.key === key ? next : row));
  }
  function nextKey() { return Math.max(0, removed?.row.key ?? 0, ...value.rows.map((row) => row.key)) + 1; }
  function resetSearch(clearQuery = true) {
    request.current?.abort();
    if (clearQuery) setQuery("");
    setResults(undefined); setLookup(undefined);
  }
  function open(key?: number) {
    resetSearch(!exactLookup || key !== replacing);
    setReplacing(key); setMasterView(undefined); setAdding(true); setCreationPolicy(undefined);
    policyRequest.current?.abort();
    if (master) {
      const controller = new AbortController();
      policyRequest.current = controller;
      void master.readPolicy(controller.signal).then((policy) => {
        if (!controller.signal.aborted) setCreationPolicy(policy);
      }).catch(() => { /* Batch create is unavailable; lot selection is independent. */ });
    }
    if (!exactLookup) void find("");
    if (adding) searchField.current?.focus();
  }
  function choose(choice: ReceiptLotChoice) {
    if (value.rows.some((row) => row.key !== replacing && row.lot === choice.lot)) return false;
    const previous = value.rows.find((row) => row.key === replacing);
    const key = previous?.key ?? nextKey();
    const quantity = previous?.qty ?? (remaining > 0 ? String(remaining) : "");
    const row: LotAllocation = { ...choice, key, qty: quantity };
    pendingFocus.current = `${id}-${key}-qty`;
    if (previous) replace(key, row);
    else update([...value.rows, row]);
    if (choice.lot === removed?.row.lot) setRemoved(undefined);
    policyRequest.current?.abort();
    setAdding(false); setMasterView(undefined); resetSearch();
    return true;
  }
  async function find(term: string) {
    if (!canChange) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLookup("loading"); setResults(undefined);
    try {
      const choices = await search(term.trim(), controller.signal);
      if (!controller.signal.aborted) { setResults(choices); setLookup(undefined); }
    } catch {
      if (!controller.signal.aborted) setLookup("failed");
    }
  }
  const completeMiss = results && !results.hasMore && !results.mayHaveMore && !results.choices.length;
  const addLot = canChoose && <span ref={add}><Button disabled={!editable} onClick={() => open()}>
    {copy(inlineActions && value.rows.length ? "addAnother" : "add")}
  </Button></span>;
  const recount = !readOnly && canReduce && (reduce ?
    <div className="receipt-lots__actions">
      <span>{copy("reduceCheck", { qty: qty(total / factor), unit: receiveUnit })}</span>
      <Button disabled={!editable} onClick={() => { update(value.rows, total / factor); focusAdd(); }}>{copy("reduceConfirm")}</Button>
      <Button variant="ghost" onClick={() => setReduce(false)}>{t("action.cancel")}</Button>
    </div> :
    <div><Button variant="ghost" disabled={!editable} onClick={() => setReduce(true)}>
      {copy("reduce", { qty: qty(total / factor), unit: receiveUnit })}
    </Button></div>);
  return <section ref={section} className="receipt-lots" aria-labelledby={`${id}-title`}>
    <div className="receipt-lots__heading">
      <h3 id={`${id}-title`}>{copy("title")}</h3>
      {!inlineActions && addLot}
    </div>
    <ReceiptLotProgress {...{ value, factor, stockUnit, receiveUnit, readOnly, unsaved }} action={inlineActions && addLot} />
    {value.rows.length > 0 && <ul className="receipt-lots__rows" aria-label={copy("title")}>
      {value.rows.map((row, index) => {
        const itemId = `${id}-${row.key}`;
        const invalidQty = !positive(Number(row.qty));
        return <li className="receipt-lots__row" key={row.key}>
          <div className="receipt-lots__fields">
            <div className="receipt-lots__identity" id={`${itemId}-lot`}>
              <strong><bdi>{row.lot}</bdi></strong>
              <span>{expiryText(row.expiry)}</span>
            </div>
            {readOnly ? <bdi>{qty(Number(row.qty))} {stockUnit}</bdi> :
              <label className="pc-field">
                <span className="pc-field__label">{copy("quantity", units)}</span>
                <input id={`${itemId}-qty`} type="number" inputMode="decimal" min="0" step="any" value={row.qty}
                  disabled={!editable}
                  aria-invalid={invalidQty || undefined}
                  aria-describedby={`${itemId}-lot${invalidQty ? ` ${itemId}-qty-error` : ""}`}
                  onChange={(event) => replace(row.key, { ...row, qty: event.target.value })} />
              </label>}
          </div>
          {!readOnly && <>
            {invalidQty && <p id={`${itemId}-qty-error`} className="pc-note">{copy("positive")}</p>}
            {canChoose && <div className="pc-row">
              <Button variant="ghost" disabled={!editable} onClick={() => open(row.key)}>{copy("changeLot")}</Button>
              <Button variant="ghost" disabled={!editable} onClick={() => {
                setRemoved({ row, index });
                update(value.rows.filter((other) => other.key !== row.key));
                focusAdd();
              }}>{copy("remove")}</Button>
            </div>}
          </>}
        </li>;
      })}
    </ul>}
    {canChoose && removed && <div className="receipt-lots__actions">
      <span>{copy("removed", { lot: removed.row.lot || copy("newLot") })}</span>
      <Button disabled={!editable} onClick={() => {
        const rows = value.rows.slice();
        rows.splice(removed.index, 0, removed.row);
        update(rows);
        setRemoved(undefined);
        focusAdd();
      }}>{copy("undo")}</Button>
    </div>}
    {!inlineActions && recount}
    {canChoose && adding && master && masterView === "create" && creationPolicy?.current() &&
       master.create(creationPolicy, choose, () => {
         if (exactLookup) resetSearch(false);
         setMasterView(undefined);
       }, exactLookup ? query.trim() : undefined)}
     {canChoose && adding && masterView && masterView !== "create" && master?.details?.(masterView, () => {
      setMasterView(undefined); void find(query);
    })}
    {canChoose && adding && !masterView && <fieldset className="receipt-lots__picker" disabled={!editable}>
      <legend>{copy(replacing === undefined ? "add" : "changeLot")}</legend>
        <label className="pc-field">
           <span className="pc-field__label">{copy(exactLookup ? "printedId" : "find")}</span>
          <input type="search" ref={searchField} maxLength={140} value={query}
            onKeyDown={(event) => { if (event.key === "Enter") { event.preventDefault(); if (query.trim()) void find(query); } }}
            onChange={(event) => {
              request.current?.abort(); setLookup(undefined); setResults(undefined); setQuery(event.target.value);
            }} />
        </label>
        <div className="pc-row">
          <Button disabled={!query.trim() || lookup === "loading"} onClick={() => { void find(query); }}>{copy("search")}</Button>
           {master && creationPolicy?.current() && (!exactLookup || completeMiss) &&
             <Button variant={exactLookup ? "secondary" : "ghost"} onClick={() => setMasterView("create")}>{copy("newLot")}</Button>}
        </div>
        {lookup && <p role={lookup === "failed" ? "alert" : "status"} className="pc-note">{copy(lookup)}</p>}
        {results && results.choices.length > 0 && <ul className="receipt-item-results" aria-label={copy("results")}>
          {results.choices.map((choice) => <li className="pc-row" key={choice.lot}>
            <Button disabled={value.rows.some((row) => row.key !== replacing && row.lot === choice.lot)} onClick={() => choose(choice)}>
              <bdi>{choice.lot}</bdi>{" · "}{expiryText(choice.expiry)}
            </Button>
             {master?.details && <Button variant="ghost" aria-label={copy("detailsFor", { lot: choice.lot })}
              onClick={() => setMasterView(choice)}>{copy("details")}</Button>}
          </li>)}
        </ul>}
        {results && (results.hasMore || results.mayHaveMore) &&
          <p role="status" className="pc-note">{copy(results.hasMore ? "narrow" : "partial")}</p>}
         {completeMiss && <p role="status" className="pc-note">{copy(exactLookup ? "noSelectableMatch" : "noResults")}</p>}
      <div><Button variant="ghost" onClick={() => {
         policyRequest.current?.abort(); setAdding(false); resetSearch(!exactLookup); focusAdd();
      }}>{copy("closePicker")}</Button></div>
     </fieldset>}
    {inlineActions && recount}
  </section>;
}

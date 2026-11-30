import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import { type InventoryRows } from "../../transport/native/inventory-read";
import {
  createReceiptDraft, type Delivery, type DraftInput, postReceipt, type Receipt, type ReceiptOptions,
  readReceiptOptions, readReceiptStatus, ReceiptRequestError, sameReceipt,
} from "../../transport/native/receipt-draft";

type Feedback = "unavailable" | "denied" | "rejected" | "conflict" | "draftUnknown" | "postUnknown" | "notFound" | "storage";

function guardKey(kind: "draft" | "post", ...parts: string[]) {
  let hash = 0xcbf29ce484222325n;
  for (const char of JSON.stringify(parts.map((part) => part.toUpperCase()))) {
    hash = BigInt.asUintN(64, (hash ^ BigInt(char.codePointAt(0)!)) * 0x100000001b3n);
  }
  return `clinic.receipt.${kind}.${hash.toString(16)}`;
}
function draftKey(delivery: Delivery) {
  return guardKey("draft", delivery.company, delivery.supplier, delivery.supplier_delivery_note);
}
async function draftFingerprint(intent: DraftInput & { currency: string }) {
  // Canonical wire values in fixed order. Store only the hash, never the form values.
  const encoded = new TextEncoder().encode(JSON.stringify([
    intent.company, intent.supplier, intent.supplier_delivery_note, intent.item_code, intent.stock_uom,
    intent.warehouse, intent.currency, intent.qty, intent.rate,
  ]));
  const digest = await crypto.subtle.digest("SHA-256", encoded);
  return `intent-v1:${Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("")}`;
}
function clear(key: string) {
  try { localStorage.removeItem(key); } catch { /* Leave conservative marker. */ }
}

export function NativeReceiptDraft({ item, lockItem, showReview }: {
  item?: InventoryRows["items"]; lockItem: (locked: boolean) => void; showReview: (reviewing: boolean) => void;
}) {
  const { t } = useTranslation();
  const label = (key: string, values?: Record<string, string>) => t(`receiptDraft.${key}`, values);
  const [company, setCompany] = useState("");
  const [supplier, setSupplier] = useState("");
  const [reference, setReference] = useState("");
  const [warehouse, setWarehouse] = useState("");
  const [qty, setQty] = useState("");
  const [rate, setRate] = useState("");
  const [options, setOptions] = useState<ReceiptOptions>();
  const [optionError, setOptionError] = useState<"denied" | "unavailable">();
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>();
  const [draftUnknown, setDraftUnknown] = useState(false);
  const [postBlocked, setPostBlocked] = useState<"unknown" | "rejected">();
  const [receipt, setReceipt] = useState<Receipt>();
  const inFlight = useRef(false);
  const life = useRef<AbortController>();
  const heading = useRef<HTMLHeadingElement>(null);
  const feedbackRef = useRef<HTMLParagraphElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    life.current = controller;
    return () => controller.abort();
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    void readReceiptOptions(company, controller.signal).then((next) => {
      if (controller.signal.aborted) return;
      if (!company && next.companies.length === 1) {
        setCompany(next.companies[0]!.name);
      } else setOptions(next);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) {
        setOptions(undefined);
        setOptionError(error instanceof ReceiptRequestError && error.kind === "denied" ? "denied" : "unavailable");
      }
    });
    return () => controller.abort();
  }, [company, revision]);
  useEffect(() => { if (receipt) heading.current?.focus(); }, [receipt?.name, receipt?.docstatus]); // focus only on step changes
  useEffect(() => { if (feedback) feedbackRef.current?.focus(); }, [feedback]);
  useEffect(() => { setQty(""); setRate(""); setWarehouse(""); }, [item?.item_code]);
  useEffect(() => { lockItem(busy || draftUnknown || Boolean(receipt)); }, [busy, draftUnknown, receipt, lockItem]);
  useEffect(() => { showReview(Boolean(receipt)); }, [receipt, showReview]);

  const currency = options?.companies.find(({ name }) => name === company)?.currency;
  const warehouses = options?.warehouses.filter((entry) => entry.company === company) ?? [];
  const eligibleItem = item && item.has_batch_no === 0 &&
    options?.items.some(({ name, stock_uom }) => name === item.item_code && stock_uom === item.stock_uom);
  const delivery = { company, supplier, supplier_delivery_note: reference.trim() };
  const canFind = Boolean(currency && options?.suppliers.some(({ name }) => name === supplier) && delivery.supplier_delivery_note);
  const canCreate = canFind && options?.can_create === true && eligibleItem &&
    warehouses.some(({ name }) => name === warehouse) &&
    Number.isFinite(Number(qty)) && Number(qty) > 0 && Number.isFinite(Number(rate)) && Number(rate) > 0;

  async function run(action: (signal: AbortSignal) => Promise<void>) {
    const signal = life.current?.signal;
    if (!signal || signal.aborted || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setFeedback(undefined);
    try { await action(signal); }
    finally { if (!signal.aborted) { inFlight.current = false; setBusy(false); } }
  }

  function begin(key: string, unknown: () => void, marker = "1") {
    try {
      if (localStorage.getItem(key) !== null) { unknown(); return false; }
      localStorage.setItem(key, marker);
      if (localStorage.getItem(key) === marker) return true;
    } catch { /* Do not write without a repeat guard. */ }
    setFeedback("storage");
    return false;
  }

  function writeFailure(error: unknown, key: string, onUnknown: () => void) {
    if (error instanceof ReceiptRequestError && error.kind !== "unavailable") {
      clear(key);
      setFeedback(error.kind);
    } else onUnknown();
  }

  function save() {
    if (!canCreate || !item || !currency || draftUnknown || receipt) return;
    void run(async (signal) => {
      const key = draftKey(delivery);
      const unknown = () => { setDraftUnknown(true); setFeedback("draftUnknown"); };
      const input: DraftInput = { ...delivery, item_code: item.item_code, stock_uom: item.stock_uom,
        warehouse, qty: Number(qty), rate: Number(rate) };
      let marker: string;
      try {
        marker = await draftFingerprint({ ...input, currency });
      } catch {
        if (!signal.aborted) setFeedback("storage");
        return;
      }
      if (signal.aborted || !begin(key, unknown, marker)) return;
      try {
        const result = await createReceiptDraft(input, currency);
        const persisted = await draftFingerprint(result);
        if (signal.aborted) return;
        if (persisted !== marker || localStorage.getItem(key) !== marker) { unknown(); return; }
        clear(key);
        setReceipt(result);
      } catch (error) { if (!signal.aborted) writeFailure(error, key, unknown); }
    });
  }

  function find() {
    if (!canFind || !currency) return;
    void run(async (signal) => {
      try {
        const result = await readReceiptStatus(delivery, signal);
        if (signal.aborted) return;
        const key = draftKey(delivery);
        const marker = localStorage.getItem(key);
        if (draftUnknown || marker !== null) {
          setDraftUnknown(true);
          if (!result || !marker?.startsWith("intent-v1:")) { setFeedback("draftUnknown"); return; }
          const persisted = await draftFingerprint(result);
          if (signal.aborted) return;
          if (persisted !== marker || localStorage.getItem(key) !== marker) { setFeedback("draftUnknown"); return; }
        }
        if (!result) { setFeedback("notFound"); return; }
        if (result.currency !== currency) {
          setFeedback("unavailable");
          return;
        }
        if (marker !== null) clear(key);
        try { setPostBlocked(result.docstatus === 0 && localStorage.getItem(guardKey("post", result.name)) !== null
          ? "unknown" : undefined); }
        catch { setPostBlocked("unknown"); }
        setDraftUnknown(false);
        setReceipt(result);
      } catch { if (!signal.aborted) setFeedback("unavailable"); }
    });
  }

  function post() {
    if (!receipt || receipt.docstatus !== 0 || !receipt.can_submit || postBlocked) return;
    void run(async (signal) => {
      const key = guardKey("post", receipt.name);
      const unknown = () => { setPostBlocked("unknown"); setFeedback("postUnknown"); };
      if (!begin(key, unknown)) return;
      try {
        const result = await postReceipt(receipt);
        clear(key);
        if (!signal.aborted) setReceipt(result);
      } catch (error) {
        if (signal.aborted) return;
        setPostBlocked("rejected");
        writeFailure(error, key, unknown);
      }
    });
  }

  function check() {
    if (!receipt) return;
    void run(async (signal) => {
      try {
        const result = await readReceiptStatus({ name: receipt.name }, signal);
        if (signal.aborted) return;
        if (!result || !sameReceipt(result, receipt) || result.docstatus !== 1) {
          setFeedback("postUnknown");
          return;
        }
        clear(guardKey("post", receipt.name));
        setReceipt(result);
        setPostBlocked(undefined);
      } catch { if (!signal.aborted) setFeedback("postUnknown"); }
    });
  }

  const notice = feedback && <p ref={feedbackRef} tabIndex={-1} role="alert" className="pc-error">{label(feedback)}</p>;
  if (receipt) {
    const posted = receipt.docstatus === 1;
    const facts = [
      ["receiptId", receipt.name], ["company", receipt.company], ["supplier", receipt.supplier],
      ["reference", receipt.supplier_delivery_note], ["item", `${receipt.item_code} · ${receipt.stock_uom}`],
      ["warehouse", receipt.warehouse], ["quantity", `${receipt.qty} ${receipt.stock_uom}`],
      ["unitCost", `${receipt.currency} ${receipt.rate}`], ["net", `${receipt.currency} ${receipt.net_total}`],
      ["total", `${receipt.currency} ${receipt.grand_total}`],
    ] as const;
    return <section className="pc-card" aria-label={label(posted ? "posted" : "review")}>
      <div className="pc-card__body pc-stack">
        <h2 ref={heading} tabIndex={-1}>{label(posted ? "posted" : "review")}</h2>
        {!posted && <p className="pc-note">{label("noStock")}</p>}
        <dl className="receipt-draft-facts">
          {facts.map(([key, value]) => <div key={key}><dt>{label(key)}</dt><dd><bdi>{value}</bdi></dd></div>)}
        </dl>
        {notice}
        {!posted && !receipt.can_submit && <p className="pc-note">{label("cannotPost")}</p>}
        {!posted && postBlocked === "unknown" && !feedback && <p role="status" className="pc-note">{label("postUnknown")}</p>}
        <div className="pc-row">
          {posted ? <Button key="another" onClick={() => {
            setReceipt(undefined); setPostBlocked(undefined); setReference(""); setQty(""); setRate("");
          }}>{label("another")}</Button> :
            postBlocked === "unknown" ? <Button key="check" disabled={busy} onClick={check}>{label("check")}</Button> :
              !postBlocked && receipt.can_submit && <Button key="post" variant="primary" disabled={busy} onClick={post}>{label("post")}</Button>}
        </div>
      </div>
    </section>;
  }

  function select(key: string, value: string, names: string[], onChange: (value: string) => void) {
    return <label className="pc-field">
      <span className="pc-field__label">{label(key)}</span>
      <select aria-label={label(key)} value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">{label("choose")}</option>
        {[...new Set(names)].map((name) => <option key={name}>{name}</option>)}
      </select>
    </label>;
  }

  return <Card title={label("title")}>
    <div className="pc-stack">
      <p className="pc-note">{label("scope")}</p>
      {!options ? optionError ? <><p role="status">{label(optionError)}</p>
        {optionError === "unavailable" && <div><Button onClick={() => {
          setOptionError(undefined); setRevision((value) => value + 1);
        }}>{t("action.retry")}</Button></div>}</> : <p role="status">{t("common.loading")}</p> : <>
        {(!options.can_create || !options.companies.length ||
          (currency && (!options.suppliers.length || !warehouses.length))) &&
          <p role="status" className="pc-note">{label("cannotCreate")}</p>}
        {item?.has_batch_no ? <p role="status" className="pc-note">{label("batch")}</p> :
          item && currency && !eligibleItem && <p role="status" className="pc-note">{label("itemUnavailable")}</p>}
        {options.companies.length > 0 && <form className="pc-stack" onSubmit={(event) => { event.preventDefault(); save(); }}>
          <fieldset className="receipt-draft-fields" disabled={busy || draftUnknown}>
            {select("company", company, options.companies.map(({ name }) => name), (value) => {
              if (value === company) return;
              setCompany(value); setSupplier(""); setWarehouse(""); setRate(""); setFeedback(undefined);
              if (value) setOptions((current) => current && { ...current, can_create: false, suppliers: [], warehouses: [], items: [] });
            })}
            {select("supplier", supplier, options.suppliers.map(({ name }) => name), setSupplier)}
            <label className="pc-field"><span className="pc-field__label">{label("reference")}</span>
              <input value={reference} maxLength={140} onChange={(event) => setReference(event.target.value)} /></label>
            {item && eligibleItem && options.can_create && <>
              {select("warehouse", warehouse, warehouses.map(({ name }) => name), setWarehouse)}
              <label className="pc-field"><span className="pc-field__label">{label("qty", { unit: item.stock_uom })}</span>
                <input type="number" step="any" min="0" value={qty} onChange={(event) => setQty(event.target.value)} /></label>
              <label className="pc-field"><span className="pc-field__label">{label("rate", { unit: item.stock_uom, currency: currency ?? "" })}</span>
                <input type="number" step="any" min="0" value={rate} onChange={(event) => setRate(event.target.value)} /></label>
            </>}
          </fieldset>
          {notice}
          {draftUnknown && feedback !== "draftUnknown" && <p className="pc-note">{label("draftUnknown")}</p>}
          <div className="pc-row">
            {!draftUnknown && item && eligibleItem && options.can_create &&
              <Button type="submit" variant="primary" disabled={!canCreate || busy}>{label("save")}</Button>}
            <Button disabled={busy || !canFind} onClick={find}>{label("find")}</Button>
          </div>
        </form>}
      </>}
    </div>
  </Card>;
}

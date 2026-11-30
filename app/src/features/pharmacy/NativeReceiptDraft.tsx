import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import { type InventoryRows } from "../../transport/native/inventory-read";
import {
  createReceiptDraft, createReceiptSupplier, type Delivery, type DraftInput, postReceipt, type Receipt, type ReceiptOptions,
  readReceiptOptions, readReceiptStatus, ReceiptRequestError, sameReceipt, searchReceiptSuppliers, type SupplierConfirmation,
} from "../../transport/native/receipt-draft";

type Feedback = "unavailable" | "denied" | "rejected" | "conflict" | "draftUnknown" | "postUnknown" | "notFound" | "storage";
type SupplierFeedback = "created" | "existing" | "unknown" | "refreshFailed" | "searchFailed" | "notListed" | "denied" | "rejected";
type SupplierResults = Awaited<ReturnType<typeof searchReceiptSuppliers>>;
const matchSupplier = (value: string) => value.trim().normalize("NFC").toLowerCase();
const MAX_SUPPLIER_MATCHES = 8;

function exactSupplier(result: SupplierResults, expected: string) {
  return !result.has_more && result.suppliers.length === 1 && result.suppliers[0]?.name === expected;
}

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

async function matchesPendingDraft(key: string, marker: string | null, result: Receipt | null, signal: AbortSignal) {
  return Boolean(result && marker?.startsWith("intent-v1:") && await draftFingerprint(result) === marker &&
    !signal.aborted && localStorage.getItem(key) === marker);
}

async function confirmDirectDraft(receipt: Receipt, signal: AbortSignal) {
  const { company, supplier, supplier_delivery_note } = receipt;
  const delivery = { company, supplier, supplier_delivery_note };
  const key = draftKey(delivery);
  try {
    const marker = localStorage.getItem(key);
    if (marker === null) return true;
    if (!marker.startsWith("intent-v1:")) return false;
    const result = await readReceiptStatus(delivery, signal);
    if (!result || !sameReceipt(result, receipt) || result.docstatus !== receipt.docstatus ||
        result.version !== receipt.version || !(await matchesPendingDraft(key, marker, result, signal))) return false;
    if (signal.aborted || localStorage.getItem(key) !== marker) return false;
    clear(key);
    return localStorage.getItem(key) === null;
  } catch { return false; }
}

function hasPendingPost(receipt: Receipt) {
  try { return localStorage.getItem(guardKey("post", receipt.name)) !== null; }
  catch { return true; }
}

type DirectReview = {
  receipt: Receipt; canPost: boolean; stockVerified: boolean; explanation?: string; postingDate: ReactNode;
  itemIdentity?: ReactNode;
};
type Props = {
  item?: InventoryRows["items"]; lockItem: (locked: boolean) => void; showReview: (reviewing: boolean) => void;
  itemEntry?: ReactNode;
  directReview?: never;
} | { directReview: DirectReview; item?: never; lockItem?: never; showReview?: never; itemEntry?: never };

export function NativeReceiptDraft({ item, lockItem, showReview, itemEntry, directReview }: Props) {
  const { t } = useTranslation();
  const label = (key: string, values?: Record<string, string>) => t(`receiptDraft.${key}`, values);
  const supplierLabel = (key: string) => t(`receiptSupplier.${key}`);
  const receiptFormId = useId();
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
  const [postBlocked, setPostBlocked] = useState<"unknown" | "rejected" | undefined>(() =>
    directReview?.receipt.docstatus === 0 && hasPendingPost(directReview.receipt) ? "unknown" : undefined);
  const [posting, setPosting] = useState(false);
  const [stockVerified, setStockVerified] = useState(directReview?.stockVerified ?? false);
  const [receipt, setReceipt] = useState<Receipt | undefined>(directReview?.receipt);
  const [directDraftGuard, setDirectDraftGuard] = useState<"checking" | "blocked" | "clear">(
    directReview?.receipt.docstatus === 0 && directReview.canPost ? "checking" : "clear");
  const inFlight = useRef(false);
  const life = useRef<AbortController>();
  const heading = useRef<HTMLHeadingElement>(null);
  const feedbackRef = useRef<HTMLParagraphElement>(null);
  const [supplierMode, setSupplierMode] = useState<"find" | "add" | "check">();
  const [supplierResults, setSupplierResults] = useState<SupplierResults>();
  const [retainedSupplier, setRetainedSupplier] = useState<{ name: string; current: () => boolean }>();
  const [supplierName, setSupplierName] = useState("");
  const [supplierType, setSupplierType] = useState("");
  const [supplierFeedback, setSupplierFeedback] = useState<SupplierFeedback>();
  const [supplierDenied, setSupplierDenied] = useState(false);
  const [supplierFollowUp, setSupplierFollowUp] = useState<SupplierConfirmation | "unknown">();
  const [supplierBusy, setSupplierBusy] = useState(false);
  const supplierWork = useRef<AbortController>();
  const attemptedSupplier = useRef("");
  const optionsCurrent = useRef<() => boolean>();
  const supplierInput = useRef<HTMLInputElement>(null);
  const supplierSelect = useRef<HTMLSelectElement>(null);
  const supplierTrigger = useRef<HTMLButtonElement>(null);
  const supplierFind = useRef<HTMLButtonElement>(null);
  const supplierFocus = useRef<"input" | "trigger" | "find" | "select">();

  useEffect(() => {
    const controller = new AbortController();
    life.current = controller;
    return () => { controller.abort(); supplierWork.current?.abort(); };
  }, []);
  useEffect(() => {
    if (directReview) return;
    const controller = new AbortController();
    const contextCurrent = captureClinicRequestContext();
    void readReceiptOptions(company, controller.signal).then((next) => {
      if (controller.signal.aborted) return;
      if (!company && next.companies.length === 1) {
        setCompany(next.companies[0]!.name);
      } else {
        optionsCurrent.current = contextCurrent;
        setOptions(next);
        setOptionError(undefined);
      }
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) {
        setOptions(undefined);
        setOptionError(error instanceof ReceiptRequestError && error.kind === "denied" ? "denied" : "unavailable");
      }
    });
    return () => controller.abort();
  }, [company, revision, directReview]);
  useEffect(() => {
    if (!directReview?.canPost || directReview.receipt.docstatus !== 0) return;
    const controller = new AbortController();
    void confirmDirectDraft(directReview.receipt, controller.signal).then((confirmed) => {
      if (!controller.signal.aborted) setDirectDraftGuard(confirmed ? "clear" : "blocked");
    });
    return () => controller.abort();
  }, [directReview]);
  useEffect(() => { if (receipt) heading.current?.focus(); }, [receipt?.name, receipt?.docstatus]); // focus only on step changes
  useEffect(() => { if (feedback) feedbackRef.current?.focus(); }, [feedback]);
  useEffect(() => { setQty(""); setRate(""); setWarehouse(""); }, [item?.item_code]);
  useEffect(() => { lockItem?.(busy || draftUnknown || Boolean(receipt)); }, [busy, draftUnknown, receipt, lockItem]);
  useEffect(() => { showReview?.(Boolean(receipt)); }, [receipt, showReview]);
  useEffect(() => {
    if (supplierBusy) return;
    if (supplierFocus.current === "input") supplierInput.current?.focus();
    if (supplierFocus.current === "trigger") (supplierTrigger.current ?? supplierSelect.current)?.focus();
    if (supplierFocus.current === "find") (supplierFind.current ?? supplierSelect.current)?.focus();
    if (supplierFocus.current === "select") supplierSelect.current?.focus();
    supplierFocus.current = undefined;
  }, [supplierMode, supplierBusy]);

  const currency = options?.companies.find(({ name }) => name === company)?.currency;
  const warehouses = options?.warehouses.filter((entry) => entry.company === company) ?? [];
  const eligibleItem = item && item.has_batch_no === 0 &&
    options?.items.some(({ name, stock_uom }) => name === item.item_code && stock_uom === item.stock_uom);
  const delivery = { company, supplier, supplier_delivery_note: reference.trim() };
  const supplierNames = options?.suppliers.map(({ name }) => name) ?? [];
  if (retainedSupplier?.current() && retainedSupplier.name === supplier && !supplierNames.includes(supplier))
    supplierNames.unshift(supplier);
  const canFind = Boolean(currency && supplierNames.includes(supplier) && delivery.supplier_delivery_note);
  const canCreate = canFind && options?.can_create === true && eligibleItem &&
    warehouses.some(({ name }) => name === warehouse) &&
    Number.isFinite(Number(qty)) && Number(qty) > 0 && Number.isFinite(Number(rate)) && Number(rate) > 0;

  const canCheckSuppliers = Boolean(currency && options && !optionError && optionsCurrent.current?.() &&
    !busy && !draftUnknown && !receipt);
  const supplierCreation = canCheckSuppliers ? options?.supplier_creation : null;
  const canAddSupplier = Boolean(supplierCreation && !supplierDenied && !supplierFollowUp);
  const typedSupplier = matchSupplier(supplierName);
  const matches = supplierResults?.suppliers ?? (typedSupplier && supplierMode === "add"
    ? options?.suppliers.filter(({ name }) => matchSupplier(name).startsWith(typedSupplier)) ?? [] : []);
  const exactMatch = matches.find(({ name }) => matchSupplier(name) === typedSupplier);
  const suggestions = (exactMatch ? [exactMatch, ...matches.filter((match) => match !== exactMatch)] : matches)
    .slice(0, MAX_SUPPLIER_MATCHES);
  const canSaveSupplier = Boolean(canAddSupplier && typedSupplier && !exactMatch &&
    supplierCreation?.supplier_types.includes(supplierType));

  function chooseSupplier(name: string, outcome: "created" | "existing") {
    setSupplier(name);
    setRetainedSupplier({ name, current: captureClinicRequestContext() });
    setSupplierFeedback(outcome);
    if (supplierMode !== "find") setSupplierFollowUp(undefined);
    supplierFocus.current = "select";
    setSupplierMode(undefined);
    setSupplierResults(undefined);
  }

  async function runSupplier(action: "save" | "check" | "search") {
    if (supplierWork.current || inFlight.current || !canCheckSuppliers || !optionsCurrent.current?.() ||
        (action === "save" ? !canSaveSupplier : action === "check" ? !supplierFollowUp : !typedSupplier)) return;
    const contextCurrent = captureClinicRequestContext();
    const controller = new AbortController();
    supplierWork.current = controller;
    supplierFocus.current = "input";
    setSupplierBusy(true);
    const current = () => !controller.signal.aborted && contextCurrent();
    let followUp = supplierFollowUp;
    try {
      setSupplierResults(undefined);
      if (action === "search") {
        const query = supplierName.trim();
        const exact = /[%_\\]/.test(query);
        const searched = await searchReceiptSuppliers(query, exact, controller.signal);
        if (current()) {
          setSupplierResults(!exact || exactSupplier(searched, query) ? searched : { suppliers: [], has_more: false });
          if (supplierFeedback === "searchFailed") setSupplierFeedback(undefined);
        }
        return;
      }
      if (action === "save") {
        attemptedSupplier.current = supplierName.trim();
        setSupplierFeedback(undefined);
        setSupplierFollowUp("unknown");
        try {
          followUp = await createReceiptSupplier(supplierName.trim(), supplierType, controller.signal);
        } catch (error) {
          if (current()) {
            const kind = error instanceof ReceiptRequestError ? error.kind : undefined;
            if (kind === "denied" || kind === "rejected") {
              if (kind === "denied") setSupplierDenied(true);
              setSupplierFollowUp(undefined);
              setSupplierFeedback(kind);
            } else {
              setSupplierMode("check");
              setSupplierFeedback("unknown");
            }
          }
          return;
        }
        if (!current()) return;
        setSupplierMode("check");
        setSupplierFollowUp(followUp);
      }
      const confirmed = followUp === "unknown" ? undefined : followUp;
      const expected = confirmed?.supplier.name ?? attemptedSupplier.current;
      const next = await searchReceiptSuppliers(expected, true, controller.signal);
      if (!current()) return;
      if (!exactSupplier(next, expected)) {
        setSupplierFeedback("notListed");
      } else if (!confirmed) {
        setSupplierResults(next);
        setSupplierFeedback("unknown");
      } else chooseSupplier(expected, confirmed.status);
    } catch {
      if (current()) setSupplierFeedback(action === "search" ? "searchFailed" : "refreshFailed");
    } finally {
      if (supplierWork.current === controller) {
        supplierWork.current = undefined;
        if (!life.current?.signal.aborted) setSupplierBusy(false);
      }
    }
  }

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
        setStockVerified(true); // Successful create checks that there are no stock ledger entries.
        setPostBlocked(hasPendingPost(result) ? "unknown" : undefined);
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
          const verified = await matchesPendingDraft(key, marker, result, signal);
          if (signal.aborted) return;
          if (!verified || localStorage.getItem(key) !== marker) { setFeedback("draftUnknown"); return; }
        }
        if (!result) { setFeedback("notFound"); return; }
        if (result.currency !== currency) {
          setFeedback("unavailable");
          return;
        }
        if (marker !== null) clear(key);
        setPostBlocked(result.docstatus === 0 && hasPendingPost(result) ? "unknown" : undefined);
        setStockVerified(false); // Exact-reference status does not verify an empty ledger for a draft.
        setDraftUnknown(false);
        setReceipt(result);
      } catch { if (!signal.aborted) setFeedback("unavailable"); }
    });
  }

  function post() {
    if (!receipt || receipt.docstatus !== 0 || !receipt.can_submit || postBlocked ||
        directReview?.canPost === false || directDraftGuard !== "clear") return;
    void run(async (signal) => {
      const key = guardKey("post", receipt.name);
      const unknown = () => { setPostBlocked("unknown"); setFeedback("postUnknown"); };
      try {
        if (localStorage.getItem(draftKey(receipt)) !== null) { setDirectDraftGuard("blocked"); return; }
      } catch {
        setDirectDraftGuard("blocked");
        setFeedback("storage");
        return;
      }
      if (!begin(key, unknown)) return;
      setPosting(true);
      try {
        const result = await postReceipt(receipt);
        clear(key);
        if (!signal.aborted) setReceipt(result);
      } catch (error) {
        if (signal.aborted) return;
        setPostBlocked("rejected");
        writeFailure(error, key, unknown);
      } finally {
        if (!signal.aborted) setPosting(false);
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

  function checkDraft() {
    if (!receipt || receipt.docstatus !== 0) return;
    void run(async (signal) => {
      const confirmed = await confirmDirectDraft(receipt, signal);
      if (signal.aborted) return;
      setDirectDraftGuard(confirmed ? "clear" : "blocked");
      if (!confirmed) setFeedback("draftUnknown");
      if (hasPendingPost(receipt)) setPostBlocked("unknown");
    });
  }

  const notice = feedback && <p ref={feedbackRef} tabIndex={-1} role="alert" className="pc-error">
    {directReview && feedback === "draftUnknown" ? t("receiptList.draftUnconfirmed") : label(feedback)}
  </p>;
  if (receipt) {
    const posted = receipt.docstatus === 1;
    const unchanged = !posted && stockVerified && !posting && !postBlocked;
    const disposition = t(posted ? "receiptList.postedReview" :
      posting ? "receiptList.posting" : postBlocked === "unknown" ? "receiptList.postUnconfirmed" :
        unchanged ? "receiptList.draftReview" : directReview?.canPost === false ? "receiptList.draftReadOnly" :
          "receiptList.draftUnverified");
    const facts = [
      ["receiptDraft.item", directReview?.itemIdentity ?? receipt.item_code],
      ["receiptDraft.warehouse", receipt.warehouse], ["receiptDraft.quantity", `${receipt.qty} ${receipt.stock_uom}`],
      ["receiptList.unitCost", `${receipt.currency} ${receipt.rate}`],
      ["receiptList.total", `${receipt.currency} ${receipt.grand_total}`],
    ] as const;
    const metadata: Array<[string, ReactNode]> = [
      ["receiptDraft.receiptId", receipt.name], ["receiptDraft.supplier", receipt.supplier],
      ["receiptDraft.reference", receipt.supplier_delivery_note], ["receiptDraft.company", receipt.company],
      ["receiptDraft.net", `${receipt.currency} ${receipt.net_total}`],
      ...(directReview ? [["receiptList.postingDate", directReview.postingDate ?? t("receiptList.hidden")] as [string, ReactNode]] : []),
    ];
    return <section className="pc-card receipt-review" aria-label={label(posted ? "posted" : "review")}>
      <div className="pc-card__body pc-stack">
        <h2 ref={heading} tabIndex={-1} aria-live="polite">{disposition}</h2>
        {unchanged && !directReview && <p className="pc-note">{label("noStock")}</p>}
        <dl className="receipt-draft-facts receipt-review-facts">
          {facts.map(([key, value]) => <div key={key}><dt>{t(key)}</dt><dd><bdi>{value}</bdi></dd></div>)}
        </dl>
        <dl className="receipt-draft-facts receipt-review-meta">
          {metadata.map(([key, value]) => <div key={key}><dt>{t(key)}</dt><dd><bdi>{value}</bdi></dd></div>)}
        </dl>
        {notice}
        {directReview?.explanation ? <p className="pc-note">{directReview.explanation}</p> :
          !posted && !receipt.can_submit && <p className="pc-note">{label("cannotPost")}</p>}
        {!posted && directDraftGuard === "checking" && <p role="status" className="pc-note">{t("receiptList.checkingDraft")}</p>}
        {!posted && directDraftGuard === "blocked" && feedback !== "draftUnknown" && <p role="status" className="pc-note">
          {t("receiptList.draftUnconfirmed")}
        </p>}
        {!posted && postBlocked === "unknown" && !feedback && <p role="status" className="pc-note">{label("postUnknown")}</p>}
        {posted ? !directReview && <div className="pc-row" key="done"><Button onClick={() => {
          setReceipt(undefined); setPostBlocked(undefined); setDirectDraftGuard("clear"); setReference(""); setQty(""); setRate("");
        }}>{label("another")}</Button></div> : <div className="pc-row" key="review-actions">
          {directDraftGuard === "blocked" && <Button key="draft-check" disabled={busy} onClick={checkDraft}>{t("receiptList.checkDraft")}</Button>}
          {postBlocked === "unknown" && <Button key="post-check" disabled={busy} onClick={check}>{label("check")}</Button>}
          {!postBlocked && directDraftGuard === "clear" && directReview?.canPost !== false && receipt.can_submit &&
            <Button key="post" variant="primary" disabled={busy} onClick={post}>{label("post")}</Button>}
        </div>}
      </div>
    </section>;
  }

  function select(key: string, value: string, names: string[], onChange: (value: string) => void) {
    return <label className="pc-field">
      <span className="pc-field__label">{label(key)}</span>
      <select form={receiptFormId} ref={key === "supplier" ? supplierSelect : undefined}
        disabled={key === "supplier" && supplierBusy}
        aria-label={label(key)} value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">{label("choose")}</option>
        {[...new Set(names)].map((name) => <option key={name} value={name}>{name}</option>)}
      </select>
    </label>;
  }

  return <Card className="receipt-entry" title={label("title")}>
    <div className="receipt-entry__content">
      <p className="pc-note receipt-entry__scope">{label("scope")}</p>
      <div className="receipt-entry__item-context">
        {itemEntry}
        {options && (item?.has_batch_no ? <p role="status" className="pc-note">{label("batch")}</p> :
          item && currency && !eligibleItem && <p role="status" className="pc-note">{label("itemUnavailable")}</p>)}
      </div>
      {!options ? optionError ? <><p role="status">{label(optionError)}</p>
        {optionError === "unavailable" && <div><Button onClick={() => {
          setOptionError(undefined); setRevision((value) => value + 1);
        }}>{t("action.retry")}</Button></div>}</> : <p role="status">{t("common.loading")}</p> : <>
        {(!options.can_create || !options.companies.length ||
          (currency && ((!supplierNames.length && !options.suppliers_has_more) || !warehouses.length))) &&
          <p role="status" className="pc-note">{label("cannotCreate")}</p>}
        {options.companies.length > 0 && <div className="receipt-entry__form">
          <form id={receiptFormId} hidden onSubmit={(event) => {
            event.preventDefault();
            if (!supplierWork.current) save();
          }} />
          <fieldset className="receipt-entry__group" disabled={busy || draftUnknown}>
            <legend>{label("delivery")}</legend>
            <div className="receipt-draft-fields">
              {select("company", company, options.companies.map(({ name }) => name), (value) => {
                if (value === company) return;
                supplierWork.current?.abort();
                supplierWork.current = undefined;
                supplierFocus.current = undefined;
                setSupplierBusy(false);
                setSupplierMode(undefined);
                setSupplierResults(undefined);
                setRetainedSupplier(undefined);
                setSupplierDenied(false);
                setSupplierFeedback(supplierFollowUp ? "unknown" : undefined);
                if (supplierFollowUp) setSupplierFollowUp("unknown");
                setCompany(value); setSupplier(""); setWarehouse(""); setRate(""); setFeedback(undefined);
                if (value) setOptions((current) => current && {
                  ...current, can_create: false, suppliers: [], warehouses: [], items: [], supplier_creation: null,
                });
              })}
              {select("supplier", supplier, supplierNames, (name) => {
                setSupplier(name);
                setRetainedSupplier(undefined);
              })}
              <div className="receipt-entry__supplier-tools">
                {!supplierMode && canCheckSuppliers && <>
                  {options.suppliers_has_more && <p className="pc-note">{supplierLabel("initialLimited")}</p>}
                  <div className="pc-row">
                    <button ref={supplierFind} type="button" className="pc-button pc-button--ghost" onClick={() => {
                      setSupplierName("");
                      setSupplierResults(undefined);
                      supplierFocus.current = "input";
                      setSupplierMode("find");
                    }}>{supplierLabel("find")}</button>
                    {(canAddSupplier || supplierFollowUp) &&
                      <button ref={supplierTrigger} type="button" className="pc-button pc-button--ghost" onClick={() => {
                        setSupplierName(supplierFollowUp ? attemptedSupplier.current : "");
                        setSupplierResults(undefined);
                        if (!supplierFollowUp) {
                          setSupplierType(supplierCreation?.default_supplier_type ?? "");
                          setSupplierFeedback(undefined);
                        } else if (supplierFollowUp === "unknown") setSupplierFeedback("unknown");
                        supplierFocus.current = "input";
                        setSupplierMode(supplierFollowUp ? "check" : "add");
                      }}>{supplierFollowUp ? supplierLabel("check") : supplierLabel("add")}</button>}
                  </div>
                </>}
                {supplierMode && <form className="receipt-entry__supplier" aria-label={supplierLabel(supplierMode)}
                  onSubmit={(event) => {
                    event.preventDefault();
                    void runSupplier(supplierMode === "check" ? "check" : "search");
                  }}>
                  <label className="pc-field">
                    <span className="pc-field__label">{supplierLabel(supplierMode === "add" ? "name" : "id")}</span>
                    <input ref={supplierInput} maxLength={140} value={supplierName} disabled={supplierBusy} readOnly={supplierMode === "check"}
                      aria-describedby={[
                        supplierMode !== "check" && `${receiptFormId}-supplier-search-hint`,
                        supplierFeedback && !supplierBusy && `${receiptFormId}-supplier-feedback`,
                      ].filter(Boolean).join(" ") || undefined}
                      onChange={(event) => {
                        setSupplierName(event.target.value);
                        setSupplierResults(undefined);
                      }} />
                  </label>
                  {supplierMode !== "check" && <div className="pc-stack">
                    <p className="pc-note" id={`${receiptFormId}-supplier-search-hint`}>{supplierLabel("searchHint")}</p>
                    <div><Button type="submit" disabled={!canCheckSuppliers || supplierBusy || !typedSupplier}>{supplierLabel("search")}</Button></div>
                  </div>}
                  {matches.length > 0 && <div className="receipt-entry__supplier-matches">
                    <p className="pc-note">{supplierLabel("matches")}</p>
                    <ul className="receipt-item-results" aria-label={supplierLabel("matches")}>
                      {suggestions.map(({ name }) => <li key={name}>
                        <Button disabled={!canCheckSuppliers || supplierBusy} onClick={() => {
                          if (optionsCurrent.current?.()) chooseSupplier(name, "existing");
                        }}><bdi>{name}</bdi></Button>
                      </li>)}
                    </ul>
                  </div>}
                  {(supplierResults?.has_more || matches.length > MAX_SUPPLIER_MATCHES) &&
                    <p role="status" className="pc-note">{supplierLabel("narrow")}</p>}
                  {supplierMode === "add" && supplierCreation && !supplierFollowUp && <label className="pc-field">
                    <span className="pc-field__label">{supplierLabel("type")}</span>
                    <select value={supplierType} onChange={(event) => setSupplierType(event.target.value)}>
                      {supplierCreation.supplier_types.map((type) => <option key={type} value={type}>
                        {type === "Company" || type === "Individual" ? supplierLabel(type) : type}
                      </option>)}
                    </select>
                  </label>}
                  {supplierBusy ? <p role="status" className="pc-note">{supplierLabel("working")}</p> :
                    supplierFeedback && <p role="status" id={`${receiptFormId}-supplier-feedback`} className="pc-note">{supplierLabel(supplierFeedback)}</p>}
                  {supplierMode !== "check" && supplierResults && matches.length === 0 && !supplierResults.has_more &&
                    <p role="status" className="pc-note">{supplierLabel("noMatches")}</p>}
                  <div className="pc-row">
                    {supplierMode === "check" && <Button type="submit" disabled={!canCheckSuppliers || supplierBusy}>{supplierLabel("refresh")}</Button>}
                    {supplierMode === "add" && canAddSupplier && <Button disabled={!canSaveSupplier || supplierBusy}
                      onClick={() => { void runSupplier("save"); }}>{supplierLabel("save")}</Button>}
                    <Button variant="ghost" disabled={supplierBusy} onClick={() => {
                      supplierFocus.current = supplierMode === "find" ? "find" : "trigger";
                      setSupplierMode(undefined);
                      setSupplierResults(undefined);
                    }}>{t("action.cancel")}</Button>
                  </div>
                </form>}
                {!supplierMode && supplierFeedback && <p role="status" className="pc-note">{supplierLabel(supplierFeedback)}</p>}
              </div>
              <label className="pc-field"><span className="pc-field__label">{label("reference")}</span>
                <input form={receiptFormId} value={reference} maxLength={140} onChange={(event) => setReference(event.target.value)} /></label>
            </div>
          </fieldset>
          {item && eligibleItem && options.can_create && <fieldset className="receipt-entry__group" disabled={busy || draftUnknown}>
            <legend>{label("stockLine")}</legend>
            <div className="receipt-draft-fields receipt-draft-fields--stock">
              {select("warehouse", warehouse, warehouses.map(({ name }) => name), setWarehouse)}
              <label className="pc-field"><span className="pc-field__label">{label("qty", { unit: item.stock_uom })}</span>
                <input form={receiptFormId} type="number" step="any" min="0" value={qty} onChange={(event) => setQty(event.target.value)} /></label>
              <label className="pc-field"><span className="pc-field__label">{label("rate", { unit: item.stock_uom, currency: currency ?? "" })}</span>
                <input form={receiptFormId} type="number" step="any" min="0" value={rate} onChange={(event) => setRate(event.target.value)} /></label>
            </div>
          </fieldset>}
          <div className="receipt-entry__actions">
            {notice}
            {draftUnknown && feedback !== "draftUnknown" && <p className="pc-note">{label("draftUnknown")}</p>}
            <div className="pc-row">
              {!draftUnknown && item && eligibleItem && options.can_create &&
                <Button form={receiptFormId} type="submit" variant="primary" disabled={!canCreate || busy || supplierBusy}>{label("save")}</Button>}
              <Button variant={draftUnknown ? "primary" : "secondary"} disabled={busy || !canFind || supplierBusy} onClick={find}>{label("find")}</Button>
            </div>
          </div>
        </div>}
      </>}
    </div>
  </Card>;
}

import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSession } from "../../app/SessionProvider";
import { Button, Card } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import { type InventoryRows } from "../../transport/native/inventory-read";
import type { ManualPoReceiptPreview } from "../../transport/native/po-receipts";
import {
  createReceiptDraft, createReceiptSupplier, type Delivery, type DraftInput, postReceipt, type ReceiptOptions,
  readReceiptOptions, readReceiptStatus, ReceiptRequestError, sameDelivery, searchReceiptSuppliers, type SupplierConfirmation,
} from "../../transport/native/receipt-draft";
import {
  isLotReceipt, type LotDraftInput, type LotPoSource, type LotReceipt, postReceiptLotDraft, readReceiptLotOptions, readReceiptLotStatus,
  type ReceiptRecord, sameReceiptRecord, saveReceiptLotDraft, standaloneLotReceipt,
} from "../../transport/native/receipt-lots";
import { canSaveReceiptLots, type LotWorkingCopy, NativeReceiptLots, type ReceiptLotChoice } from "./NativeReceiptLots";
import { ReceiptBatchCreate, ReceiptBatchDetails } from "./NativeReceiptLotMaster";
import { type ReceiptBatchCreationPolicy, readReceiptBatchPolicy } from "../../transport/native/receipt-batch-master";
import {
  type ReceiptActor, clearOwnedReceiptDraftGuard, existingReceiptDraftGuard, ownsReceiptDraftGuard,
  receiptActor, receiptDraftGuardKeys, receiptIntentHash, receiptPostGuardKey, withReceiptDraftLock,
} from "./receipt-write-intent";

type Feedback = "unavailable" | "denied" | "rejected" | "conflict" | "lotStale" | "draftUnknown" | "postUnknown" |
  "notFound" | "storage" | "overReceiptAllowance";
type SupplierFeedback = "created" | "existing" | "unknown" | "refreshFailed" | "searchFailed" | "notListed" | "denied" | "rejected";
type SupplierResults = Awaited<ReturnType<typeof searchReceiptSuppliers>>;
const matchSupplier = (value: string) => value.trim().normalize("NFC").toLowerCase();
const SUPPLIER_PAGE_SIZE = 25;

function exactSupplier(result: SupplierResults, expected: string) {
  return !result.has_more && result.suppliers.length === 1 && result.suppliers[0]?.name === expected;
}

function draftKey(delivery: Delivery) {
  const keys = receiptDraftGuardKeys(delivery);
  return existingReceiptDraftGuard(keys) ?? keys[0];
}
async function draftFingerprint(intent: DraftInput & { currency: string; lots?: LotDraftInput["lots"];
  purchase_order?: string | null; purchase_order_item?: string | null }, editName?: string) {
  // Canonical wire values in fixed order. Store only the hash, never the form values.
  const values = [
    intent.company, intent.supplier, intent.supplier_delivery_note, intent.item_code, intent.stock_uom,
    intent.warehouse, intent.currency, intent.qty, intent.rate,
    ...(intent.purchase_order ? [intent.purchase_order, intent.purchase_order_item] : []),
    ...(intent.lots ? [editName ?? null,
      intent.lots.map(({ batch_no, qty }) => [batch_no, qty] as const)
        .sort(([first], [second]) => first < second ? -1 : first > second ? 1 : 0)] : []),
  ];
  const prefix = intent.lots ? editName ? "lot-edit-v1" : "lot-intent-v1" : "intent-v1";
  return `${prefix}:${await receiptIntentHash(values)}`;
}

async function postLotFingerprint(receipt: LotReceipt, actor: ReceiptActor) {
  const intent = await draftFingerprint(receipt, receipt.name);
  const expiries = receipt.lots.map(({ batch_no, expiry_date }) => [batch_no, expiry_date] as const)
    .sort(([first], [second]) => first < second ? -1 : first > second ? 1 : 0);
  return `lot-post-v1:${await postLotScope(receipt.name, actor)}:${await receiptIntentHash([actor, receipt.name, receipt.posting_date, intent,
    receipt.purchase_order, receipt.purchase_order_item, receipt.net_total, receipt.grand_total, expiries])}`;
}

function postLotScope(name: string, actor: ReceiptActor) {
  return receiptIntentHash([actor, name]);
}

const postConflictPrefix = "lot-post-409-v1:";
function clear(key: string) {
  try { localStorage.removeItem(key); } catch { /* Leave conservative marker. */ }
}

const draftFingerprintPattern = /^(?:intent-v1|lot-intent-v1|lot-edit-v1):[0-9a-f]{64}$/;
const wrappedDraftPattern = /^legacy-draft-v2:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}:([0-9a-f]{64}):((?:intent-v1|lot-intent-v1|lot-edit-v1):[0-9a-f]{64})$/;

async function recoverableFingerprint(marker: string | null, actor: ReceiptActor | undefined) {
  if (!marker) return undefined;
  if (draftFingerprintPattern.test(marker)) return marker;
  const match = wrappedDraftPattern.exec(marker);
  if (match && actor && match[1] === await receiptIntentHash(actor)) return match[2];
}

async function clearRecoveredDraft(key: string, marker: string | null, result: ReceiptRecord | null,
  actor: ReceiptActor | undefined, current: () => boolean) {
  if (!result || !marker) return false;
  const fingerprint = await recoverableFingerprint(marker, actor);
  if (!fingerprint || await draftFingerprint(result, fingerprint.startsWith("lot-edit-v1:") ? result.name : undefined)
      !== fingerprint || !current()) return false;
  const keys = receiptDraftGuardKeys(result);
  let cleared = false;
  await withReceiptDraftLock(keys[0], true, async (locked) => {
    if (current() && (locked || fingerprint === marker)) cleared = clearOwnedReceiptDraftGuard(keys, key, marker);
  });
  return cleared;
}

async function confirmDirectDraft(receipt: ReceiptRecord, signal: AbortSignal, actor: ReceiptActor | undefined) {
  const { company, supplier, supplier_delivery_note } = receipt;
  const delivery = { company, supplier, supplier_delivery_note };
  const contextCurrent = captureClinicRequestContext();
  const current = () => !signal.aborted && contextCurrent();
  try {
    const key = draftKey(delivery);
    const marker = localStorage.getItem(key);
    if (marker === null) return current();
    const result = isLotReceipt(receipt) ? await readReceiptLotStatus({ name: receipt.name }, signal) : await readReceiptStatus(delivery, signal);
    if (!result || !sameReceiptRecord(result, receipt) || result.docstatus !== receipt.docstatus ||
        result.version !== receipt.version) return false;
    const cleared = await clearRecoveredDraft(key, marker, result, actor, current);
    return cleared && current();
  } catch { return false; }
}

function hasPendingPost(receipt: ReceiptRecord) {
  try { return localStorage.getItem(receiptPostGuardKey(receipt.name)) !== null; }
  catch { return true; }
}

type DirectReview = {
  receipt: ReceiptRecord; canPost: boolean; stockVerified: boolean; explanation?: string; postingDate: ReactNode;
  itemIdentity?: ReactNode; onReload?: () => void; postedInvoiceDraft?: ReactNode; readOnly?: true;
};
type Props = {
  item?: InventoryRows["items"]; lockItem: (locked: boolean) => void; showReview: (reviewing: boolean) => void;
  itemEntry?: ReactNode;
  directReview?: never; poPreview?: never; initialReference?: never;
} | {
  directReview: DirectReview; item?: never; lockItem?: never; showReview?: never; itemEntry?: never;
  poPreview?: never; initialReference?: never;
} | {
  poPreview: ManualPoReceiptPreview; initialReference: string; lockItem: (locked: boolean) => void;
  directReview?: never; item?: never; showReview?: never; itemEntry?: never;
};

function lotPoSource(receipt: LotReceipt | ManualPoReceiptPreview): LotPoSource | undefined {
  const { purchase_order, purchase_order_item, po_modified } = receipt;
  return purchase_order && purchase_order_item && po_modified ? { purchase_order, purchase_order_item, po_modified } : undefined;
}

function sameLotSource(first: LotReceipt, second: LotReceipt) {
  return first.purchase_order === second.purchase_order && first.purchase_order_item === second.purchase_order_item;
}

function lotCopy(receipt: LotReceipt): LotWorkingCopy {
  return { received: receipt.qty, rows: receipt.lots.map((row, index) => ({
    key: index + 1, lot: row.batch_no, qty: String(row.qty), expiry: row.expiry_date,
  })) };
}

function split(value: LotWorkingCopy) {
  return value.rows.map((row) => ({ batch_no: row.lot, qty: Number(row.qty) }));
}

function receiptDate(date: string) {
  return <time dateTime={date}>{date.split("-").reverse().join("/")}</time>;
}

function lotMaster(item: string, unit: string, actor: ReceiptActor) {
  return {
    readPolicy: async (signal: AbortSignal): Promise<ReceiptBatchCreationPolicy | undefined> => {
      const current = captureClinicRequestContext();
      const value = await readReceiptBatchPolicy(item, signal);
      if (!current() || !value.has_batch_no || !value.can_create || value.naming !== "manual" ||
          value.has_expiry_date == null || value.shelf_life_in_days == null) return undefined;
      return { showExpiry: Boolean(value.has_expiry_date), expiryRequired: Boolean(value.has_expiry_date) && value.shelf_life_in_days === 0,
        showManufacture: value.shelf_life_in_days !== 0, current };
    },
    create: (policy: ReceiptBatchCreationPolicy, choose: (lot: ReceiptLotChoice) => boolean, close: () => void) =>
      <ReceiptBatchCreate item={item} unit={unit} actor={actor} policy={policy} onCreated={choose} onClose={close} />,
    details: (choice: ReceiptLotChoice, close: () => void) =>
      <ReceiptBatchDetails item={item} lot={choice.lot} actor={actor} onClose={close} />,
  };
}

function reviewGuardRequired(review: DirectReview | undefined) {
  return review?.receipt.docstatus === 0 && (review.canPost || (isLotReceipt(review.receipt) && review.receipt.can_save));
}

export function NativeReceiptDraft({ item, lockItem, showReview, itemEntry, directReview, poPreview, initialReference }: Props) {
  const { t } = useTranslation();
  const { session } = useSession();
  const actor = receiptActor(session);
  const lotWriteAllowed = !!actor;
  const label = (key: string, values?: Record<string, string>) => t(`receiptDraft.${key}`, values);
  const supplierLabel = (key: string) => t(`receiptSupplier.${key}`);
  const receiptFormId = useId();
  const [company, setCompany] = useState("");
  const [supplier, setSupplier] = useState("");
  const [reference, setReference] = useState(initialReference ?? "");
  const [warehouse, setWarehouse] = useState("");
  const [qty, setQty] = useState(poPreview ? String(poPreview.qty) : "");
  const [rate, setRate] = useState("");
  const [options, setOptions] = useState<ReceiptOptions>();
  const enableNewLots = options?.can_assign_receipt_lots === true;
  const [optionError, setOptionError] = useState<"denied" | "unavailable">();
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<Feedback>();
  const [draftUnknown, setDraftUnknown] = useState(false);
  const [postBlocked, setPostBlocked] = useState<"unknown" | "rejected" | undefined>(() =>
    directReview && (directReview.receipt.docstatus === 0 || isLotReceipt(directReview.receipt)) &&
      hasPendingPost(directReview.receipt) ? "unknown" : undefined);
  const [posting, setPosting] = useState(false);
  const [reviewingPost, setReviewingPost] = useState(false);
  const [reviewingLots, setReviewingLots] = useState(false);
  const [postRecovery, setPostRecovery] = useState<{ draft: LotReceipt; marker: string; current: () => boolean }>();
  const [stockVerified, setStockVerified] = useState(directReview?.stockVerified ?? false);
  const [receipt, setReceipt] = useState<ReceiptRecord | undefined>(directReview?.receipt);
  const [lots, setLots] = useState<LotWorkingCopy["rows"]>([]);
  const [lotDiscovery, setLotDiscovery] = useState<LotReceipt>();
  const [lotOptions, setLotOptions] = useState<{ item: string; unit: string; current: () => boolean } | "loading" | "unavailable">();
  const [lotEdit, setLotEdit] = useState<LotWorkingCopy>();
  const [lotStale, setLotStale] = useState(false);
  const [lotPicking, setLotPicking] = useState(false);
  const [directDraftGuard, setDirectDraftGuard] = useState<"checking" | "blocked" | "clear">(
    reviewGuardRequired(directReview) ? "checking" : "clear");
  const inFlight = useRef(false);
  const life = useRef<AbortController>();
  const heading = useRef<HTMLHeadingElement>(null);
  const lotDraftHeading = useRef<HTMLHeadingElement>(null);
  const feedbackRef = useRef<HTMLParagraphElement>(null);
  const [supplierMode, setSupplierMode] = useState<"find" | "add" | "check">();
  const [supplierPage, setSupplierPage] = useState<{ results: SupplierResults; offset: number }>();
  const [foundSupplierDuplicate, setFoundSupplierDuplicate] = useState(false);
  const [retainedSupplier, setRetainedSupplier] = useState<{ name: string; current: () => boolean }>();
  const [supplierName, setSupplierName] = useState("");
  const [supplierType, setSupplierType] = useState("");
  const [supplierFeedback, setSupplierFeedback] = useState<SupplierFeedback>();
  const [supplierDenied, setSupplierDenied] = useState(false);
  const [supplierFollowUp, setSupplierFollowUp] = useState<SupplierConfirmation | "unknown">();
  const [supplierBusy, setSupplierBusy] = useState<"search" | "save" | "check">();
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
    if (directReview || poPreview) return;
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
  }, [company, revision, directReview, poPreview]);
  useEffect(() => {
    if (!directReview || !reviewGuardRequired(directReview)) return;
    const controller = new AbortController();
    void confirmDirectDraft(directReview.receipt, controller.signal, actor).then((confirmed) => {
      if (!controller.signal.aborted) setDirectDraftGuard(confirmed ? "clear" : "blocked");
    });
    return () => controller.abort();
  }, [directReview]);
  useEffect(() => { if (receipt) heading.current?.focus(); }, [receipt?.name, receipt?.docstatus]); // focus only on step changes
  useEffect(() => { lotDraftHeading.current?.focus(); }, [reviewingLots]);
  useEffect(() => { if (feedback) feedbackRef.current?.focus(); }, [feedback]);
  useEffect(() => {
    if (!poPreview) { setQty(""); setRate(""); setWarehouse(""); setLots([]); setLotDiscovery(undefined); }
  }, [item?.item_code, poPreview]);
  useEffect(() => {
    if (!enableNewLots || !lotWriteAllowed || item?.has_batch_no !== 1 || !options?.can_create || !optionsCurrent.current?.()) {
      setLotOptions(undefined);
      return;
    }
    const controller = new AbortController();
    const current = captureClinicRequestContext();
    setLotOptions("loading");
    void readReceiptLotOptions(item.item_code, item.stock_uom, "", controller.signal).then(() => {
      if (!controller.signal.aborted && current()) setLotOptions({ item: item.item_code, unit: item.stock_uom, current });
    }).catch(() => { if (!controller.signal.aborted) setLotOptions("unavailable"); });
    return () => controller.abort();
  }, [enableNewLots, lotWriteAllowed, item, options]);
  const lockEntry = busy || (poPreview
    ? (!receipt && draftUnknown) || postBlocked === "unknown" || directDraftGuard === "blocked"
    : draftUnknown || Boolean(receipt));
  useEffect(() => { lockItem?.(lockEntry); }, [lockEntry, lockItem]);
  useEffect(() => { showReview?.(Boolean(receipt)); }, [receipt, showReview]);
  useEffect(() => {
    if (supplierBusy) return;
    if (supplierFocus.current === "input") supplierInput.current?.focus();
    if (supplierFocus.current === "trigger") (supplierTrigger.current ?? supplierSelect.current)?.focus();
    if (supplierFocus.current === "find") (supplierFind.current ?? supplierSelect.current)?.focus();
    if (supplierFocus.current === "select") supplierSelect.current?.focus();
    supplierFocus.current = undefined;
  }, [supplierMode, supplierBusy]);

  const currency = poPreview?.currency ?? options?.companies.find(({ name }) => name === company)?.currency;
  const warehouses = options?.warehouses.filter((entry) => entry.company === company) ?? [];
  const eligibleItem = item && item.has_batch_no === 0 &&
    options?.items.some(({ name, stock_uom }) => name === item.item_code && stock_uom === item.stock_uom);
  const eligibleLot = enableNewLots && lotWriteAllowed && item?.has_batch_no === 1 && typeof lotOptions === "object" &&
    lotOptions.item === item.item_code && lotOptions.unit === item.stock_uom && lotOptions.current();
  const newLotCopy = { received: Number(qty), rows: lots };
  const delivery = {
    company: poPreview?.company ?? company, supplier: poPreview?.supplier ?? supplier,
    supplier_delivery_note: reference.trim(),
  };
  const poSource = poPreview && lotPoSource(poPreview);
  const supplierNames = options?.suppliers.map(({ name }) => name) ?? [];
  if (retainedSupplier?.current() && retainedSupplier.name === supplier && !supplierNames.includes(supplier))
    supplierNames.unshift(supplier);
  const canFind = Boolean(currency && delivery.supplier_delivery_note &&
    (poPreview ? Array.from(delivery.supplier_delivery_note).every((char) =>
      char.charCodeAt(0) >= 32 && char.charCodeAt(0) !== 127) : supplierNames.includes(supplier)));
  const validPoQuantity = !!poPreview && Number.isFinite(newLotCopy.received) &&
    newLotCopy.received > 0;
  const canCreate = poPreview ? !!(poSource && canFind && lotWriteAllowed && !lotStale && !lotPicking &&
    validPoQuantity && canSaveReceiptLots(newLotCopy, 1)) :
    canFind && options?.can_create === true && optionsCurrent.current?.() &&
    (eligibleItem || (eligibleLot && !lotPicking && !lotDiscovery && canSaveReceiptLots(newLotCopy, 1))) &&
    warehouses.some(({ name }) => name === warehouse) &&
    Number.isFinite(Number(qty)) && Number(qty) > 0 && Number.isFinite(Number(rate)) && Number(rate) > 0;

  const canCheckSuppliers = Boolean(currency && options && !optionError && optionsCurrent.current?.() &&
    !busy && !draftUnknown && !receipt);
  const supplierCreation = canCheckSuppliers ? options?.supplier_creation : null;
  const canAddSupplier = Boolean(supplierCreation && !supplierDenied && !supplierFollowUp);
  const typedSupplier = matchSupplier(supplierName);
  const initialMatches = typedSupplier && supplierMode === "add"
    ? options?.suppliers.filter(({ name }) => matchSupplier(name).startsWith(typedSupplier)) ?? [] : [];
  const matches = supplierPage?.results.suppliers ?? initialMatches;
  const exactMatch = matches.find(({ name }) => matchSupplier(name) === typedSupplier);
  const suggestions = exactMatch && !supplierPage ? [exactMatch, ...matches.filter((match) => match !== exactMatch)] : matches;
  const canSaveSupplier = Boolean(canAddSupplier && typedSupplier && !foundSupplierDuplicate && !exactMatch &&
    !initialMatches.some(({ name }) => matchSupplier(name) === typedSupplier) &&
    supplierCreation?.supplier_types.includes(supplierType));

  function chooseSupplier(name: string, outcome: "created" | "existing") {
    setSupplier(name);
    setLotDiscovery(undefined);
    setRetainedSupplier({ name, current: captureClinicRequestContext() });
    setSupplierFeedback(outcome);
    if (supplierMode !== "find") setSupplierFollowUp(undefined);
    supplierFocus.current = "select";
    setSupplierMode(undefined);
    resetSupplierSearch();
  }

  function resetSupplierSearch() {
    if (supplierBusy === "search") {
      supplierWork.current?.abort();
      supplierWork.current = undefined;
      supplierFocus.current = undefined;
      setSupplierBusy(undefined);
    }
    setSupplierPage(undefined);
    setFoundSupplierDuplicate(false);
  }

  async function runSupplier(action: "save" | "check" | "search", offset?: number) {
    if (supplierWork.current || inFlight.current || !canCheckSuppliers || !optionsCurrent.current?.() ||
        (action === "save" ? !canSaveSupplier : action === "check" ? !supplierFollowUp : !typedSupplier)) return;
    const contextCurrent = captureClinicRequestContext();
    const controller = new AbortController();
    supplierWork.current = controller;
    supplierFocus.current = "input";
    setSupplierBusy(action);
    const current = () => supplierWork.current === controller && !controller.signal.aborted && contextCurrent();
    let followUp = supplierFollowUp;
    try {
      if (offset === undefined) setSupplierPage(undefined);
      if (action === "search") {
        const query = supplierName.trim();
        const searched = await searchReceiptSuppliers(query, false, controller.signal, offset ?? 0);
        if (current()) {
          setSupplierPage({ results: searched, offset: offset ?? 0 });
          if (searched.suppliers.some(({ name }) => matchSupplier(name) === typedSupplier)) setFoundSupplierDuplicate(true);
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
        setSupplierPage({ results: next, offset: 0 });
        setSupplierFeedback("unknown");
      } else chooseSupplier(expected, confirmed.status);
    } catch {
      if (current()) setSupplierFeedback(action === "search" ? "searchFailed" : "refreshFailed");
    } finally {
      if (supplierWork.current === controller) {
        supplierWork.current = undefined;
        if (!life.current?.signal.aborted) setSupplierBusy(undefined);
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
      setFeedback(error.reason === "OVER_RECEIPT_ALLOWANCE" && receipt && isLotReceipt(receipt) && lotPoSource(receipt)
        ? "overReceiptAllowance" : error.kind);
    } else onUnknown();
  }

  async function guardedDraftWrite(delivery: Delivery, fingerprintFor: () => Promise<string>,
    current: () => boolean, unknown: () => void,
    write: (fingerprint: string, release: () => boolean) => Promise<void>) {
    const keys = receiptDraftGuardKeys(delivery);
    const primary = keys[0];
    let claimed = false;
    try {
      const fingerprint = await fingerprintFor();
      if (!current()) return;
      const acquired = await withReceiptDraftLock(primary, true, async (locked) => {
        if (!current()) return;
        if (locked && !actor) { setFeedback("storage"); return; }
        const marker = locked
          ? `legacy-draft-v2:${crypto.randomUUID()}:${await receiptIntentHash(actor)}:${fingerprint}`
          : fingerprint;
        if (!current()) return;
        if (existingReceiptDraftGuard(keys)) { unknown(); return; }
        localStorage.setItem(primary, marker);
        claimed = true;
        if (!current()) return;
        if (!ownsReceiptDraftGuard(keys, primary, marker)) { unknown(); return; }
        await write(fingerprint, () => current() && clearOwnedReceiptDraftGuard(keys, primary, marker));
      });
      if (!acquired && current()) unknown();
    } catch {
      if (current()) {
        if (claimed) unknown();
        else setFeedback("storage");
      }
    }
  }

  function draftWriteFailure(error: unknown, release: () => boolean, unknown: () => void, edit = false) {
    if (!(error instanceof ReceiptRequestError) || error.kind === "unavailable" || !release()) {
      unknown();
    } else if ((edit || poPreview) && error.kind === "conflict") {
      setLotStale(true);
      setFeedback(error.conflictCode === "STALE_VERSION" ? "lotStale" : "conflict");
    } else if ((poPreview || (receipt && isLotReceipt(receipt) && lotPoSource(receipt))) && error.kind === "denied") {
      setLotStale(true);
      setFeedback("denied");
    } else setFeedback(error.kind);
  }

  function save() {
    const itemCode = poPreview?.item_code ?? item?.item_code;
    const stockUnit = poPreview?.uom ?? item?.stock_uom;
    if (!canCreate || !currency || !itemCode || !stockUnit || draftUnknown || receipt ||
        (poPreview ? !reviewingLots || !poSource : !optionsCurrent.current?.())) return;
    void run(async (signal) => {
      const contextCurrent = captureClinicRequestContext();
      const current = () => !signal.aborted && contextCurrent() && (!!poPreview || optionsCurrent.current?.() === true);
      const unknown = () => { setDraftUnknown(true); setFeedback("draftUnknown"); };
      const common = { ...delivery, item_code: itemCode, stock_uom: stockUnit,
        warehouse: poPreview?.warehouse ?? warehouse, qty: newLotCopy.received, rate: poPreview?.rate ?? Number(rate) };
      const lotFields = { ...common, lots: split(newLotCopy) };
      const lotInput: LotDraftInput | undefined = poSource ? { ...lotFields, ...poSource } : eligibleLot ? lotFields : undefined;
      const input = lotInput ?? common;
      await guardedDraftWrite(delivery, () => draftFingerprint({ ...input, currency }), current, unknown,
        async (fingerprint, release) => {
          try {
            const result = lotInput ? await saveReceiptLotDraft(lotInput, currency) : await createReceiptDraft(common, currency);
            if (!current()) return;
            const persisted = await draftFingerprint(result);
            if (!current()) return;
            if (persisted !== fingerprint || !release()) { unknown(); return; }
            setStockVerified(true); // Successful create checks that there are no stock ledger entries.
            setPostBlocked(hasPendingPost(result) ? "unknown" : undefined);
            setReceipt(result);
          } catch (error) { if (current()) draftWriteFailure(error, release, unknown); }
        });
    });
  }

  function find() {
    if (!canFind || !currency) return;
    void run(async (signal) => {
      const contextCurrent = captureClinicRequestContext();
      const current = () => !signal.aborted && contextCurrent();
      setLotDiscovery(undefined);
      try {
        const key = draftKey(delivery);
        const marker = localStorage.getItem(key);
        const fingerprint = await recoverableFingerprint(marker, actor);
        if (!current()) return;
        if (poPreview && poSource) {
          const result = await readReceiptLotStatus({ ...delivery, ...poSource }, signal);
          if (!current()) return;
          if (draftUnknown || marker !== null) {
            setDraftUnknown(true);
            const verified = await clearRecoveredDraft(key, marker, result, actor, current);
            if (!current()) return;
            if (!verified) { setFeedback("draftUnknown"); return; }
          }
          if (!result) { setFeedback("notFound"); return; }
          setDraftUnknown(false);
          setStockVerified(false);
          setReceipt(result);
          return;
        }
        const lotMarker = fingerprint?.startsWith("lot-intent-v1:") || fingerprint?.startsWith("lot-edit-v1:");
        const result = lotMarker || (marker === null && eligibleLot)
          ? await readReceiptLotStatus(delivery, signal) : await readReceiptStatus(delivery, signal);
        if (!current()) return;
        if (result && isLotReceipt(result)) {
          if (!standaloneLotReceipt(result) || result.currency !== currency) { setFeedback("unavailable"); return; }
          // A delivery key can identify an existing receipt, but cannot prove
          // which request created it or grant write authority in this review.
          setLotDiscovery(result);
          return;
        }
        if (draftUnknown || marker !== null) {
          setDraftUnknown(true);
          const verified = result?.currency === currency && await clearRecoveredDraft(key, marker, result, actor, current);
          if (!current()) return;
          if (!verified) { setFeedback("draftUnknown"); return; }
        }
        if (!result) { setFeedback("notFound"); return; }
        if (result.currency !== currency) {
          setFeedback("unavailable");
          return;
        }
        setPostBlocked(result.docstatus === 0 && hasPendingPost(result) ? "unknown" : undefined);
        setStockVerified(false); // Exact-reference status does not verify an empty ledger for a draft.
        setDraftUnknown(false);
        setReceipt(result);
      } catch { if (current()) setFeedback(poPreview && draftUnknown ? "draftUnknown" : "unavailable"); }
    });
  }

  function openDiscoveredLot() {
    if (!lotDiscovery || !actor || !sameDelivery(lotDiscovery, delivery)) return;
    void run(async (signal) => {
      const currentContext = captureClinicRequestContext();
      try {
        const result = await readReceiptLotStatus({ name: lotDiscovery.name }, signal);
        if (signal.aborted || !currentContext()) return;
        if (!result || !standaloneLotReceipt(result) || !sameDelivery(result, lotDiscovery) || result.currency !== lotDiscovery.currency) {
          setFeedback("unavailable"); return;
        }
        const key = draftKey(result);
        const marker = localStorage.getItem(key);
        if (marker) await clearRecoveredDraft(key, marker, result, actor, () => !signal.aborted && currentContext());
        if (signal.aborted || !currentContext()) return;
        const blocked = existingReceiptDraftGuard(receiptDraftGuardKeys(result)) !== undefined;
        setDirectDraftGuard(blocked ? "blocked" : "clear");
        setFeedback(blocked ? "draftUnknown" : undefined);
        setPostBlocked(hasPendingPost(result) ? "unknown" : undefined);
        setStockVerified(false);
        setLotDiscovery(undefined); setDraftUnknown(false); setReceipt(result);
      } catch { if (!signal.aborted) setFeedback("unavailable"); }
    });
  }

  function post() {
    if (!receipt || receipt.docstatus !== 0 || !receipt.can_submit || postBlocked || lotEdit || lotStale ||
        (isLotReceipt(receipt) ? !lotWriteAllowed : directReview?.canPost === false) || directDraftGuard !== "clear") return;
    void run(async (signal) => {
      setReviewingPost(false);
      const key = receiptPostGuardKey(receipt.name);
      const unknown = () => { setPostBlocked("unknown"); setFeedback("postUnknown"); };
      const currentContext = captureClinicRequestContext();
      let marker = "1";
      if (isLotReceipt(receipt)) {
        if (!actor) return;
        try { marker = await postLotFingerprint(receipt, actor); }
        catch { if (!signal.aborted) setFeedback("storage"); return; }
      }
      if (signal.aborted || !currentContext()) return;
      try {
        if (localStorage.getItem(draftKey(receipt)) !== null) { setDirectDraftGuard("blocked"); return; }
      } catch {
        setDirectDraftGuard("blocked");
        setFeedback("storage");
        return;
      }
      if (!begin(key, unknown, marker)) return;
      setPosting(true);
      try {
        const result = isLotReceipt(receipt) ? await postReceiptLotDraft(receipt) : await postReceipt(receipt);
        if (isLotReceipt(receipt) && (signal.aborted || !currentContext())) return;
        if (isLotReceipt(receipt) && localStorage.getItem(key) !== marker) { unknown(); return; }
        clear(key);
        if (!signal.aborted) setReceipt(result);
      } catch (error) {
        if (signal.aborted) return;
        if (isLotReceipt(receipt) && error instanceof ReceiptRequestError && error.kind === "conflict") {
          // Even STALE_VERSION can mean this receipt was already posted.
          // Keep the original snapshot guard and only recover through a read.
          if (error.conflictCode && currentContext()) {
            try {
              if (localStorage.getItem(key) === marker)
                localStorage.setItem(key, marker.replace("lot-post-v1:", postConflictPrefix));
            } catch { /* A failed marker update remains conservatively unconfirmed. */ }
          }
          unknown();
          return;
        }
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
      setPostRecovery(undefined);
      try {
        const key = receiptPostGuardKey(receipt.name);
        const marker = isLotReceipt(receipt) ? localStorage.getItem(key) : null;
        const currentContext = captureClinicRequestContext();
        const result = isLotReceipt(receipt) ? await readReceiptLotStatus({ name: receipt.name }, signal)
          : await readReceiptStatus({ name: receipt.name }, signal);
        if (signal.aborted || !currentContext()) return;
        if (!directReview?.readOnly && result && isLotReceipt(result) && isLotReceipt(receipt) && actor && result.docstatus === 0 &&
            sameLotSource(receipt, result) &&
            (result.can_save || result.can_submit) && marker &&
            /^lot-post-409-v1:[a-f0-9]{64}:[a-f0-9]{64}$/.test(marker) &&
            marker.startsWith(`${postConflictPrefix}${await postLotScope(result.name, actor)}:`)) {
          if (!signal.aborted && currentContext() && localStorage.getItem(key) === marker)
            setPostRecovery({ draft: result, marker, current: currentContext });
          return;
        }
        const matches = result?.docstatus === 1 && (isLotReceipt(receipt) ?
          isLotReceipt(result) && actor && marker &&
            await postLotFingerprint(result, actor) === marker.replace(postConflictPrefix, "lot-post-v1:") &&
            localStorage.getItem(key) === marker :
          sameReceiptRecord(result, receipt));
        if (signal.aborted || !currentContext()) return;
        if (!matches || !result) {
          setFeedback("postUnknown");
          return;
        }
        clear(key);
        if (isLotReceipt(receipt) && localStorage.getItem(key) !== null) {
          setFeedback("postUnknown"); return;
        }
        setReceipt(result);
        setPostBlocked(undefined);
        if (isLotReceipt(receipt)) directReview?.onReload?.();
      } catch { if (!signal.aborted) setFeedback("postUnknown"); }
    });
  }

  function reviewAfterPostConflict() {
    if (!receipt || !postRecovery?.current() || !actor || postBlocked !== "unknown" || busy) return;
    try {
      const key = receiptPostGuardKey(receipt.name);
      if (localStorage.getItem(key) !== postRecovery.marker) { setPostRecovery(undefined); return; }
      clear(key);
      if (localStorage.getItem(key) !== null) { setFeedback("storage"); return; }
      setReceipt(postRecovery.draft); setPostRecovery(undefined);
      setPostBlocked(undefined); setStockVerified(false); setFeedback(undefined);
      heading.current?.focus();
    } catch { setFeedback("storage"); }
  }

  function checkDraft() {
    if (!receipt || receipt.docstatus !== 0) return;
    void run(async (signal) => {
      if (isLotReceipt(receipt)) {
        const contextCurrent = captureClinicRequestContext();
        const stillCurrent = () => !signal.aborted && contextCurrent();
        try {
          const key = draftKey(receipt);
          const marker = localStorage.getItem(key);
          const current = await readReceiptLotStatus({ name: receipt.name }, signal);
          if (!stillCurrent()) return;
          const keys = receiptDraftGuardKeys(receipt);
          if (!current || !sameLotSource(current, receipt) || !sameDelivery(current, receipt) ||
              current.item_code !== receipt.item_code || current.stock_uom !== receipt.stock_uom ||
              !(marker === null ? existingReceiptDraftGuard(keys) === undefined
                : await clearRecoveredDraft(key, marker, current, actor, stillCurrent))) {
            if (stillCurrent()) setFeedback("draftUnknown");
            return;
          }
          if (!stillCurrent()) return;
          if (existingReceiptDraftGuard(keys)) { setFeedback("draftUnknown"); return; }
          setReceipt(current); setLotEdit(undefined); setLotStale(false); setStockVerified(false);
          setDirectDraftGuard("clear");
          setPostBlocked(hasPendingPost(current) ? "unknown" : undefined);
        } catch { if (stillCurrent()) setFeedback("draftUnknown"); }
        return;
      }
      const confirmed = await confirmDirectDraft(receipt, signal, actor);
      if (signal.aborted) return;
      setDirectDraftGuard(confirmed ? "clear" : "blocked");
      if (!confirmed) setFeedback("draftUnknown");
      if (hasPendingPost(receipt)) setPostBlocked("unknown");
    });
  }

  function saveLotEdit() {
    if (!receipt || !isLotReceipt(receipt) || !lotWriteAllowed || !lotEdit || lotPicking || !receipt.can_save || receipt.docstatus !== 0 ||
        postBlocked || lotStale || directDraftGuard !== "clear" || !canSaveReceiptLots(lotEdit, 1)) return;
    void run(async (signal) => {
      const contextCurrent = captureClinicRequestContext();
      const current = () => !signal.aborted && contextCurrent();
      const { company, supplier, supplier_delivery_note, item_code, stock_uom, warehouse, rate, currency } = receipt;
      const common = { company, supplier, supplier_delivery_note, item_code, stock_uom,
        warehouse, rate, qty: lotEdit.received, lots: split(lotEdit) };
      const source = lotPoSource(receipt);
      const input: LotDraftInput = source ? { ...common, ...source } : common;
      const unknown = () => { setDirectDraftGuard("blocked"); setFeedback("draftUnknown"); };
      if (hasPendingPost(receipt)) { setPostBlocked("unknown"); return; }
      await guardedDraftWrite(receipt, () => draftFingerprint({ ...input, currency }, receipt.name), current, unknown,
        async (fingerprint, release) => {
          if (hasPendingPost(receipt)) {
            if (release()) setPostBlocked("unknown");
            else unknown();
            return;
          }
          try {
            const result = await saveReceiptLotDraft(input, currency, receipt);
            if (!current()) return;
            const persisted = await draftFingerprint(result, receipt.name);
            if (!current()) return;
            if (persisted !== fingerprint || !release()) { unknown(); return; }
            setReceipt(result); setStockVerified(true); setLotEdit(undefined);
            setPostBlocked(hasPendingPost(result) ? "unknown" : undefined);
            heading.current?.focus();
          } catch (error) { if (current()) draftWriteFailure(error, release, unknown, true); }
        });
    });
  }

  function searchLots(itemCode: string, unit: string) {
    return async (query: string, signal: AbortSignal) => {
      const result = await readReceiptLotOptions(itemCode, unit, query, signal);
      let choices = result.lots;
      let uncertain = result.may_have_more === true;
      // The bounded search may stop behind unreadable candidates. A full ID
      // can be looked up directly without walking or exposing those candidates.
      if (query && !choices.some(({ name }) => name === query)) {
        try {
          const exact = await readReceiptLotOptions(itemCode, unit, query, signal, true);
          choices = [...exact.lots, ...choices];
          uncertain ||= exact.may_have_more === true;
        } catch (error) {
          if (signal.aborted) throw error;
          uncertain = true;
        }
      }
      return { choices: choices.map(({ name, expiry_date }) => ({ lot: name, expiry: expiry_date })),
        hasMore: result.has_more, mayHaveMore: uncertain };
    };
  }

  const notice = feedback && <p ref={feedbackRef} tabIndex={-1} role="alert" className="pc-error">
    {feedback === "overReceiptAllowance" ? t("poReceiptReview.problem.overReceiptAllowance") :
      feedback === "rejected" && postBlocked === "rejected" && receipt && isLotReceipt(receipt) && lotPoSource(receipt)
      ? t("poReceiptReview.problem.submit") :
      feedback === "lotStale" ? t(poPreview && !receipt ? "poReceiptReview.manualStale" : "receiptLots.stale") :
      directReview && feedback === "draftUnknown" ? t("receiptList.draftUnconfirmed") : label(feedback)}
  </p>;
  if (receipt) {
    const displayed = postRecovery?.draft ?? receipt;
    const posted = displayed.docstatus === 1;
    const lotReceipt = isLotReceipt(displayed) ? displayed : undefined;
    const linked = lotReceipt && lotPoSource(lotReceipt);
    const canEditLots = lotWriteAllowed && lotReceipt?.can_save && !posted && !postBlocked && !lotStale && directDraftGuard === "clear";
    const changedLots = lotReceipt && lotEdit && (lotEdit.received !== lotReceipt.qty ||
      lotEdit.rows.length !== lotReceipt.lots.length || lotEdit.rows.some((row) =>
        !lotReceipt.lots.some((saved) => saved.batch_no === row.lot && saved.qty === Number(row.qty))));
    const unchanged = !posted && stockVerified && !posting && !postBlocked;
    const correctiveEdit = linked && lotReceipt.can_save && !lotReceipt.can_submit;
    const readOnlyDraft = linked && !lotReceipt.can_save && !lotReceipt.can_submit;
    const disposition = t(posted ? "receiptList.postedReview" : postRecovery ? "receiptList.draftReadOnly" :
      posting ? "receiptList.posting" : postBlocked === "unknown" ? "receiptList.postUnconfirmed" :
         readOnlyDraft ? "receiptList.draftReadOnly" : correctiveEdit ? "receiptList.draftEditable" :
         unchanged ? "receiptList.draftReview" : !linked && directReview?.canPost === false ? "receiptList.draftReadOnly" :
         "receiptList.draftUnverified");
    const facts = [
      ["receiptDraft.item", (!postRecovery && directReview?.receipt.item_code === displayed.item_code
        ? directReview.itemIdentity : undefined) ?? displayed.item_code],
      ["receiptDraft.warehouse", displayed.warehouse], ["receiptDraft.quantity", `${displayed.qty} ${displayed.stock_uom}`],
      ["receiptList.unitCost", `${displayed.currency} ${displayed.rate}`],
      ["receiptList.total", `${displayed.currency} ${displayed.grand_total}`],
    ] as const;
    const metadata: Array<[string, ReactNode]> = [
      ["receiptDraft.receiptId", displayed.name], ["receiptDraft.supplier", displayed.supplier],
      ["receiptDraft.reference", displayed.supplier_delivery_note], ["receiptDraft.company", displayed.company],
      ["receiptDraft.net", `${displayed.currency} ${displayed.net_total}`],
      ...(linked ? [
        ["purchaseActions.order", linked.purchase_order],
        ["poReceiptReview.lineField", linked.purchase_order_item],
      ] as Array<[string, ReactNode]> : []),
      ...(lotReceipt
        ? [["receiptList.postingDate", receiptDate(lotReceipt.posting_date)] as [string, ReactNode]]
        : directReview ? [["receiptList.postingDate", directReview.postingDate ?? t("receiptList.hidden")] as [string, ReactNode]] : []),
    ];
    const inline = poPreview || directReview?.readOnly;
    return <section className={inline ? "receipt-review" : "pc-card receipt-review"} aria-label={label(posted ? "posted" : "review")}>
      <div className={inline ? "pc-stack" : "pc-card__body pc-stack"}>
        <h2 ref={heading} tabIndex={-1} aria-live="polite">{disposition}</h2>
        {unchanged && !directReview && <p className="pc-note">{label("noStock")}</p>}
        <dl className="receipt-draft-facts receipt-review-facts">
          {facts.map(([key, value]) => <div key={key}><dt>{t(key)}</dt><dd><bdi>{value}</bdi></dd></div>)}
        </dl>
        <dl className="receipt-draft-facts receipt-review-meta">
          {metadata.map(([key, value]) => <div key={key}><dt>{t(key)}</dt><dd><bdi>{value}</bdi></dd></div>)}
        </dl>
        {lotReceipt && <NativeReceiptLots key={`${lotReceipt.version}-${lotEdit ? "edit" : "saved"}`}
          value={lotEdit ?? lotCopy(lotReceipt)} onChange={setLotEdit}
          stockUnit={lotReceipt.stock_uom} receiveUnit={lotReceipt.stock_uom} factor={1}
          search={searchLots(lotReceipt.item_code, lotReceipt.stock_uom)}
          master={canEditLots && actor ? lotMaster(lotReceipt.item_code, lotReceipt.stock_uom, actor) : undefined}
          onPicking={setLotPicking} readOnly={!lotEdit || posted} disabled={busy || !canEditLots} />}
        {lotEdit && canEditLots && <div className="pc-row">
          <Button variant="primary" disabled={busy || lotPicking || !changedLots || !canSaveReceiptLots(lotEdit, 1)}
            onClick={saveLotEdit}>{t("receiptLots.save")}</Button>
          <Button variant="ghost" disabled={busy} onClick={() => {
            setLotEdit(undefined); setFeedback(undefined); heading.current?.focus();
          }}>{t("action.cancel")}</Button>
        </div>}
        {notice}
        {directReview?.explanation ? <p className="pc-note">{directReview.explanation}</p> :
          !posted && !receipt.can_submit && <p className="pc-note">
            {correctiveEdit ? t("receiptList.editLotsCannotPost") : label("cannotPost")}
          </p>}
        {!posted && directDraftGuard === "checking" && <p role="status" className="pc-note">{t("receiptList.checkingDraft")}</p>}
        {!posted && directDraftGuard === "blocked" && feedback !== "draftUnknown" && <p role="status" className="pc-note">
          {t("receiptList.draftUnconfirmed")}
        </p>}
        {!posted && postBlocked === "unknown" && !feedback && <p role="status" className="pc-note">
          {postRecovery ? t("receiptLots.currentDraftFound") : label("postUnknown")}</p>}
        {posted && postBlocked === "unknown" && !feedback &&
          <p role="status" className="pc-note">{t("receiptLots.postedUnconfirmed")}</p>}
        {posted && postBlocked === "unknown" && <div className="pc-row">
          <Button disabled={busy} onClick={check}>{label("check")}</Button></div>}
        {reviewingPost && linked && <>
          <p className="pc-note">{t("poReceiptReview.quantityCheckedAtPosting")}</p>
          <p role="status" className="pc-note">{t("poReceiptReview.manualPostWarning")}</p>
        </>}
        {posted ? !poPreview && !directReview && postBlocked !== "unknown" && <div className="pc-row" key="done"><Button onClick={() => {
          setReceipt(undefined); setPostBlocked(undefined); setDirectDraftGuard("clear"); setReference(""); setQty(""); setRate("");
          setLots([]); setLotEdit(undefined); setLotStale(false);
        }}>{label("another")}</Button></div> : <div className="pc-row" key="review-actions">
          {lotStale && <Button disabled={busy} onClick={directReview?.onReload ?? checkDraft}>{t("receiptLots.refresh")}</Button>}
          {directDraftGuard === "blocked" && <Button key="draft-check" disabled={busy} onClick={checkDraft}>{t("receiptList.checkDraft")}</Button>}
          {postBlocked === "unknown" && (postRecovery
            ? <Button key="post-review" disabled={busy} onClick={reviewAfterPostConflict}>{t("receiptLots.reviewCurrentDraft")}</Button>
            : <Button key="post-check" disabled={busy} onClick={check}>{label("check")}</Button>)}
          {lotReceipt && canEditLots && !lotEdit && !reviewingPost && <Button disabled={busy} onClick={() => {
            setLotEdit(lotCopy(lotReceipt)); setFeedback(undefined);
          }}>{t("receiptLots.edit")}</Button>}
          {!postBlocked && !lotEdit && !lotStale && directDraftGuard === "clear" &&
            (lotReceipt ? lotWriteAllowed : directReview?.canPost !== false) && receipt.can_submit &&
            (linked ? reviewingPost ? <>
              <Button variant="secondary" disabled={busy} onClick={() => setReviewingPost(false)}>
                {t("poReceiptReview.backToDraft")}
              </Button>
              <Button key="post" variant="primary" disabled={busy} onClick={post}>{t("poReceiptReview.confirmPost")}</Button>
            </> : <Button key="review-post" variant="primary" disabled={busy}
              onClick={() => setReviewingPost(true)}>{t("poReceiptReview.reviewPosting")}</Button> :
              <Button key="post" variant="primary" disabled={busy} onClick={post}>{label("post")}</Button>)}
        </div>}
        {posted && !postBlocked && directReview?.postedInvoiceDraft}
      </div>
    </section>;
  }

  if (poPreview) {
    const readOnly = reviewingLots || draftUnknown || lotStale;
    return <section className="pc-stack" aria-label={t("poReceiptReview.manualLots")}>
      <h3 ref={lotDraftHeading} tabIndex={-1}>{t(reviewingLots ? "poReceiptReview.draftReview" : "poReceiptReview.manualLots")}</h3>
      <dl className="receipt-draft-facts receipt-review-facts">
        <div><dt>{t("receiptDraft.item")}</dt><dd><bdi>{poPreview.item_code}</bdi></dd></div>
        <div><dt>{t("receiptDraft.warehouse")}</dt><dd><bdi>{poPreview.warehouse}</bdi></dd></div>
        <div><dt>{t("poReceiptReview.availableQuantity")}</dt><dd><bdi>{poPreview.qty} {poPreview.uom}</bdi></dd></div>
        <div><dt>{t("receiptList.unitCost")}</dt><dd><bdi>{poPreview.currency} {poPreview.rate}</bdi></dd></div>
      </dl>
      <div className="admin-write-fields">
        <label className="admin-write-field">{t("poReceiptReview.deliveryNote")}
          <input value={reference} maxLength={140} readOnly={readOnly} disabled={busy}
            onChange={(event) => { setReference(event.target.value); setFeedback(undefined); }} />
        </label>
        <label className="admin-write-field">{t("poReceiptReview.receivedQuantity")}
          <input type="number" step="any" min={0} value={qty} readOnly={readOnly} disabled={busy}
            aria-invalid={!validPoQuantity} aria-describedby={`${receiptFormId}-po-qty`}
            onChange={(event) => setQty(event.target.value)} />
        </label>
        <p id={`${receiptFormId}-po-qty`} className={validPoQuantity ? "pc-note" : "pc-error"}>
          {t("poReceiptReview.positiveQuantity")} {t("poReceiptReview.quantityCheckedAtPosting")}
        </p>
      </div>
      <NativeReceiptLots value={newLotCopy} onChange={(next) => {
        setLots(next.rows);
        if (next.received !== newLotCopy.received) setQty(String(next.received));
      }} stockUnit={poPreview.uom} receiveUnit={poPreview.uom} factor={1} search={searchLots(poPreview.item_code, poPreview.uom)}
        master={actor ? lotMaster(poPreview.item_code, poPreview.uom, actor) : undefined} onPicking={setLotPicking}
        readOnly={readOnly} disabled={busy || !lotWriteAllowed || !validPoQuantity} />
      {notice}
      {busy ? <p role="status" className="pc-note">{t("purchaseActions.working")}</p> :
        !draftUnknown && <p className="pc-note">{t("poReceiptReview.notSaved")}</p>}
      <div className="pc-row">
        {!draftUnknown && !lotStale && (reviewingLots ? <>
          <Button variant="secondary" disabled={busy} onClick={() => setReviewingLots(false)}>{t("poReceiptReview.editDraft")}</Button>
          <Button variant="primary" disabled={busy || !canCreate} onClick={save}>{t("poReceiptReview.saveDraft")}</Button>
        </> : <Button variant="primary" disabled={busy || !canCreate}
          onClick={() => { setFeedback(undefined); setReviewingLots(true); }}>{t("poReceiptReview.reviewDraft")}</Button>)}
        <Button variant={draftUnknown ? "primary" : "secondary"} disabled={busy || !canFind} onClick={find}>{label("find")}</Button>
      </div>
    </section>;
  }

  function select(key: string, value: string, names: string[], onChange: (value: string) => void) {
    return <label className="pc-field">
      <span className="pc-field__label">{label(key)}</span>
      <select form={receiptFormId} ref={key === "supplier" ? supplierSelect : undefined}
        disabled={key === "supplier" && Boolean(supplierBusy)}
        aria-label={label(key)} value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">{label("choose")}</option>
        {[...new Set(names)].map((name) => <option key={name} value={name}>{name}</option>)}
      </select>
    </label>;
  }

  return <Card className="receipt-entry" title={label("title")}>
    <div className="receipt-entry__content">
      <p className="pc-note receipt-entry__scope">{enableNewLots ? t("receiptLots.entryScope") : label("scope")}</p>
      <div className="receipt-entry__item-context">
        {itemEntry}
        {options && (item?.has_batch_no ? (!eligibleLot && <p role="status" className="pc-note">
          {lotOptions === "loading" ? t("common.loading") : enableNewLots ? t("receiptLots.unavailable") : label("batch")}
        </p>) :
          item && currency && !eligibleItem && <p role="status" className="pc-note">{label("itemUnavailable")}</p>)}
      </div>
      {!options ? optionError ? <><p role="status">{label(optionError)}</p>
        {optionError === "unavailable" && <div><Button onClick={() => {
          setOptionError(undefined); setRevision((value) => value + 1);
        }}>{t("action.retry")}</Button></div>}</> : <p role="status">{t("common.loading")}</p> : <>
        {(!options.can_create || !options.companies.length || (currency && !warehouses.length)) &&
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
                setSupplierBusy(undefined);
                setSupplierMode(undefined);
                resetSupplierSearch();
                setRetainedSupplier(undefined);
                setSupplierDenied(false);
                setSupplierFeedback(supplierFollowUp ? "unknown" : undefined);
                if (supplierFollowUp) setSupplierFollowUp("unknown");
                setCompany(value); setSupplier(""); setWarehouse(""); setRate(""); setFeedback(undefined);
                if (item?.has_batch_no === 1) { setQty(""); setReference(""); }
                setLots([]); setLotDiscovery(undefined); setLotOptions(undefined); setLotPicking(false);
                if (value) setOptions((current) => current && {
                  ...current, can_create: false, suppliers: [], warehouses: [], items: [], supplier_creation: null,
                });
              })}
              {select("supplier", supplier, supplierNames, (name) => {
                setLotDiscovery(undefined);
                setSupplier(name);
                setRetainedSupplier(undefined);
              })}
              <div className="receipt-entry__supplier-tools">
                {!supplierMode && canCheckSuppliers && <>
                  {options.suppliers_has_more && <p className="pc-note">{supplierLabel("initialLimited")}</p>}
                  <div className="pc-row">
                    <button ref={supplierFind} type="button" className="pc-button pc-button--ghost" onClick={() => {
                      setSupplierName("");
                      resetSupplierSearch();
                      supplierFocus.current = "input";
                      setSupplierMode("find");
                    }}>{supplierLabel("find")}</button>
                    {(canAddSupplier || supplierFollowUp) &&
                      <button ref={supplierTrigger} type="button" className="pc-button pc-button--ghost" onClick={() => {
                        setSupplierName(supplierFollowUp ? attemptedSupplier.current : "");
                        resetSupplierSearch();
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
                    <span className="pc-field__label">{supplierLabel(supplierMode === "find" ? "nameOrId" : supplierMode === "add" ? "name" : "id")}</span>
                    <input ref={supplierInput} maxLength={140} value={supplierName}
                      disabled={Boolean(supplierBusy && supplierBusy !== "search")} readOnly={supplierMode === "check"}
                      aria-describedby={[
                        supplierMode !== "check" && `${receiptFormId}-supplier-search-hint`,
                        supplierFeedback && !supplierBusy && `${receiptFormId}-supplier-feedback`,
                      ].filter(Boolean).join(" ") || undefined}
                      onChange={(event) => {
                        setSupplierName(event.target.value);
                        resetSupplierSearch();
                        if (supplierFeedback === "searchFailed") setSupplierFeedback(undefined);
                      }} />
                  </label>
                  {supplierMode !== "check" && <div className="pc-stack">
                    <p className="pc-note" id={`${receiptFormId}-supplier-search-hint`}>{supplierLabel("searchHint")}</p>
                    <div><Button type="submit" disabled={!canCheckSuppliers || Boolean(supplierBusy) || !typedSupplier}>{supplierLabel("search")}</Button></div>
                  </div>}
                  {canCheckSuppliers && matches.length > 0 && <div className="receipt-entry__supplier-matches">
                    <p className="pc-note">{supplierLabel("matches")}</p>
                    <ul className="receipt-item-results" aria-label={supplierLabel("matches")}>
                      {suggestions.map(({ name, supplier_name }: { name: string; supplier_name?: string | null }) => <li key={name}>
                        <Button disabled={Boolean(supplierBusy)} onClick={() => {
                          if (optionsCurrent.current?.()) chooseSupplier(name, "existing");
                        }}><span>{supplier_name?.trim() && supplier_name.trim() !== name && <><bdi>{supplier_name.trim()}</bdi>{" — "}</>}
                          <bdi>{name}</bdi></span></Button>
                      </li>)}
                    </ul>
                  </div>}
                  {canCheckSuppliers && supplierMode !== "check" && supplierPage &&
                    (supplierPage.offset > 0 || supplierPage.results.has_more) && <div className="pc-row">
                      <Button data-testid="supplier-search-prev" disabled={Boolean(supplierBusy) || supplierPage.offset === 0}
                        onClick={() => { void runSupplier("search", supplierPage.offset - SUPPLIER_PAGE_SIZE); }}>{supplierLabel("previousPage")}</Button>
                      <span role="status" className="pc-note">{t("receiptSupplier.page", { page: supplierPage.offset / SUPPLIER_PAGE_SIZE + 1 })}</span>
                      <Button data-testid="supplier-search-next" disabled={Boolean(supplierBusy) || !supplierPage.results.has_more}
                        onClick={() => { void runSupplier("search", supplierPage.offset + SUPPLIER_PAGE_SIZE); }}>{supplierLabel("nextPage")}</Button>
                    </div>}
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
                  {canCheckSuppliers && supplierMode !== "check" && supplierPage && !supplierBusy && matches.length === 0 &&
                    <p role="status" className="pc-note">{supplierLabel("noMatches")}</p>}
                  <div className="pc-row">
                    {supplierMode === "check" && <Button type="submit" disabled={!canCheckSuppliers || Boolean(supplierBusy)}>{supplierLabel("refresh")}</Button>}
                    {supplierMode === "add" && canAddSupplier && <Button disabled={!canSaveSupplier || Boolean(supplierBusy)}
                      onClick={() => { void runSupplier("save"); }}>{supplierLabel("save")}</Button>}
                    <Button variant="ghost" disabled={Boolean(supplierBusy && supplierBusy !== "search")} onClick={() => {
                      resetSupplierSearch();
                      supplierFocus.current = supplierMode === "find" ? "find" : "trigger";
                      setSupplierMode(undefined);
                    }}>{t("action.cancel")}</Button>
                  </div>
                </form>}
                {!supplierMode && supplierFeedback && <p role="status" className="pc-note">{supplierLabel(supplierFeedback)}</p>}
              </div>
              <label className="pc-field"><span className="pc-field__label">{label("reference")}</span>
                <input form={receiptFormId} value={reference} maxLength={140} onChange={(event) => {
                  setReference(event.target.value); setLotDiscovery(undefined);
                }} /></label>
            </div>
          </fieldset>
          {item && (eligibleItem || eligibleLot) && options.can_create && <fieldset className="receipt-entry__group" disabled={busy || draftUnknown}>
            <legend>{label("stockLine")}</legend>
            <div className="receipt-draft-fields receipt-draft-fields--stock">
              {select("warehouse", warehouse, warehouses.map(({ name }) => name), setWarehouse)}
              <label className="pc-field"><span className="pc-field__label">{label("qty", { unit: item.stock_uom })}</span>
                <input form={receiptFormId} type="number" step="any" min="0" value={qty} onChange={(event) => setQty(event.target.value)} /></label>
              <label className="pc-field"><span className="pc-field__label">{label("rate", { unit: item.stock_uom, currency: currency ?? "" })}</span>
                <input form={receiptFormId} type="number" step="any" min="0" value={rate} onChange={(event) => setRate(event.target.value)} /></label>
            </div>
            {eligibleLot && <NativeReceiptLots key={`${company}:${item.item_code}`} value={newLotCopy} onChange={(next) => {
              setLots(next.rows);
              if (next.received !== newLotCopy.received) setQty(String(next.received));
            }} stockUnit={item.stock_uom} receiveUnit={item.stock_uom} factor={1} search={searchLots(item.item_code, item.stock_uom)}
              master={actor ? lotMaster(item.item_code, item.stock_uom, actor) : undefined} onPicking={setLotPicking}
              disabled={busy || draftUnknown || !newLotCopy.received} />}
          </fieldset>}
          <div className="receipt-entry__actions">
            {notice}
            {lotDiscovery && <div className="pc-stack">
              <p role="status">{t("receiptLots.discovered", { name: lotDiscovery.name })}</p>
              <p className="pc-note">{t("receiptList.postingDate")} · {receiptDate(lotDiscovery.posting_date)}</p>
              <div><Button disabled={busy} onClick={openDiscoveredLot}>{t("receiptLots.openDiscovered")}</Button></div>
            </div>}
            {draftUnknown && feedback !== "draftUnknown" && <p className="pc-note">{label("draftUnknown")}</p>}
            <div className="pc-row">
              {!draftUnknown && item && (eligibleItem || eligibleLot) && options.can_create &&
                <Button form={receiptFormId} type="submit" variant="primary" disabled={!canCreate || busy || Boolean(supplierBusy)}>{label("save")}</Button>}
              <Button variant={draftUnknown ? "primary" : "secondary"} disabled={busy || !canFind || Boolean(supplierBusy)} onClick={find}>{label("find")}</Button>
            </div>
          </div>
        </div>}
      </>}
    </div>
  </Card>;
}

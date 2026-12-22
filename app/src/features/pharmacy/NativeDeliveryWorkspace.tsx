import { type ComponentProps, useContext, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { UNSAFE_DataRouterContext, useBlocker } from "react-router-dom";
import { useSession } from "../../app/SessionProvider";
import { useDirtyBeforeUnload } from "../../app/useDirtyBeforeUnload";
import { Button } from "../../design/components";
import {
  createDeliveryDraft, type DeliveryDraftInput, type DeliveryEditInput, type DeliveryEditReview,
  type DeliveryKey, type DeliveryReview, type DeliverySubmitReview,
  deliveryDraftInput, matchesPostedDelivery, readDeliveryStatus, saveDeliveryDraft, submitDeliveryDraft,
} from "../../transport/native/delivery-receipts";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import { InventoryReadError, searchReceivableItems } from "../../transport/native/inventory-read";
import {
  readReceiptOptions, type ReceiptOptions, ReceiptRequestError, searchReceiptSuppliers,
} from "../../transport/native/receipt-draft";
import { readReceiptBatchPolicy } from "../../transport/native/receipt-batch-master";
import { readReceiptLotOptions } from "../../transport/native/receipt-lots";
import type { StockItemSnapshot } from "../../transport/native/stock-item-setup";
import {
  NativeDeliveryEntry, type NativeDeliveryHeader, type NativeDeliveryReview, type NativeDeliveryReviewActions,
  type NativeDeliverySnapshot,
} from "./NativeDeliveryEntry";
import type { NativeDeliveryItemRow } from "./NativeDeliveryItems";
import { NativeDeliveryLotEditor } from "./NativeDeliveryLotEditor";
import { NativeReceiptItems } from "./NativeReceiptItems";
import { ReceiptBatchCreate } from "./NativeReceiptLotMaster";
import type { NativeReceiptLots } from "./NativeReceiptLots";
import { NativeStockItemSetup, useStockItemSetupAuthority } from "./NativeStockItemSetup";
import {
  type ReceiptActor, clearOwnedReceiptDraftGuard, existingReceiptDraftGuard, ownsReceiptDraftGuard,
  receiptActor, receiptDraftGuardKeys, receiptIntentHash, receiptPostGuardKey, withReceiptDraftLock,
} from "./receipt-write-intent";

type Admission = { options: ReceiptOptions; actor: ReceiptActor; current: () => boolean };
type Feedback = "companyLocked" | "headerFirst" | "missing" | "protection" | "readFailed" | "rejected" | "storage" | "unknown";
type ReviewMode =
  | { kind: "edit"; snapshot: DeliveryEditReview }
  | { kind: "post"; snapshot: DeliverySubmitReview };
type ReviewWrite = { kind: "edit"; snapshot: DeliveryEditReview; input: DeliveryEditInput }
  | { kind: "post"; snapshot: DeliverySubmitReview };
type PendingReviewWrite = { attempt: ReviewWrite; marker: string };
const emptyHeader: NativeDeliveryHeader = { company: "", supplier: "", warehouse: "", deliveryReference: "" };
const validText = (value: string) => value.length > 0 && value.length <= 140 &&
  value === value.trim() && !/\p{C}/u.test(value);

function deliveryKey(header: NativeDeliveryHeader): DeliveryKey {
  return { company: header.company, supplier: header.supplier, supplier_delivery_note: header.deliveryReference };
}

function sameKey(left: DeliveryKey, right: DeliveryKey) {
  return left.company === right.company && left.supplier === right.supplier &&
    left.supplier_delivery_note === right.supplier_delivery_note;
}

function sameReceipt(before: DeliveryReview, after: DeliveryReview) {
  return before.name === after.name && sameKey(before, after);
}

function panelReview(review: DeliveryReview): NativeDeliveryReview {
  return {
    status: review.docstatus === 1 ? "posted" : "draft",
    header: { company: review.company, supplier: review.supplier, deliveryReference: review.supplier_delivery_note,
      warehouse: review.warehouse },
    receiptId: review.name, postingDate: review.posting_date, currency: review.currency,
    netTotal: review.net_total, grandTotal: review.grand_total,
    rows: review.items.map((row) => ({
      key: row.line_id, nativeLineId: row.line_id, itemCode: row.item_code, itemName: row.item_code,
      stockUnit: row.stock_uom, qty: String(row.qty), rate: String(row.rate), currency: review.currency,
      tracking: row.allocation_state === "not_required" ? "ordinary" : "batch",
      lots: row.lots.map((lot, key) => ({ key, lot: lot.batch_no, qty: String(lot.qty), expiry: lot.expiry_date })),
    })),
  };
}

const orderedLots = <T extends { batch_no: string }>(lots: readonly T[]) =>
  [...lots].sort((left, right) => left.batch_no < right.batch_no ? -1 : left.batch_no > right.batch_no ? 1 : 0);

function reviewFacts(review: DeliveryReview) {
  return [review.name, review.company, review.supplier, review.supplier_delivery_note, review.warehouse,
    review.currency, review.posting_date, review.net_total, review.grand_total,
    review.items.map((row) => [row.line_id, row.item_code, row.stock_uom, row.qty, row.rate])];
}

const equals = (left: unknown, right: unknown) => JSON.stringify(left) === JSON.stringify(right);

function createDigest(actor: ReceiptActor, input: DeliveryDraftInput, currency: string,
  stockUoms: readonly string[], tracked: readonly boolean[]) {
  return receiptIntentHash([actor, input.company, input.supplier, input.supplier_delivery_note, input.warehouse,
    input.items.map((row) => [row.item_code, row.qty, row.rate, orderedLots(row.lots)]), currency, stockUoms, tracked]);
}

function samePostReview(before: DeliverySubmitReview, after: DeliverySubmitReview) {
  const lots = (review: DeliverySubmitReview) => review.items.map((row) =>
    [row.allocation_state, orderedLots(row.lots)]);
  return before.version === after.version && before.submit_version === after.submit_version &&
    equals(reviewFacts(before), reviewFacts(after)) && equals(lots(before), lots(after));
}

function matchesEditedDelivery(snapshot: DeliveryEditReview, input: DeliveryEditInput, result: DeliveryReview | null) {
  return result?.docstatus === 0 && input.items.length === result.items.length &&
    equals(reviewFacts(snapshot), reviewFacts(result)) &&
    result.items.every((row, i) => {
      const wanted = input.items[i];
      const allocation = snapshot.items[i]?.allocation_state === "not_required" ? "not_required"
        : wanted?.lots.length ? "allocated" : "unallocated";
      return !!wanted && row.line_id === wanted.line_id && row.item_code === wanted.item_code &&
        row.qty === wanted.qty && row.rate === wanted.rate && row.allocation_state === allocation &&
        equals(orderedLots(row.lots).map(({ batch_no, qty }) => ({ batch_no, qty })), orderedLots(wanted.lots));
    });
}

function matchesReviewWrite(attempt: ReviewWrite, result: DeliveryReview | null) {
  return attempt.kind === "post" ? matchesPostedDelivery(attempt.snapshot, result)
    : matchesEditedDelivery(attempt.snapshot, attempt.input, result);
}

function freezeReview<T extends DeliveryReview>(snapshot: T): T {
  for (const row of snapshot.items) {
    row.lots.forEach((lot) => Object.freeze(lot));
    Object.freeze(row.lots);
    Object.freeze(row);
  }
  Object.freeze(snapshot.items);
  Object.freeze(snapshot);
  return snapshot;
}

function reviewGuarded(review: DeliveryReview) {
  return !!existingReceiptDraftGuard(receiptDraftGuardKeys(review)) ||
    localStorage.getItem(receiptPostGuardKey(review.name)) !== null;
}

async function withReviewLocks(review: DeliveryReview, work: () => Promise<void>) {
  let postLock = false;
  const draftLock = await withReceiptDraftLock(receiptDraftGuardKeys(review)[0], false, async () => {
    postLock = await withReceiptDraftLock(receiptPostGuardKey(review.name), false, work);
  });
  return draftLock && postLock;
}

export function NativeDeliveryWorkspace({ receiptName }: { receiptName?: string } = {}) {
  return <DeliveryVisit key={receiptName} receiptName={receiptName} />;
}

function DeliveryVisit({ receiptName }: { receiptName?: string }) {
  const { t } = useTranslation();
  const { session, status, authGeneration } = useSession();
  const actor = status === "authenticated" && session?.user.roles.length === 1 && session.user.roles[0] === "PHA"
    ? receiptActor(session) : undefined;
  const scope = actor && session?.sessionEpoch ? JSON.stringify([actor, session.sessionEpoch, authGeneration]) : undefined;
  const visitRef = useRef<{ actor: ReceiptActor | undefined; scope: string | undefined }>();
  if (!visitRef.current && (receiptName === undefined || status !== "loading")) visitRef.current = { actor, scope };
  const visit = visitRef.current;
  const latestScope = useRef(scope);
  latestScope.current = scope;
  const [admission, setAdmission] = useState<Admission | "legacy">();
  useLayoutEffect(() => {
    // One capability check per visit. Never swap an already mounted legacy form.
    if (!visit) return;
    const { actor, scope } = visit;
    if (!actor || !scope) return;
    const controller = new AbortController();
    const requestCurrent = captureClinicRequestContext();
    const current = () => !controller.signal.aborted && requestCurrent() && latestScope.current === scope;
    void readReceiptOptions("", controller.signal).then((options) => {
      if (current()) setAdmission(options.can_record_delivery === true ? { options, actor, current } : "legacy");
    }, () => { if (current()) setAdmission("legacy"); });
    return () => controller.abort();
  }, [visit]);
  if (!visit) return <p role="status">{t("common.loading")}</p>;
  if (!visit.scope || admission === "legacy") return receiptName === undefined
    ? <NativeReceiptItems focusEntry /> : <p role="alert">{t("receiptDraft.unavailable")}</p>;
  const stale = scope !== visit.scope || (!!admission && !admission.current());
  if (stale && (!admission || actor?.[1] !== visit.actor?.[1])) {
    return <p role="alert">{t("deliveryWorkspace.changed")}</p>;
  }
  if (!admission) return <p role="status">{t("common.loading")}</p>;
  return <>
    <DeliveryEditor {...admission} receiptName={receiptName} stale={stale} />
    {stale && <p role="alert">{t("deliveryWorkspace.changed")}</p>}
  </>;
}

function DirtyNavigation({ dirty, warning }: { dirty: boolean; warning: string }) {
  const blocker = useBlocker(() => dirty && !window.confirm(warning));
  useEffect(() => { if (blocker.state === "blocked") blocker.reset(); }, [blocker]);
  return null;
}

function DeliveryEditor({ options, actor, current, receiptName, stale }: Admission & { receiptName?: string; stale: boolean }) {
  const { t } = useTranslation();
  const copy = (key: string) => t(`deliveryWorkspace.${key}`);
  const entryId = useId();
  const [header, setHeader] = useState(emptyHeader);
  const [retainedSuppliers, setRetainedSuppliers] = useState<string[]>([]);
  const [rows, setRows] = useState<NativeDeliveryItemRow[]>([]);
  const [activeKey, setActiveKey] = useState<string>();
  const [removed, setRemoved] = useState<{ row: NativeDeliveryItemRow; index: number }>();
  const nextRow = useRef(0);
  const [picking, setPicking] = useState(false);
  const itemSearch = useRef<HTMLInputElement>(null);
  const stockAuthority = useStockItemSetupAuthority(receiptName === undefined && !stale);
  const [stockSetup, setStockSetup] = useState<typeof stockAuthority>();
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<Awaited<ReturnType<typeof searchReceivableItems>> | "denied" | "unavailable">();
  const search = useRef<AbortController>();
  const [feedback, setFeedback] = useState<Feedback>();
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const [frozen, setFrozen] = useState(false);
  const frozenRef = useRef(false);
  const [review, setReview] = useState<DeliveryReview>();
  const [needsExact, setNeedsExact] = useState(false);
  const [savedCheck, setSavedCheck] = useState<{ saved: DeliveryReview; status: "checking" | "retrying" | "failed" }>();
  const reviewHeading = useRef<HTMLHeadingElement>(null);
  const postedWithoutFocus = useRef<DeliveryReview>();
  const [mode, setMode] = useState<ReviewMode>();
  const modeRef = useRef<ReviewMode>();
  const [pending, setPending] = useState<PendingReviewWrite>();
  const [reviewMessage, setReviewMessage] = useState<string>();
  const [editDirty, setEditDirty] = useState(false);
  const [directLoading, setDirectLoading] = useState(receiptName !== undefined);
  const createGuard = useRef<{ key: DeliveryKey; marker: string }>();
  const [candidate, setCandidate] = useState<{ key: DeliveryKey; name: string }>();
  useEffect(() => () => search.current?.abort(), []);
  useLayoutEffect(() => { if (picking) itemSearch.current?.focus(); }, [picking]);
  const dataRouter = useContext(UNSAFE_DataRouterContext);
  const dirty = mode?.kind === "edit" ? editDirty :
    !review && Boolean(rows.length || removed || Object.values(header).some(Boolean));
  useDirtyBeforeUnload(dirty);

  useEffect(() => {
    if (receiptName === undefined || !current()) return;
    const controller = new AbortController();
    const active = () => !controller.signal.aborted && current();
    if (!validText(receiptName)) {
      setDirectLoading(false);
      setReviewMessage("receiptDraft.unavailable");
      return;
    }
    void readDeliveryStatus({ name: receiptName }, controller.signal).then((result) => {
      if (!active()) return;
      if (result) setReview(result);
      else setReviewMessage("receiptDraft.unavailable");
      setDirectLoading(false);
    }, () => {
      if (!active()) return;
      setReviewMessage("receiptDraft.unavailable");
      setDirectLoading(false);
    });
    return () => controller.abort();
  }, [receiptName, current]);

  const key = deliveryKey(header);
  const supplierNames = [...new Set([...options.suppliers.map(({ name }) => name), ...retainedSuppliers])];
  const keyReady = options.companies.some((row) => row.name === key.company) &&
    supplierNames.includes(key.supplier) && validText(key.supplier_delivery_note);
  const receiptReady = keyReady && options.warehouses.some((row) => row.name === header.warehouse && row.company === header.company);
  let blocked = false;
  if (keyReady) {
    try { blocked = existingReceiptDraftGuard(receiptDraftGuardKeys(key)) !== undefined; }
    catch { /* Record path checks storage again and explains failure. */ }
  }
  const canChange = () => !inFlight.current && !frozenRef.current && current();

  function changeHeader(value: NativeDeliveryHeader) {
    if (!canChange()) return;
    if (value.company !== header.company && rows.length) {
      setFeedback("companyLocked");
      return;
    }
    if (value.company !== header.company) {
      setRemoved(undefined);
      search.current?.abort();
      setResults(undefined);
      setPicking(false);
    }
    setHeader(value.company === header.company ? value : { ...value, warehouse: "" });
    setCandidate(undefined);
    setFeedback(undefined);
  }

  async function searchItems(term = query.trim(), exact?: StockItemSnapshot) {
    if (!validText(term) || !canChange() || (exact && (!exact.is_stock_item || !exact.is_purchase_item))) return;
    search.current?.abort();
    const controller = new AbortController();
    search.current = controller;
    setResults(undefined);
    try {
      const page = await searchReceivableItems(term, controller.signal, exact && { exactCode: true });
      if (current() && !controller.signal.aborted) setResults({
        hasMore: !exact && page.hasMore, rows: page.rows.filter((row) => exact
          ? row.item_code === exact.code && row.item_name === exact.name && row.stock_uom === exact.uom &&
            row.has_batch_no === Number(exact.has_batch_no)
          : row.has_batch_no === 0 || row.has_batch_no === 1),
      });
    } catch (error) {
      if (current() && !controller.signal.aborted) setResults(
        error instanceof InventoryReadError && error.kind === "permission" ? "denied" : "unavailable",
      );
    }
  }

  function begin() {
    if (!current() || inFlight.current) return false;
    inFlight.current = true;
    setBusy(true);
    setFeedback(undefined);
    setReviewMessage(undefined);
    return true;
  }

  function finish() {
    inFlight.current = false;
    if (current()) setBusy(false);
  }

  function unknown() {
    frozenRef.current = true;
    setFrozen(true);
    setFeedback("unknown");
  }

  function fresh() {
    if (!current() || inFlight.current || !window.confirm(copy("discard"))) return;
    search.current?.abort();
    setHeader(emptyHeader);
    setRows([]);
    setRemoved(undefined);
    setActiveKey(undefined);
    setPicking(false);
    setQuery("");
    setResults(undefined);
    setCandidate(undefined);
    createGuard.current = undefined;
    setFeedback(undefined);
    frozenRef.current = false;
    setFrozen(false);
  }

  async function record(snapshot: NativeDeliverySnapshot) {
    if (!canChange() || !begin()) return;
    const attempted = deliveryKey(snapshot.header);
    const currency = options.companies.find((row) => row.name === attempted.company)?.currency;
    const parsed = deliveryDraftInput.safeParse({
      ...attempted, warehouse: snapshot.header.warehouse,
      items: snapshot.rows.map((row) => ({ item_code: row.itemCode, qty: Number(row.qty), rate: Number(row.rate),
        lots: row.lots.map((lot) => ({ batch_no: lot.lot, qty: Number(lot.qty) })) })),
    } satisfies DeliveryDraftInput);
    const stockUoms = snapshot.rows.map((row) => row.stockUnit);
    const tracked = snapshot.rows.map((row) => row.tracking === "batch");
    const keys = receiptDraftGuardKeys(attempted);
    const primary = keys[0];
    let sent = false;
    let savedDraft: DeliveryReview | undefined;
    let confirmed: DeliveryReview | undefined;
    try {
      if (!parsed.success || !currency || !supplierNames.includes(attempted.supplier) ||
          !options.warehouses.some((row) => row.name === snapshot.header.warehouse && row.company === attempted.company)) {
        setFeedback("rejected");
        return;
      }
      const locks = navigator.locks;
      if (!locks || typeof crypto?.randomUUID !== "function") { setFeedback("protection"); return; }
      let marker: string;
      try {
        marker = `delivery-v2:${crypto.randomUUID()}:${await createDigest(actor, parsed.data, currency, stockUoms, tracked)}`;
      } catch {
        if (current()) setFeedback("protection");
        return;
      }
      if (!current()) return;
      const ownsGuard = () => ownsReceiptDraftGuard(keys, primary, marker);
      const acquired = await withReceiptDraftLock(primary, false, async () => {
        if (!current()) return;
        try {
          if (existingReceiptDraftGuard(keys)) { unknown(); return; }
          localStorage.setItem(primary, marker);
          if (!ownsGuard()) { unknown(); return; }
        } catch {
          setFeedback("storage");
          return;
        }
        if (!current()) return;
        try {
          createGuard.current = { key: attempted, marker };
          sent = true;
          const saved = await createDeliveryDraft(parsed.data, { currency, stockUoms, tracked });
          if (!current()) return;
          if (!clearOwnedReceiptDraftGuard(keys, primary, marker)) { unknown(); return; }
          createGuard.current = undefined;
          savedDraft = saved;
        } catch (error) {
          if (!current()) return;
          if (error instanceof ReceiptRequestError && (error.kind === "rejected" || error.kind === "denied")) {
            try {
              if (clearOwnedReceiptDraftGuard(keys, primary, marker)) {
                createGuard.current = undefined;
                setFeedback("rejected");
                return;
              }
            } catch { /* Keep uncertainty if ownership or cleanup cannot be verified. */ }
          }
          unknown();
        }
      });
      if (acquired) confirmed = savedDraft;
      else if (current()) unknown();
    } catch {
      if (current()) {
        if (sent) unknown();
        else setFeedback("protection");
      }
    } finally {
      try {
        if (confirmed) await verifySavedDraft(confirmed);
      } finally {
        finish();
      }
    }
  }

  // Must run after the write lock has been released. A failed read cannot change the save outcome.
  async function verifySavedDraft(saved: DeliveryReview, retryButton?: HTMLButtonElement) {
    if (!current()) return;
    if (!retryButton) setReview(saved);
    setNeedsExact(true);
    setSavedCheck({ saved, status: retryButton ? "retrying" : "checking" });
    const result = await readDeliveryStatus({ name: saved.name }).catch(() => null);
    if (!current()) return;
    if (!result || !sameReceipt(saved, result)) {
      setSavedCheck({ saved, status: "failed" });
      return;
    }
    // The retry control disappears on success. Only redirect focus if it still owns it.
    if (retryButton && retryButton.ownerDocument.activeElement === retryButton) reviewHeading.current?.focus();
    if (result.docstatus === 1) postedWithoutFocus.current = result;
    setReview(result);
    setNeedsExact(false);
    setSavedCheck(undefined);
  }

  async function retrySavedCheck(saved: DeliveryReview, button: HTMLButtonElement) {
    if (!begin()) return;
    try {
      await verifySavedDraft(saved, button);
    } finally {
      finish();
    }
  }

  async function recover(name?: string) {
    if (!keyReady || (name && (!candidate || !sameKey(candidate.key, key))) || !begin()) return;
    if (!name) setCandidate(undefined);
    try {
      const result = await readDeliveryStatus(name ? { name } : key);
      if (!current()) return;
      if (result === null) { setFeedback("missing"); return; }
      if (!sameKey(result, key) || (name && result.name !== name)) { setFeedback("readFailed"); return; }
      if (name) {
        try { await recoverCreateGuard(result); }
        catch { /* An exact read is still useful while the write stays guarded. */ }
        if (current()) setReview(result);
      }
      else setCandidate({ key, name: result.name });
    } catch {
      if (current()) setFeedback("readFailed");
    } finally {
      finish();
    }
  }

  async function recoverCreateGuard(result: DeliveryReview) {
    const owned = createGuard.current;
    if (!owned || !sameKey(owned.key, result)) return;
    const items = result.items.map(({ item_code, qty, rate, lots }) =>
      ({ item_code, qty, rate, lots: lots.map(({ batch_no, qty }) => ({ batch_no, qty })) }));
    const digest = await createDigest(actor, { ...result, items }, result.currency,
      result.items.map((row) => row.stock_uom), result.items.map((row) => row.allocation_state !== "not_required"));
    if (!current() || !owned.marker.endsWith(`:${digest}`)) return;
    const keys = receiptDraftGuardKeys(result);
    await withReceiptDraftLock(keys[0], false, async () => {
      if (current() && clearOwnedReceiptDraftGuard(keys, keys[0], owned.marker)) createGuard.current = undefined;
    });
  }

  function changeMode(next?: ReviewMode) {
    modeRef.current = next;
    setMode(next);
    setEditDirty(false);
  }

  async function checkExact(name: string, checkButton?: HTMLButtonElement) {
    if (!validText(name) || !begin()) return;
    if (modeRef.current) changeMode();
    try {
      const result = await readDeliveryStatus({ name });
      if (!current()) return;
      if (pending) {
        const { attempt, marker } = pending;
        if (result && matchesReviewWrite(attempt, result)) {
          await withReviewLocks(attempt.snapshot, async () => {
            if (!current() || !clearReviewGuard(attempt, marker)) return;
            if (result.docstatus === 1 && checkButton && checkButton.ownerDocument.activeElement !== checkButton) {
              postedWithoutFocus.current = result;
            }
            setPending(undefined);
            setReview(result);
          });
        }
      } else if (!result || result.name !== name || (review && !sameReceipt(review, result))) {
        setReviewMessage("receiptDraft.unavailable");
      } else {
        try { await recoverCreateGuard(result); }
        catch { /* Display the fresh read without releasing the guard. */ }
        if (!current()) return;
        setNeedsExact(false);
        setReview(result);
      }
    } catch {
      if (current() && !pending) setReviewMessage("receiptDraft.unavailable");
    } finally {
      finish();
    }
  }

  async function reviewForPost(snapshot: DeliverySubmitReview) {
    if (modeRef.current || !begin()) return;
    try {
      if (reviewGuarded(snapshot)) { setReviewMessage("receiptDraft.conflict"); return; }
      const result = await readDeliveryStatus({ name: snapshot.name });
      if (!current()) return;
      if (!result || !sameReceipt(snapshot, result)) {
        setNeedsExact(true);
        setReviewMessage("receiptDraft.conflict");
        return;
      }
      setReview(result);
      if (result.can_submit === true && samePostReview(snapshot, result) && !reviewGuarded(result)) {
        changeMode({ kind: "post", snapshot: freezeReview(result) });
      } else if (result.docstatus === 0) {
        setReviewMessage("receiptDraft.conflict");
      }
    } catch {
      if (current()) setReviewMessage("receiptDraft.unavailable");
    } finally {
      finish();
    }
  }

  function clearReviewGuard({ kind, snapshot }: ReviewWrite, marker: string) {
    const draftKeys = receiptDraftGuardKeys(snapshot);
    const postKey = receiptPostGuardKey(snapshot.name);
    if (kind === "edit") {
      return localStorage.getItem(postKey) === null && clearOwnedReceiptDraftGuard(draftKeys, draftKeys[0], marker);
    }
    if (existingReceiptDraftGuard(draftKeys) || localStorage.getItem(postKey) !== marker) return false;
    localStorage.removeItem(postKey);
    return localStorage.getItem(postKey) === null;
  }

  async function writeReview(selected: ReviewMode, input?: DeliveryEditInput) {
    if (modeRef.current !== selected || (selected.kind === "edit" && !input) || !begin()) return;
    const { snapshot } = selected;
    let owned: PendingReviewWrite | undefined;
    let refresh = false;
    let savedDraft: DeliveryReview | undefined;
    let confirmed: DeliveryReview | undefined;
    const uncertain = () => {
      changeMode();
      if (owned) setPending(owned);
    };
    try {
      if (!navigator.locks || typeof crypto?.randomUUID !== "function") {
        setReviewMessage("deliveryWorkspace.protection");
        return;
      }
      const attempt: ReviewWrite = selected.kind === "edit" ? { ...selected, input: structuredClone(input!) } : selected;
      const marker = `delivery-${attempt.kind}-v1:${await receiptIntentHash([actor, attempt])}:${crypto.randomUUID()}`;
      if (!current() || modeRef.current !== selected) return;
      const locked = await withReviewLocks(snapshot, async () => {
        if (!current() || modeRef.current !== selected) return;
        if (reviewGuarded(snapshot)) { changeMode(); return; }
        const key = attempt.kind === "edit" ? receiptDraftGuardKeys(snapshot)[0] : receiptPostGuardKey(snapshot.name);
        localStorage.setItem(key, marker);
        if (localStorage.getItem(key) !== marker) { changeMode(); return; }
        owned = { attempt, marker };
        try {
          const saved = attempt.kind === "edit"
            ? await saveDeliveryDraft(attempt.snapshot, attempt.input, {
              currency: snapshot.currency, stockUoms: snapshot.items.map((row) => row.stock_uom),
              tracked: snapshot.items.map((row) => row.allocation_state !== "not_required"),
            })
            : await submitDeliveryDraft(attempt.snapshot);
          if (!current()) return;
          if (!matchesReviewWrite(attempt, saved) || !clearReviewGuard(attempt, marker)) { uncertain(); return; }
          changeMode();
          if (attempt.kind === "edit") savedDraft = saved;
          else {
            setReview(saved);
            setNeedsExact(false);
          }
        } catch (error) {
          if (!current()) return;
          if (error instanceof ReceiptRequestError && error.kind === "conflict" &&
              (error.conflictCode === "STALE_VERSION" || error.conflictCode === "OPERATION_CONFLICT")) {
            // These codes guarantee no write. Keep any foreign or unverifiable marker untouched.
            try { if (localStorage.getItem(key) === marker) localStorage.removeItem(key); }
            catch { /* The exact overview remains guarded if storage cannot be verified. */ }
            owned = undefined;
            changeMode();
            setNeedsExact(true);
            setReviewMessage("receiptDraft.conflict");
            refresh = true;
          } else if (error instanceof ReceiptRequestError && (error.kind === "rejected" || error.kind === "denied") &&
              clearReviewGuard(attempt, marker)) {
            if (attempt.kind === "post") changeMode();
            setReviewMessage("receiptDraft.rejected");
          } else {
            uncertain();
            if (error instanceof ReceiptRequestError && error.kind === "conflict") {
              setReviewMessage("receiptDraft.conflict");
            }
          }
        }
      });
      if (locked) confirmed = savedDraft;
      if (!locked && current()) {
        if (selected.kind === "post") changeMode();
        setReviewMessage("deliveryWorkspace.protection");
      }
      if (refresh && current()) {
        const fresh = await readDeliveryStatus({ name: snapshot.name }).catch(() => null);
        if (!current()) return;
        if (fresh && sameReceipt(snapshot, fresh)) {
          setReview(fresh);
          setNeedsExact(false);
        } else {
          setReviewMessage("receiptDraft.unavailable");
        }
      }
    } catch {
      if (!current()) return;
      if (owned) uncertain();
      else setReviewMessage("deliveryWorkspace.storage");
    } finally {
      try {
        if (confirmed) await verifySavedDraft(confirmed);
      } finally {
        finish();
      }
    }
  }

  async function searchLots(itemCode: string, unit: string, query: string, signal: AbortSignal) {
    if (!current() || signal.aborted) throw new ReceiptRequestError("unavailable");
    const page = await readReceiptLotOptions(itemCode, unit, query, signal, true);
    if (!current() || signal.aborted) throw new ReceiptRequestError("unavailable");
    return { choices: page.lots.map((lot) => ({ lot: lot.name, expiry: lot.expiry_date })),
      hasMore: page.has_more, mayHaveMore: page.may_have_more };
  }
  function lotMaster(item: string, unit: string, inScope: () => boolean): ComponentProps<typeof NativeReceiptLots>["master"] {
    return {
      readPolicy: async (signal) => {
        const policyCurrent = () => current() && inScope() && !signal.aborted;
        if (!policyCurrent()) return undefined;
        const value = await readReceiptBatchPolicy(item, signal);
        if (!policyCurrent() || !value.has_batch_no || !value.can_create || value.naming !== "manual" ||
            value.has_expiry_date == null || value.shelf_life_in_days == null) return undefined;
        return { showExpiry: Boolean(value.has_expiry_date), expiryRequired: Boolean(value.has_expiry_date) && value.shelf_life_in_days === 0,
          showManufacture: value.shelf_life_in_days !== 0, current: policyCurrent };
      },
      create: (policy, choose, close, initialBatchId) =>
        <ReceiptBatchCreate item={item} unit={unit} actor={actor} policy={policy} initialBatchId={initialBatchId}
          onCreated={choose} onClose={close} />,
    };
  }

  let guarded = false;
  if (review?.docstatus === 0) {
    try { guarded = (!!createGuard.current && sameKey(createGuard.current.key, review)) || reviewGuarded(review); }
    catch { guarded = true; }
  }
  const reviewActions: NativeDeliveryReviewActions | undefined = !stale && review?.docstatus === 0 &&
    (!guarded || (busy && mode?.kind === "post")) && !needsExact && !pending
    ? mode?.kind === "post" ? {
      mode: "confirmPost",
      onCancel: () => {
        if (current() && !inFlight.current && modeRef.current === mode) changeMode();
      },
      onPostReceipt: () => { void writeReview(mode); },
    } : {
      mode: "overview",
      onEditDraft: review.can_save === true ? () => {
        if (!current() || inFlight.current || modeRef.current) return;
        try {
          if (reviewGuarded(review)) { setReviewMessage("receiptDraft.conflict"); return; }
          setReviewMessage(undefined);
          changeMode({ kind: "edit", snapshot: freezeReview(review) });
        } catch { setReviewMessage("deliveryWorkspace.storage"); }
      } : undefined,
      onReviewPost: review.can_submit === true ? () => { void reviewForPost(review); } : undefined,
    } : undefined;
  const warning = mode?.kind === "edit" ? t("linkedWorkspace.leaveHint") : copy("discard");
  const pendingMessage = pending?.attempt.kind === "post" ? "receiptDraft.postUnknown" :
    pending ? "receiptLots.stale" : undefined;
  const message = reviewMessage ?? pendingMessage ?? (guarded && !needsExact ? "receiptDraft.conflict" : undefined);
  const exactTarget = review?.name ?? receiptName;

  if (directLoading) return <p role="status">{t("common.loading")}</p>;
  if (receiptName !== undefined && !review) return <>
    {message && <p role="status">{t(message)}</p>}
    {validText(receiptName) && <Button disabled={busy || stale} onClick={() => { void checkExact(receiptName); }}>
      {t("receiptDraft.check")}
    </Button>}
  </>;
  if (mode?.kind === "edit") {
    const { snapshot } = mode;
    return <>
      {dataRouter && <DirtyNavigation dirty={dirty} warning={warning} />}
      <NativeDeliveryLotEditor snapshot={snapshot} busy={busy || stale} onDirtyChange={setEditDirty}
        onCancel={() => {
          if (!current() || inFlight.current || modeRef.current !== mode || (editDirty && !window.confirm(warning))) return;
          changeMode();
          setReviewMessage(undefined);
        }}
        onSave={(input) => { void writeReview(mode, input); }}
        searchLots={async (itemCode, query, signal, stockUnit) => {
          if (modeRef.current !== mode) throw new ReceiptRequestError("unavailable");
          return searchLots(itemCode, stockUnit, query, signal);
        }}
        lotMasterForRow={(itemCode, stockUnit) => lotMaster(itemCode, stockUnit,
          () => modeRef.current === mode && !inFlight.current)} />
      {message && <p role="status">{t(message)}</p>}
    </>;
  }

  const showStockTrigger = !!stockAuthority && !review && !frozen && current();
  const itemPicker = (picking || showStockTrigger) && <>
    {showStockTrigger && <Button disabled={busy} onClick={() => {
      if (canChange() && stockAuthority.current()) setStockSetup(stockAuthority);
    }}>{t("stockItemSetup.action")}</Button>}
    {picking && <>
     <form className="delivery-entry__search" role="search" aria-label={t("receiptItems.title")} onSubmit={(event) => {
       event.preventDefault(); void searchItems();
     }}>
       <label className="pc-field">
         <span className="pc-field__label">{t("receiptItems.search")}</span>
         <input ref={itemSearch} type="search" value={query} maxLength={140} onChange={(event) => setQuery(event.target.value)} />
       </label>
      <Button type="submit" disabled={!query.trim()}>{t("action.search")}</Button>
    </form>
    {typeof results === "string" ? <p role="alert">{t(`receiptItems.${results}`)}</p> : results &&
      (results.rows.length === 0 ? <p role="status">{t("receiptItems.empty")}</p> :
        <>
          <ul aria-label={t("receiptItems.results")}>{results.rows.map((item) => <li key={item.name}>
          <Button disabled={rows.length >= 50 || !receiptReady} onClick={() => {
            if (!canChange() || !receiptReady) return;
            const key = String(++nextRow.current);
            setRows((prior) => prior.length >= 50 ? prior : [...prior, {
              key, itemCode: item.item_code, itemName: item.item_name, stockUnit: item.stock_uom,
              currency: options.companies.find((row) => row.name === header.company)?.currency,
              tracking: item.has_batch_no === 1 ? "batch" : "ordinary", qty: "", rate: "", lots: [],
            }]);
          }}>{item.item_name} · <bdi>{item.item_code}</bdi></Button>
          </li>)}</ul>
          {results.hasMore && <p className="pc-note">{t("receiptItems.narrow")}</p>}
         </>)}
     <Button variant="ghost" onClick={() => {
       search.current?.abort();
       setPicking(false);
       setQuery("");
       setResults(undefined);
       const trigger = document.getElementById(`${entryId}-add`);
       (trigger?.matches(":disabled") ? document.getElementById(`${entryId}-add-actions`) : trigger)?.focus();
     }}>{t("deliveryEntry.doneAdding")}</Button>
    </>}
  </>;

  return <>
    {dataRouter && <DirtyNavigation dirty={dirty} warning={warning} />}
    <fieldset disabled={stale} style={{ border: 0, margin: 0, minWidth: 0, padding: 0 }}>
      <NativeDeliveryEntry id={entryId} value={header} onChange={changeHeader} locked={frozen}
       suppliers={supplierNames.map((name) => ({ id: name, label: name }))}
       supplierLookup={!stale && !frozen &&
         <DeliverySupplierSearch key={header.company} supplierId={`${entryId}-supplier-input`} current={current} disabled={busy} onChoose={(name) => {
           if (!canChange()) return false;
           setRetainedSuppliers((prior) => prior.includes(name) ? prior : [...prior, name]);
           changeHeader({ ...header, supplier: name });
           return true;
         }} />}
       referenceRecovery={!stale && <>
         <Button variant="ghost" disabled={!keyReady || busy} onClick={() => { void recover(); }}>{copy("checkKey")}</Button>
         {(feedback === "missing" || feedback === "readFailed") && <p role="status" className="pc-note">{copy(feedback)}</p>}
         {candidate && <>
           <p className="pc-note">{copy("candidate")}</p>
           <Button variant="ghost" disabled={busy} onClick={() => { void recover(candidate.name); }}>
             {t("deliveryWorkspace.reviewExact", { name: candidate.name })}
           </Button>
         </>}
       </>}
      companies={options.companies.map(({ name }) => ({ id: name, label: name }))}
      warehouses={options.warehouses.map(({ name, company }) => ({ id: name, label: name, company }))}
      items={{ rows, activeKey, onActiveKeyChange: setActiveKey,
        onRowChange: (key, patch) => {
          if (canChange()) setRows((prior) => prior.map((row) => row.key === key ? { ...row, ...patch } : row));
        },
        onRemove: (key) => {
          if (!canChange()) return;
          const index = rows.findIndex((row) => row.key === key);
          const row = rows[index];
          if (row) { setRemoved({ row, index }); setRows(rows.filter((row) => row.key !== key)); }
          if (activeKey === key) setActiveKey(undefined);
        },
        removedRow: removed?.row,
        onUndo: () => {
          if (!canChange() || !removed || rows.length >= 50) return;
          setRows([...rows.slice(0, removed.index), removed.row, ...rows.slice(removed.index)]);
          setRemoved(undefined);
        },
        searchLots: (row, query, signal) => searchLots(row.itemCode, row.stockUnit, query, signal),
        lotMasterForRow: (row) => lotMaster(row.itemCode, row.stockUnit, canChange),
      }} onAddItem={() => {
        if (!canChange()) return;
        if (!receiptReady) {
          setFeedback("headerFirst");
          return;
        }
        setPicking(true);
      }} itemPicker={itemPicker}
      canRecord={!blocked && !frozen && current()} busy={busy} onRecord={(snapshot) => { void record(snapshot); }}
       review={review && panelReview(mode?.kind === "post" ? mode.snapshot : review)} reviewActions={reviewActions}
        reviewHeadingRef={reviewHeading} preserveFocusOnPosted={!!review && review === postedWithoutFocus.current}
        reviewNotice={review && savedCheck && <div className="delivery-entry__save-status">
          {review.docstatus === 0 &&
            <p role="status" className="pc-note">{copy(savedCheck.status === "failed" ? "savedCheckFailed" : "savedChecking")}</p>}
          {savedCheck.status !== "checking" && !stale &&
            <Button aria-disabled={busy} onClick={(event) => {
              if (!busy) void retrySavedCheck(savedCheck.saved, event.currentTarget);
           }}>{copy("retrySavedCheck")}</Button>}
       </div>} />
    </fieldset>
    {stockSetup && !review && !frozen && <NativeStockItemSetup authority={stockSetup} close={() => setStockSetup(undefined)}
      onFindInReceipt={(item) => {
        if (!canChange()) return;
        setStockSetup(undefined);
        setPicking(true);
        setQuery(item.code);
        void searchItems(item.code, item);
      }} />}
    {review && message && <p role="status">{t(message)}</p>}
    {!stale && !savedCheck && exactTarget && (pending || (review?.docstatus === 0 && (needsExact || guarded))) &&
      <Button disabled={busy && !pending} aria-disabled={pending ? busy : undefined} onClick={(event) => {
        if (!busy) void checkExact(exactTarget, event.currentTarget);
      }}>
        {needsExact && !pending ? t("deliveryWorkspace.reviewExact", { name: exactTarget }) : t("receiptDraft.check")}
      </Button>}
    {!stale && !review && <>
      {feedback !== "missing" && feedback !== "readFailed" && (feedback || blocked) &&
        <p role="status">{copy(feedback ?? "unknown")}</p>}
      {frozen && <Button disabled={busy} onClick={fresh}>{copy("fresh")}</Button>}
    </>}
  </>;
}

const SUPPLIER_PAGE_SIZE = 25;

function DeliverySupplierSearch({ supplierId, current, disabled, onChoose }: {
  supplierId: string; current: () => boolean; disabled: boolean; onChoose: (name: string) => boolean;
}) {
  const { t } = useTranslation();
  const copy = (key: string) => t(`receiptSupplier.${key}`);
  const id = useId();
  const [open, setOpen] = useState(false);
  const [input, setInput] = useState("");
  const [page, setPage] = useState<{ results: Awaited<ReturnType<typeof searchReceiptSuppliers>>; offset: number }>();
  const [status, setStatus] = useState<"loading" | "failed">();
  const request = useRef<AbortController>();
  const searchField = useRef<HTMLInputElement>(null);
  const returnFocus = useRef(false);
  useLayoutEffect(() => () => request.current?.abort(), []);
  useLayoutEffect(() => {
    if (open) searchField.current?.focus();
    else if (returnFocus.current) {
      returnFocus.current = false;
      const supplier = document.getElementById(supplierId);
      (supplier?.matches(":disabled") ? document.getElementById(`${id}-trigger`) : supplier)?.focus();
    }
  }, [id, open, supplierId]);
  function close() {
    request.current?.abort();
    returnFocus.current = true;
    setOpen(false);
    setInput("");
    setPage(undefined);
    setStatus(undefined);
  }

  async function search(offset?: number) {
    const query = input.trim();
    if (disabled || !validText(query) || !current()) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const active = () => request.current === controller && !controller.signal.aborted && current();
    if (offset === undefined) setPage(undefined);
    searchField.current?.focus();
    setStatus("loading");
    try {
      const found = await searchReceiptSuppliers(query, false, controller.signal, offset ?? 0);
      if (!active()) return;
      const suppliers = [...new Map(found.suppliers.filter(({ name }) => validText(name))
        .map((supplier) => [supplier.name, supplier])).values()];
      setPage({ results: { ...found, suppliers }, offset: offset ?? 0 });
      setStatus(undefined);
    } catch {
      if (active()) setStatus("failed");
    }
  }

  return <>
    <Button id={`${id}-trigger`} variant="ghost" disabled={disabled} aria-expanded={open}
      aria-controls={`${id}-lookup`} onClick={() => { if (open) close(); else setOpen(true); }}>{copy("find")}</Button>
    <div id={`${id}-lookup`} className="delivery-entry__lookup" hidden={!open}>
    {open && <>
    <form className="delivery-entry__search" role="search" aria-label={copy("find")}
      onSubmit={(event) => { event.preventDefault(); void search(); }}>
      <label className="pc-field">
        <span className="pc-field__label">{copy("nameOrId")}</span>
        <input ref={searchField} type="search" maxLength={140} value={input} disabled={disabled}
          aria-describedby={`${id}-hint`} onChange={(event) => {
            request.current?.abort();
            setInput(event.target.value);
            setPage(undefined);
            setStatus(undefined);
          }} />
      </label>
      <Button type="submit" disabled={disabled || status === "loading" || !validText(input.trim())}>{copy("search")}</Button>
      <p id={`${id}-hint`} className="pc-note delivery-entry__search-hint">{copy("searchHint")}</p>
    </form>
    {status === "loading" && <p role="status" className="pc-note">{copy("working")}</p>}
    {status === "failed" && <p role="alert" className="pc-note">{copy("searchFailed")}</p>}
    {page && <>
      {page.results.suppliers.length > 0 ? <ul aria-label={copy("matches")}>
        {page.results.suppliers.map(({ name, supplier_name }: { name: string; supplier_name?: string | null }) => <li key={name}>
          <Button disabled={disabled || status === "loading"} onClick={() => { if (current() && onChoose(name)) close(); }}>
            <span>{supplier_name?.trim() && supplier_name.trim() !== name && <><bdi>{supplier_name.trim()}</bdi>{" — "}</>}
              <bdi>{name}</bdi></span>
          </Button>
        </li>)}
      </ul> : status !== "loading" && <p role="status" className="pc-note">{copy("noMatches")}</p>}
      {(page.offset > 0 || page.results.has_more) && <div className="pc-row">
        <Button data-testid="supplier-search-prev" disabled={disabled || status === "loading" || page.offset === 0}
          onClick={() => { void search(page.offset - SUPPLIER_PAGE_SIZE); }}>{copy("previousPage")}</Button>
        <span role="status" className="pc-note">{t("receiptSupplier.page", { page: page.offset / SUPPLIER_PAGE_SIZE + 1 })}</span>
        <Button data-testid="supplier-search-next" disabled={disabled || status === "loading" || !page.results.has_more}
          onClick={() => { void search(page.offset + SUPPLIER_PAGE_SIZE); }}>{copy("nextPage")}</Button>
      </div>}
    </>}
    <Button variant="ghost" disabled={disabled} onClick={close}>{copy("closeLookup")}</Button>
    </>}
    </div>
  </>;
}

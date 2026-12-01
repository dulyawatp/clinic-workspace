import { useContext, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { UNSAFE_DataRouterContext, useBlocker } from "react-router-dom";
import { useSession } from "../../app/SessionProvider";
import { useDirtyBeforeUnload } from "../../app/useDirtyBeforeUnload";
import { Button } from "../../design/components";
import {
  createDeliveryDraft, type DeliveryDraftInput, type DeliveryKey, type DeliveryReview,
  deliveryDraftInput, readDeliveryStatus,
} from "../../transport/native/delivery-receipts";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import { InventoryReadError, searchReceivableItems } from "../../transport/native/inventory-read";
import {
  readReceiptOptions, type ReceiptOptions, ReceiptRequestError, searchReceiptSuppliers,
} from "../../transport/native/receipt-draft";
import { readReceiptLotOptions } from "../../transport/native/receipt-lots";
import {
  NativeDeliveryEntry, type NativeDeliveryHeader, type NativeDeliveryReview, type NativeDeliverySnapshot,
} from "./NativeDeliveryEntry";
import type { NativeDeliveryItemRow } from "./NativeDeliveryItems";
import { NativeReceiptItems } from "./NativeReceiptItems";
import {
  type ReceiptActor, clearOwnedReceiptDraftGuard, existingReceiptDraftGuard, ownsReceiptDraftGuard,
  receiptActor, receiptDraftGuardKeys, receiptIntentHash, withReceiptDraftLock,
} from "./receipt-write-intent";

type Admission = { options: ReceiptOptions; actor: ReceiptActor; current: () => boolean };
type Feedback = "companyLocked" | "headerFirst" | "missing" | "protection" | "readFailed" | "rejected" | "storage" | "unknown";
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

function panelReview(review: DeliveryReview): NativeDeliveryReview {
  return {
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

export function NativeDeliveryWorkspace() {
  const { t } = useTranslation();
  const { session, status, authGeneration } = useSession();
  const actor = status === "authenticated" && session?.user.roles.length === 1 && session.user.roles[0] === "PHA"
    ? receiptActor(session) : undefined;
  const scope = actor && session?.sessionEpoch ? JSON.stringify([actor, session.sessionEpoch, authGeneration]) : undefined;
  const [visit] = useState(() => ({ actor, scope }));
  const latestScope = useRef(scope);
  latestScope.current = scope;
  const [admission, setAdmission] = useState<Admission | "legacy">();
  useEffect(() => {
    // One capability check per visit. Never swap an already mounted legacy form.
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
  if (!visit.scope || admission === "legacy") return <NativeReceiptItems focusEntry />;
  if (scope !== visit.scope || (admission && !admission.current())) {
    return <p role="alert">{t("deliveryWorkspace.changed")}</p>;
  }
  if (!admission) return <p role="status">{t("common.loading")}</p>;
  return <DeliveryEditor {...admission} />;
}

function DirtyNavigation({ dirty, warning }: { dirty: boolean; warning: string }) {
  const blocker = useBlocker(() => dirty && !window.confirm(warning));
  useEffect(() => { if (blocker.state === "blocked") blocker.reset(); }, [blocker]);
  return null;
}

function DeliveryEditor({ options, actor, current }: Admission) {
  const { t } = useTranslation();
  const copy = (key: string) => t(`deliveryWorkspace.${key}`);
  const [header, setHeader] = useState(emptyHeader);
  const [retainedSuppliers, setRetainedSuppliers] = useState<string[]>([]);
  const [rows, setRows] = useState<NativeDeliveryItemRow[]>([]);
  const [activeKey, setActiveKey] = useState<string>();
  const [removed, setRemoved] = useState<{ row: NativeDeliveryItemRow; index: number }>();
  const nextRow = useRef(0);
  const [picking, setPicking] = useState(false);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<Awaited<ReturnType<typeof searchReceivableItems>> | "denied" | "unavailable">();
  const search = useRef<AbortController>();
  const [feedback, setFeedback] = useState<Feedback>();
  const [busy, setBusy] = useState(false);
  const inFlight = useRef(false);
  const [frozen, setFrozen] = useState(false);
  const frozenRef = useRef(false);
  const [review, setReview] = useState<NativeDeliveryReview>();
  const [candidate, setCandidate] = useState<{ key: DeliveryKey; name: string }>();
  useEffect(() => () => search.current?.abort(), []);
  const dataRouter = useContext(UNSAFE_DataRouterContext);
  const dirty = !review && Boolean(rows.length || removed || Object.values(header).some(Boolean));
  useDirtyBeforeUnload(dirty);

  const key = deliveryKey(header);
  const supplierNames = [...new Set([...options.suppliers.map(({ name }) => name), ...retainedSuppliers])];
  const keyReady = options.companies.some((row) => row.name === key.company) &&
    supplierNames.includes(key.supplier) && validText(key.supplier_delivery_note);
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

  async function searchItems() {
    const term = query.trim();
    if (!validText(term) || !canChange()) return;
    search.current?.abort();
    const controller = new AbortController();
    search.current = controller;
    setResults(undefined);
    try {
      const page = await searchReceivableItems(term, controller.signal);
      if (current() && !controller.signal.aborted) setResults({
        ...page, rows: page.rows.filter((row) => row.has_batch_no === 0 || row.has_batch_no === 1),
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
        marker = `delivery-v2:${crypto.randomUUID()}:${await receiptIntentHash([actor, parsed.data, currency, stockUoms, tracked])}`;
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
          sent = true;
          const saved = await createDeliveryDraft(parsed.data, { currency, stockUoms, tracked });
          if (current() && ownsGuard()) setReview(panelReview(saved));
          else if (current()) unknown();
        } catch (error) {
          if (!current()) return;
          if (error instanceof ReceiptRequestError && (error.kind === "rejected" || error.kind === "denied")) {
            try {
              if (clearOwnedReceiptDraftGuard(keys, primary, marker)) { setFeedback("rejected"); return; }
            } catch { /* Keep uncertainty if ownership or cleanup cannot be verified. */ }
          }
          unknown();
        }
      });
      if (!acquired && current()) unknown();
    } catch {
      if (current()) {
        if (sent) unknown();
        else setFeedback("protection");
      }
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
      if (!sameKey(result, key)) { setFeedback("readFailed"); return; }
      if (name) setReview(panelReview(result));
      else setCandidate({ key, name: result.name });
    } catch {
      if (current()) setFeedback("readFailed");
    } finally {
      finish();
    }
  }

  const itemPicker = picking && <>
    <form role="search" aria-label={t("receiptItems.title")} onSubmit={(event) => {
      event.preventDefault(); void searchItems();
    }}>
      <label>{t("receiptItems.search")} <input type="search" value={query} maxLength={140}
        onChange={(event) => setQuery(event.target.value)} /></label>
      <Button type="submit" disabled={!query.trim()}>{t("action.search")}</Button>
    </form>
    {typeof results === "string" ? <p role="alert">{t(`receiptItems.${results}`)}</p> : results &&
      (results.rows.length === 0 ? <p role="status">{t("receiptItems.empty")}</p> :
        <>
          <ul aria-label={t("receiptItems.results")}>{results.rows.map((item) => <li key={item.name}>
          <Button disabled={rows.length >= 50} onClick={() => {
            if (!canChange()) return;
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
  </>;

  return <>
    {dataRouter && <DirtyNavigation dirty={dirty} warning={copy("discard")} />}
    <fieldset disabled={frozen && !review} style={{ border: 0, margin: 0, minWidth: 0, padding: 0 }}>
      <NativeDeliveryEntry value={header} onChange={changeHeader}
      suppliers={supplierNames.map((name) => ({ id: name, label: name }))}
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
        searchLots: async (row, query, signal) => {
          if (!current()) throw new ReceiptRequestError("unavailable");
          const page = await readReceiptLotOptions(row.itemCode, row.stockUnit, query, signal);
          if (!current() || signal.aborted) throw new ReceiptRequestError("unavailable");
          return { choices: page.lots.map((lot) => ({ lot: lot.name, expiry: lot.expiry_date })),
            hasMore: page.has_more, mayHaveMore: page.may_have_more };
        },
      }} onAddItem={() => {
        if (!canChange()) return;
        if (!keyReady || !options.warehouses.some((row) => row.name === header.warehouse && row.company === header.company)) {
          setFeedback("headerFirst");
          return;
        }
        setPicking(true);
      }} itemPicker={itemPicker}
      canRecord={!blocked && !frozen && current()} busy={busy} onRecord={(snapshot) => { void record(snapshot); }} review={review} />
    </fieldset>
    {!review && <>
      {options.suppliers_has_more && !frozen && <DeliverySupplierSearch current={current} disabled={busy} onChoose={(name) => {
        if (!canChange()) return;
        setRetainedSuppliers((prior) => prior.includes(name) ? prior : [...prior, name]);
        changeHeader({ ...header, supplier: name });
      }} />}
      {(feedback || blocked) && <p role="status">{copy(feedback ?? "unknown")}</p>}
      <Button disabled={!keyReady || busy} onClick={() => { void recover(); }}>{copy("checkKey")}</Button>
      {frozen && <Button disabled={busy} onClick={fresh}>{copy("fresh")}</Button>}
      {candidate && <>
        <p className="pc-note">{copy("candidate")}</p>
        <Button disabled={busy} onClick={() => { void recover(candidate.name); }}>
          {t("deliveryWorkspace.reviewExact", { name: candidate.name })}
        </Button>
      </>}
    </>}
  </>;
}

function DeliverySupplierSearch({ current, disabled, onChoose }: {
  current: () => boolean; disabled: boolean; onChoose: (name: string) => void;
}) {
  const { t } = useTranslation();
  const copy = (key: string) => t(`receiptSupplier.${key}`);
  const [input, setInput] = useState("");
  const [results, setResults] = useState<Awaited<ReturnType<typeof searchReceiptSuppliers>> | "loading" | "failed">();
  const request = useRef<AbortController>();
  useEffect(() => () => request.current?.abort(), []);

  async function search() {
    const query = input.trim();
    if (disabled || !validText(query) || !current()) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    const active = () => request.current === controller && !controller.signal.aborted && current();
    setResults("loading");
    const exact = /[%_\\]/.test(query);
    try {
      const found = await searchReceiptSuppliers(query, exact, controller.signal);
      if (!active()) return;
      const accepted = !exact || (!found.has_more && found.suppliers.length === 1 && found.suppliers[0]?.name === query);
      setResults(accepted ? { ...found, suppliers: found.suppliers.filter(({ name }) => validText(name)) }
        : { suppliers: [], has_more: false });
    } catch {
      if (active()) setResults("failed");
    }
  }

  return <>
    <form role="search" aria-label={copy("find")} onSubmit={(event) => { event.preventDefault(); void search(); }}>
      <label>{copy("id")} <input type="search" maxLength={140} value={input} disabled={disabled}
        onChange={(event) => {
          request.current?.abort();
          setInput(event.target.value);
          setResults(undefined);
        }} /></label>
      <Button type="submit" disabled={disabled || !validText(input.trim())}>{copy("search")}</Button>
      <p className="pc-note">{copy("searchHint")}</p>
    </form>
    {results === "loading" ? <p role="status">{copy("working")}</p> :
      results === "failed" ? <p role="alert">{copy("searchFailed")}</p> : results && <>
        {results.suppliers.length > 0 ? <ul aria-label={copy("matches")}>
          {[...new Set(results.suppliers.map(({ name }) => name))].map((name) => <li key={name}>
            <Button disabled={disabled} onClick={() => { if (!disabled && current()) onChoose(name); }}>
              <bdi>{name}</bdi>
            </Button>
          </li>)}
        </ul> : <p role="status">{copy("noMatches")}</p>}
        {results.has_more && <p role="status">{copy("narrow")}</p>}
      </>}
  </>;
}

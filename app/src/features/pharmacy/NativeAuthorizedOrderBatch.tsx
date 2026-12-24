import { useEffect, useId, useRef, useState } from "react";
import { Button } from "../../design/components";
import {
  confirmPick, confirmPickBatch, reviewAuthorizedOrder, reviewPick, reviewPreparation,
  type AuthorizedOrderRow, type PickAction, type PickProposal,
} from "../../transport/native/authorizedOrders";
import { authorizedOrderBatchCopy } from "./authorized-order-batch-copy";
import { type LotBalance, PickLotAllocation, PickLotPreview, PickLotSelect, trackedLotBalances } from "./PickLotPreview";
import "./authorized-order-batch.css";

type Order = Extract<Awaited<ReturnType<typeof reviewAuthorizedOrder>>, { state: "ready" }>["order"];
type PendingReason = "pending" | "different" | "differentVisit" | "shortage" | "manual" | "submitted" | "blocked";
type ReviewRow = {
  row: AuthorizedOrderRow;
  preview?: { lotBalances: LotBalance[]; quantity: number; stockUom: string };
  allocation?: { batch_no: string; expiry_date: string | null | undefined };
} & (
  { reason: PendingReason } |
  { order: Order; attemptKey: string; warehouses: string[]; proposal: PickProposal | null;
    warehouse?: string; batchNo?: string; failed?: boolean }
);
type PickRow = Extract<ReviewRow, { order: Order }>;
type Notice = "sending" | "acknowledged" | "unknown";

function blocked(actions: Set<PickAction> | undefined, action: PickAction) {
  return action === "create" ? Boolean(actions?.size) : Boolean(actions?.has("submit"));
}

export function NativeAuthorizedOrderBatch({ candidates, language, isCurrent, signAttempt, attempted, startWrite, endWrite, close, expire }: {
  candidates: AuthorizedOrderRow[];
  language: string;
  isCurrent: () => boolean;
  signAttempt: (request: string) => Promise<string | undefined>;
  attempted: Map<string, Set<PickAction>>;
  startWrite: () => boolean;
  endWrite: () => void;
  close: (restoreFocus: boolean) => void;
  expire: () => void;
}) {
  const copy = authorizedOrderBatchCopy(language);
  const title = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const feedback = useRef<HTMLParagraphElement>(null);
  const operation = useRef<AbortController | null>(null);
  const [rows, setRows] = useState<ReviewRow[]>([]);
  const [patient, setPatient] = useState<{ name: string; id: string } | null>(null);
  const [reviewing, setReviewing] = useState(true);
  const [checking, setChecking] = useState<{ request: string; warehouse: string } | null>(null);
  const [action, setAction] = useState<PickAction>("create");
  const [included, setIncluded] = useState<string[]>([]);
  const [confirmed, setConfirmed] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const busy = reviewing || checking !== null || notice === "sending";
  const locked = busy || notice !== null;

  function stillCurrent(controller: AbortController) {
    if (operation.current !== controller || controller.signal.aborted) return false;
    if (!isCurrent() || document.visibilityState === "hidden") {
      close(false);
      return false;
    }
    return true;
  }

  function canUseReview(controller: AbortController, state: string) {
    if (!stillCurrent(controller)) return false;
    if (state !== "expired") return true;
    controller.abort();
    expire();
    return false;
  }

  async function checkOrders() {
    if (operation.current) return;
    const controller = new AbortController();
    operation.current = controller;
    if (!stillCurrent(controller)) return;
    heading.current?.focus();
    setRows([]);
    setPatient(null);
    setReviewing(true);
    setIncluded([]);
    setConfirmed(false);
    setNotice(null);
    let anchor: Order | null = null;
    const next: ReviewRow[] = [];
    for (const row of candidates) {
      const detail = await reviewAuthorizedOrder(row, controller.signal);
      if (!canUseReview(controller, detail.state)) return;
      if (detail.state !== "ready") {
        next.push({ row, reason: "pending" });
        continue;
      }
      const { order } = detail;
      if (!order.visit_group) {
        next.push({ row, reason: "differentVisit" });
        continue;
      }
      anchor ??= order;
      if (order.patient !== anchor.patient || order.company !== anchor.company) {
        next.push({ row, reason: "different" });
        continue;
      }
      if (order.visit_group !== anchor.visit_group) {
        next.push({ row, reason: "differentVisit" });
        continue;
      }
      const result = await reviewPreparation(order, controller.signal);
      if (!canUseReview(controller, result.state)) return;
      if (result.state !== "ready") {
        next.push({ row, reason: "pending" });
        continue;
      }
      const { preparation } = result;
      const allocation = preparation.batch_no === undefined ? undefined :
        { batch_no: preparation.batch_no, expiry_date: preparation.expiry_date };
      if (preparation.state === "manual_review" || preparation.state === "submitted") {
        next.push({ row, allocation, reason: preparation.state === "submitted" ? "submitted" : "manual" });
        continue;
      }
      const attemptKey = await signAttempt(row.request);
      if (!stillCurrent(controller)) return;
      if (preparation.state === "unpicked") {
        const lotBalances = trackedLotBalances(preparation.balances);
        const preview = lotBalances.length > 0 ? { lotBalances, quantity: preparation.quantity, stockUom: preparation.stock_uom } : undefined;
        const warehouses = preview ? [] :
          preparation.balances.filter(({ actual_qty }) => actual_qty >= order.quantity).map(({ warehouse }) => warehouse);
        if (!attemptKey || blocked(attempted.get(attemptKey), "create")) next.push({ row, preview, reason: "blocked" });
        else if (preview) next.push({ row, order, attemptKey, preview, warehouses: [], proposal: null });
        else if (warehouses.length === 0) next.push({ row, reason: "shortage" });
        else next.push({ row, order, attemptKey, warehouses, proposal: null });
        continue;
      }
      const pick = await reviewPick(order, null, controller.signal, preparation.batch_no);
      if (!canUseReview(controller, pick.state)) return;
      if (pick.state !== "ready") next.push({ row, allocation, reason: "pending" });
      else if (pick.proposal.state === "submitted") next.push({ row, allocation, reason: "submitted" });
      else if (!attemptKey) next.push({ row, allocation, reason: "blocked" });
      else next.push({ row, order, attemptKey, warehouses: [], proposal: pick.proposal });
    }
    operation.current = null;
    setPatient(anchor ? { name: anchor.patient_name, id: anchor.patient } : null);
    setRows(next);
    setReviewing(false);
  }

  useEffect(() => {
    let cancelled = false;
    queueMicrotask(() => {
      if (cancelled) return;
      void checkOrders();
    });
    return () => {
      cancelled = true;
      operation.current?.abort();
      operation.current = null;
    };
    // This panel mounts with one immutable snapshot of the queue selection.
  }, []);
  useEffect(() => {
    if (notice && notice !== "sending") feedback.current?.focus();
  }, [notice]);

  function clearRowConfirmation(request: string) {
    setIncluded((previous) => previous.filter((name) => name !== request));
    setConfirmed(false);
  }

  function selectWarehouse(entry: PickRow, warehouse: string) {
    if (operation.current || notice) return;
    if (!entry.preview) {
      if (entry.warehouses.includes(warehouse)) void checkPick(entry, warehouse);
      return;
    }
    const lots = entry.preview.lotBalances.find((balance) => balance.warehouse === warehouse)?.lots;
    if (!lots?.some((lot) => lot.pickable_qty >= entry.order.quantity)) return;
    clearRowConfirmation(entry.row.request);
    setRows((previous) => previous.map((row) => row === entry
      ? { ...entry, warehouse, batchNo: undefined, proposal: null, failed: false } : row));
  }

  async function checkPick(entry: PickRow, warehouse: string, batchNo?: string) {
    if (operation.current || notice) return;
    if (entry.preview && !entry.preview.lotBalances.find((balance) => balance.warehouse === warehouse)?.lots
      ?.some((lot) => lot.batch_no === batchNo && lot.pickable_qty >= entry.order.quantity)) return;
    const controller = new AbortController();
    operation.current = controller;
    if (!stillCurrent(controller)) return;
    setChecking({ request: entry.row.request, warehouse });
    clearRowConfirmation(entry.row.request);
    setRows((previous) => previous.map((row) => row === entry
      ? { ...entry, warehouse, batchNo, proposal: null, failed: false } : row));
    const result = await reviewPick(entry.order, warehouse, controller.signal, batchNo);
    if (!canUseReview(controller, result.state)) return;
    operation.current = null;
    setChecking(null);
    setRows((previous) => previous.map((row) => row.row.request === entry.row.request && "order" in row
      ? result.state === "ready" ? { ...row, proposal: result.proposal } :
        entry.preview ? { ...row, failed: true } : { row: entry.row, reason: "pending" }
      : row));
  }

  const ready = rows.flatMap((entry) =>
    "order" in entry && entry.proposal?.state === (action === "create" ? "unpicked" : "draft") &&
    !blocked(attempted.get(entry.attemptKey), action) ? [{ key: entry.attemptKey, proposal: entry.proposal, preview: entry.preview }] : []);
  const readyRequests = new Set(ready.map(({ proposal }) => proposal.request));
  const selected = ready.filter(({ proposal }) => included.includes(proposal.request));
  const allIncluded = ready.length > 0 && selected.length === ready.length;
  const sharesStock = new Set(selected.map(({ proposal }) =>
    JSON.stringify([proposal.item_code, proposal.warehouse]))).size < selected.length;
  // Preview proves each selected lot's net limit and the physical Bin cap for new drafts.
  // The server alone can revalidate the net Bin and exclude the right rows for existing drafts.
  const combinedShortage = action === "create" && selected.some(({ proposal, preview }) => {
    if (proposal.batch_no === undefined) return false;
    const balance = preview?.lotBalances.find(({ warehouse }) => warehouse === proposal.warehouse);
    const lot = balance?.lots?.find(({ batch_no }) => batch_no === proposal.batch_no);
    if (!balance || !lot) return true;
    let binDemand = 0;
    let lotDemand = 0;
    for (const { proposal: other } of selected) {
      if (other.item_code !== proposal.item_code || other.warehouse !== proposal.warehouse) continue;
      binDemand += other.quantity;
      if (other.batch_no === proposal.batch_no) lotDemand += other.quantity;
    }
    return binDemand > balance.actual_qty || lotDemand > lot.pickable_qty;
  });

  async function write() {
    const [first] = selected;
    if (operation.current || locked || !confirmed || !first || combinedShortage ||
        selected.some(({ key }) => blocked(attempted.get(key), action))) return;
    const controller = new AbortController();
    operation.current = controller;
    if (!stillCurrent(controller)) return;
    if (!startWrite()) {
      operation.current = null;
      return;
    }
    for (const { key } of selected) {
      const actions = attempted.get(key) ?? new Set<PickAction>();
      actions.add(action);
      attempted.set(key, actions);
    }
    setRows((previous) => previous.map((entry) => "order" in entry ? { ...entry, proposal: null } : entry));
    setIncluded([]);
    setConfirmed(false);
    setNotice("sending");
    try {
      const result = selected.length === 1
        ? await confirmPick(first.proposal, action, controller.signal)
        : await confirmPickBatch(selected.map(({ proposal }) => proposal), action, controller.signal);
      if (!stillCurrent(controller)) return;
      operation.current = null;
      setNotice(result.state === "acknowledged" ? "acknowledged" : "unknown");
    } finally {
      endWrite();
    }
  }

  return (
    <section className="authorized-orders-detail authorized-order-batch" aria-labelledby={title}>
      <div className="authorized-orders-detail__header">
        <div>
          <h3 id={title} ref={heading} tabIndex={-1}>{copy.title}</h3>
          {patient && <p className="pc-note"><bdi>{patient.name} · {patient.id}</bdi></p>}
        </div>
        <Button disabled={notice === "sending"} onClick={() => close(true)}>{copy.close}</Button>
      </div>
      {reviewing ? <p role="status" className="pc-note">{copy.loading}</p> : <>
        {notice ? <>
          <p ref={feedback} tabIndex={-1} role={notice === "unknown" ? "alert" : "status"} className="pc-note">
            {copy[notice]}
          </p>
          {notice !== "sending" && <div><Button variant="primary" onClick={() => void checkOrders()}>{copy.recheck}</Button></div>}
        </> : <>
          <div className="authorized-orders-detail__header">
            <label className="pc-field">
              <span className="pc-field__label">{copy.action}</span>
              <select value={action} disabled={busy} onChange={(event) => {
                setAction(event.target.value === "submit" ? "submit" : "create");
                setIncluded([]);
                setConfirmed(false);
              }}>
                <option value="create">{copy.createAction}</option>
                <option value="submit">{copy.submitAction}</option>
              </select>
            </label>
            <Button variant="ghost" disabled={busy} onClick={() => void checkOrders()}>{copy.recheck}</Button>
          </div>
          <p className="pc-note">{action === "create" ? copy.createHint : copy.submitHint}</p>
        </>}
        <div className="pharmacy-table-wrap">
          <table className="pharmacy-table shared-prescriptions-table" role="table">
            <caption className="shell-sr-only">{copy.title}</caption>
            <thead role="rowgroup"><tr role="row">
              <th scope="col">{copy.order}</th>
              <th scope="col">{copy.status}</th>
              <th scope="col">{copy.warehouse}</th>
              {!notice && <th scope="col">{copy.include}</th>}
            </tr></thead>
            <tbody role="rowgroup">{rows.map((entry) => {
              const { row } = entry;
              const proposal = "order" in entry ? entry.proposal : null;
              const allocation = proposal ?? entry.allocation;
              const request = row.request;
              const isChecking = checking?.request === request;
              const warehouse = "order" in entry ? entry.warehouse ?? proposal?.warehouse ?? "" : "";
              const warehouseLots = entry.preview?.lotBalances.find((balance) => balance.warehouse === warehouse)?.lots;
              const hasEligibleLot = entry.preview?.lotBalances.some(({ lots }) =>
                lots?.some((lot) => lot.pickable_qty >= (entry.preview?.quantity ?? 0)));
              return <tr key={request} role="row">
                <th scope="row" role="rowheader" data-label={copy.order}>
                  <div>
                    <bdi>{request}</bdi><p className="pc-note"><bdi>{row.medication}</bdi></p>
                    <p className="pc-note">{copy.itemCode}: <bdi>{row.item_code}</bdi></p>
                    <p className="pc-note">{copy.company}: <bdi>{row.company}</bdi></p>
                    {"order" in entry && <p className="pc-note"><bdi>{entry.order.quantity} {entry.order.stock_uom}</bdi></p>}
                  </div>
                </th>
                <td role="cell" data-label={copy.status}>
                  <div>
                    {notice && entry.preview ? copy.recheckRow : "reason" in entry ? copy[entry.reason] : notice ? copy.recheckRow : isChecking ?
                      <span role="status">{copy.checkingWarehouse}</span> : proposal?.state === "draft" ?
                        (blocked(attempted.get(entry.attemptKey), "submit") ? copy.blocked : copy.draft) :
                        action === "submit" ? copy.needsDraft : proposal ? copy.ready :
                          entry.failed ? copy.pending : entry.preview && !hasEligibleLot ? copy.noEligibleLot :
                            entry.preview && warehouse ? copy.chooseLot : copy.chooseWarehouse}
                    {proposal?.pick && <p className="pc-note"><bdi>{proposal.pick}</bdi></p>}
                    {allocation?.batch_no && <dl className="pick-lot-preview__facts">
                      <PickLotAllocation batchNo={allocation.batch_no} expiryDate={allocation.expiry_date} />
                    </dl>}
                  </div>
                </td>
                <td role="cell" data-label={copy.warehouse}>
                  {!notice && (entry.preview || ("order" in entry && action === "create" && entry.warehouses.length > 0)) ? (
                    <div className="pick-lot-controls">
                      {entry.preview && <PickLotPreview balances={entry.preview.lotBalances}
                        quantity={entry.preview.quantity} stockUom={entry.preview.stockUom} />}
                      {"order" in entry && action === "create" && <div className="pc-field">
                        <select aria-label={copy.warehouseFor(request)} disabled={busy}
                          value={isChecking ? checking.warehouse : warehouse}
                          onChange={(event) => selectWarehouse(entry, event.target.value)}>
                          <option value="" disabled>{copy.chooseWarehouse}</option>
                          {entry.preview ? entry.preview.lotBalances.map(({ warehouse, lots }) =>
                            <option key={warehouse} value={warehouse}
                              disabled={!lots?.some((lot) => lot.pickable_qty >= entry.order.quantity)}>{warehouse}</option>) :
                            entry.warehouses.map((warehouse) => <option key={warehouse}>{warehouse}</option>)}
                        </select>
                        {warehouseLots && <PickLotSelect lots={warehouseLots} quantity={entry.order.quantity} disabled={busy}
                          label={copy.lotFor(request)} value={entry.batchNo ?? ""}
                          change={(batch) => void checkPick(entry, warehouse, batch)} />}
                      </div>}
                    </div>
                  ) : proposal && <bdi>{proposal.warehouse}</bdi>}
                </td>
                {!notice && <td role="cell" data-label={copy.include}>
                  {readyRequests.has(request) && <label className="delivery-items__printed authorized-order-batch__checkbox">
                    <input type="checkbox" aria-label={copy.includeOrder(request)} checked={included.includes(request)}
                      disabled={busy} onChange={(event) => {
                        const checked = event.target.checked;
                        setIncluded((previous) => checked ? [...previous, request] : previous.filter((name) => name !== request));
                        setConfirmed(false);
                      }} />
                  </label>}
                </td>}
              </tr>;
            })}</tbody>
          </table>
        </div>
        {!notice && <>
          <div className="authorized-orders-detail__header">
            <p role="status" className="pc-note">{copy.count(selected.length)}</p>
            <Button disabled={locked || ready.length === 0}
              onClick={() => {
                setIncluded(allIncluded ? [] : [...readyRequests]);
                setConfirmed(false);
              }}>
              {allIncluded ? copy.clearAll : copy.selectAll}
            </Button>
          </div>
          {combinedShortage ? <p role="alert">{copy.combinedShortage}</p> :
            sharesStock && <p className="pc-note" role="status">{copy.combinedStock}</p>}
          <label className="delivery-items__printed authorized-order-batch__confirmation">
            <input type="checkbox" checked={confirmed} disabled={locked || selected.length === 0 || combinedShortage}
              onChange={(event) => setConfirmed(event.target.checked)} />
            <span>{action === "create" ? copy.confirmUnits : copy.confirmPicked}</span>
          </label>
          <div>
            <Button variant="primary" disabled={locked || selected.length === 0 || !confirmed || combinedShortage} onClick={() => void write()}>
              {action === "create" ? (selected.length === 1 ? copy.createOne : copy.createAction) :
                (selected.length === 1 ? copy.submitOne : copy.submitAction)}
            </Button>
          </div>
        </>}
      </>}
    </section>
  );
}

import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import {
  AUTHORIZED_ORDER_PAGE_SIZE, confirmPick, confirmPickRecovery, readAuthorizedOrders, reviewAuthorizedOrder,
  reviewPick, reviewPickRecovery, reviewPreparation, reviewTargetOrder,
  type AuthorizedOrderRow, type PickAction, type PickProposal, type PickRecovery,
} from "../../transport/native/authorizedOrders";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import { StatePanel } from "../../ui/StatePanel";
import { authorizedOrderBatchCopy } from "./authorized-order-batch-copy";
import { NativeAuthorizedOrderBatch } from "./NativeAuthorizedOrderBatch";
import { type LotBalance, PickLotAllocation, PickLotPreview, PickLotSelect, trackedLotBalances } from "./PickLotPreview";

type Loading = { state: "loading" };
type PageView = { offset: number } & (Loading | Awaited<ReturnType<typeof readAuthorizedOrders>>);
type DetailRow = Pick<AuthorizedOrderRow, "request" | "version"> & Partial<AuthorizedOrderRow>;
type DetailView = { row: DetailRow; attemptKey?: string } & (Loading | Awaited<ReturnType<typeof reviewAuthorizedOrder>>);
type Order = Extract<DetailView, { state: "ready" }>["order"];
type PreparationView = Loading | Awaited<ReturnType<typeof reviewPreparation>>;
type PickView = Loading | Awaited<ReturnType<typeof reviewPick>>;
type WriteNotice = "sending" | "acknowledged" | "unknown";
type RecoveryView = { state: "ready"; proposal: PickRecovery; key: string } |
  { state: "loading" | "unavailable" | "attempted" | WriteNotice };
type PrescriptionTarget = { request: string; version: string };
const isTabHidden = () => document.visibilityState === "hidden";
const pickCopy = "authorizedOrders.picking";
const recoveryCopy = "authorizedOrders.recovery";

export function NativeAuthorizedOrders({ target, clearTarget }: {
  target?: PrescriptionTarget;
  clearTarget?: () => void;
} = {}) {
  const { t, i18n } = useTranslation();
  const batchCopy = authorizedOrderBatchCopy(i18n.language);
  const [view, setView] = useState<PageView | null>(null);
  const [detail, setDetail] = useState<DetailView | null>(null);
  const [preparation, setPreparation] = useState<PreparationView | null>(null);
  const [warehouse, setWarehouse] = useState("");
  const [batchNo, setBatchNo] = useState("");
  const [pick, setPick] = useState<PickView | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [writeNotice, setWriteNotice] = useState<WriteNotice | null>(null);
  const [recovery, setRecovery] = useState<RecoveryView | null>(null);
  const [batchSelection, setBatchSelection] = useState<string[]>([]);
  const [batch, setBatch] = useState<{ rows: AuthorizedOrderRow[]; isCurrent: () => boolean } | null>(null);
  const [batchSending, setBatchSending] = useState(false);
  const batchWriting = useRef(false);
  const pageContext = useRef<(() => boolean) | null>(null);
  const batchTrigger = useRef<HTMLButtonElement | null>(null);
  const restoreBatchFocus = useRef(false);
  const pageRequest = useRef<AbortController | null>(null);
  const detailRequest = useRef<AbortController | null>(null);
  const preparationRequest = useRef<AbortController | null>(null);
  const pickRequest = useRef<AbortController | null>(null);
  // Only opaque, session-local request keys and attempted actions survive tab hide.
  const attemptSecret = useRef<Promise<CryptoKey> | null>(null);
  const attempted = useRef(new Map<string, Set<PickAction>>());
  const recoveryAttempts = useRef(new Set<string>());
  const detailTrigger = useRef<HTMLButtonElement | null>(null);
  const detailHeading = useRef<HTMLHeadingElement>(null);
  const pickHeading = useRef<HTMLHeadingElement>(null);
  const writeFeedback = useRef<HTMLParagraphElement>(null);
  const recoveryFocus = useRef<HTMLHeadingElement | HTMLParagraphElement | null>(null);
  const clearTargetRef = useRef(clearTarget);
  clearTargetRef.current = clearTarget;
  const mounted = useRef(false);
  const detailId = useId();
  const selectedRequest = detail?.row.request;
  const attemptKey = detail?.attemptKey;
  const orderAttempts = attemptKey ? attempted.current.get(attemptKey) : undefined;
  const hasAttempt = Boolean(orderAttempts?.size);

  function clearPicking() {
    setWarehouse("");
    setBatchNo("");
    setPick(null);
    setConfirmed(false);
    setWriteNotice(null);
    setRecovery(null);
  }

  function clearBatch(restoreFocus = false) {
    restoreBatchFocus.current = restoreFocus;
    setBatch(null);
    if (!restoreFocus) {
      setBatchSelection([]);
      batchTrigger.current = null;
    }
  }

  async function signAttempt(request: string): Promise<string | undefined> {
    try {
      const subtle = globalThis.crypto.subtle;
      attemptSecret.current ??= subtle.generateKey({ name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
      const key = await attemptSecret.current;
      const tag = await subtle.sign("HMAC", key, new TextEncoder().encode(request));
      return Array.from(new Uint8Array(tag), (byte) => byte.toString(16).padStart(2, "0")).join("");
    } catch {
      // Keep read-only review available. No writes without attempt tracking.
      return undefined;
    }
  }

  useEffect(() => {
    const cancel = () => {
      pageRequest.current?.abort();
      pageRequest.current = null;
      detailRequest.current?.abort();
      detailRequest.current = null;
      preparationRequest.current?.abort();
      preparationRequest.current = null;
      pickRequest.current?.abort();
      pickRequest.current = null;
      detailTrigger.current = null;
    };
    const onVisibilityChange = () => {
      if (!isTabHidden()) return;
      cancel();
      setView(null);
      setDetail(null);
      setPreparation(null);
      clearPicking();
      clearBatch();
      pageContext.current = null;
      clearTargetRef.current?.();
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      document.removeEventListener("visibilitychange", onVisibilityChange);
      cancel();
      attempted.current.clear();
      recoveryAttempts.current.clear();
      attemptSecret.current = null;
    };
  }, []);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      // Defer past StrictMode's immediate remount; a real unmount drops the target.
      queueMicrotask(() => { if (!mounted.current) clearTargetRef.current?.(); });
    };
  }, []);

  const targetRequest = target?.request;
  const targetVersion = target?.version;
  useEffect(() => {
    if (!targetRequest || !targetVersion) return;
    if (isTabHidden()) {
      clearTargetRef.current?.();
      return;
    }
    const controller = new AbortController();
    let cancelled = false;
    // Defer past StrictMode's setup/cleanup/setup pass so one read is sent.
    queueMicrotask(() => {
      if (cancelled || controller.signal.aborted) return;
      if (isTabHidden()) {
        clearTargetRef.current?.();
        return;
      }
      const isCurrent = captureClinicRequestContext();
      pageRequest.current?.abort();
      pageRequest.current = null;
      detailRequest.current?.abort();
      preparationRequest.current?.abort();
      preparationRequest.current = null;
      pickRequest.current?.abort();
      pickRequest.current = null;
      clearPicking();
      clearBatch();
      pageContext.current = null;
      setPreparation(null);
      setView(null);
      detailRequest.current = controller;
      detailTrigger.current = null;
      setDetail({ state: "loading", row: { request: targetRequest, version: targetVersion } });
      void (async () => {
        const result = await reviewTargetOrder({ request: targetRequest, version: targetVersion }, controller.signal);
        if (detailRequest.current !== controller) return;
        let attemptKey: string | undefined;
        if (result.state === "ready" && isCurrent() && !isTabHidden()) attemptKey = await signAttempt(targetRequest);
        if (detailRequest.current !== controller) return;
        detailRequest.current = null;
        const row = result.state === "ready" ? {
          request: result.order.request, version: result.order.version, company: result.order.company,
          medication: result.order.medication, item_code: result.order.item_code,
        } : { request: targetRequest, version: targetVersion };
        setDetail(isCurrent() && !isTabHidden() ? { ...result, row, attemptKey } : null);
        clearTargetRef.current?.();
      })();
    });
    return () => {
      cancelled = true;
      controller.abort();
      if (detailRequest.current === controller) detailRequest.current = null;
    };
  }, [targetRequest, targetVersion]);

  useEffect(() => {
    if (selectedRequest) detailHeading.current?.focus();
  }, [selectedRequest]);
  useEffect(() => {
    if (pick?.state === "ready") pickHeading.current?.focus();
  }, [pick]);
  useEffect(() => {
    if (writeNotice) writeFeedback.current?.focus();
  }, [writeNotice]);
  useEffect(() => {
    if (recovery && recovery.state !== "loading") recoveryFocus.current?.focus();
  }, [recovery]);
  useEffect(() => {
    if (!batch && restoreBatchFocus.current) {
      restoreBatchFocus.current = false;
      batchTrigger.current?.focus();
      batchTrigger.current = null;
    }
  }, [batch]);
  function closeReview(restoreFocus: boolean) {
    detailRequest.current?.abort();
    detailRequest.current = null;
    preparationRequest.current?.abort();
    preparationRequest.current = null;
    pickRequest.current?.abort();
    pickRequest.current = null;
    clearPicking();
    setPreparation(null);
    setDetail(null);
    clearTargetRef.current?.();
    if (restoreFocus) detailTrigger.current?.focus();
    detailTrigger.current = null;
  }

  async function load(offset: number) {
    if (pageRequest.current || batchWriting.current || isTabHidden()) return;
    closeReview(false);
    clearBatch();
    const controller = new AbortController();
    const isCurrent = captureClinicRequestContext();
    pageContext.current = isCurrent;
    pageRequest.current = controller;
    setView({ state: "loading", offset });
    const result = await readAuthorizedOrders(offset, controller.signal);
    if (pageRequest.current !== controller) return;
    pageRequest.current = null;
    setView(isCurrent() && !isTabHidden() ? { ...result, offset } : null);
  }

  async function review(row: AuthorizedOrderRow, trigger: HTMLButtonElement) {
    if (pageRequest.current || batchWriting.current || isTabHidden() || !pageContext.current?.() || selectedRequest === row.request) return;
    clearBatch();
    closeReview(false);
    const controller = new AbortController();
    const isCurrent = captureClinicRequestContext();
    detailRequest.current = controller;
    detailTrigger.current = trigger;
    setDetail({ state: "loading", row });
    const result = await reviewAuthorizedOrder(row, controller.signal);
    if (detailRequest.current !== controller) return;
    let attemptKey: string | undefined;
    if (result.state === "ready" && isCurrent() && !isTabHidden()) {
      attemptKey = await signAttempt(row.request);
      if (detailRequest.current !== controller) return;
    }
    if (detailRequest.current !== controller) return;
    detailRequest.current = null;
    setDetail(isCurrent() && !isTabHidden() ? { ...result, row, attemptKey } : null);
  }

  async function checkPreparation() {
    if (detail?.state !== "ready" || preparationRequest.current || pickRequest.current || isTabHidden()) return;
    const controller = new AbortController();
    const isCurrent = captureClinicRequestContext();
    preparationRequest.current = controller;
    clearPicking();
    setPreparation({ state: "loading" });
    const result = await reviewPreparation(detail.order, controller.signal);
    if (preparationRequest.current !== controller) return;
    preparationRequest.current = null;
    setPreparation(isCurrent() && !isTabHidden() ? result : null);
  }
  const prep = preparation?.state === "ready" ? preparation.preparation : null;
  const lotBalances = prep?.state === "unpicked" ? trackedLotBalances(prep.balances) : [];
  const eligible = prep?.state === "unpicked" && lotBalances.length === 0
    ? prep.balances.filter(({ actual_qty }) => actual_qty >= prep.quantity) : [];
  const warehouseLots = lotBalances.find((balance) => balance.warehouse === warehouse)?.lots;
  const selectedLot = warehouseLots?.find((lot) => lot.batch_no === batchNo && lot.pickable_qty >= (prep?.quantity ?? 0));
  const pickBusy = pick?.state === "loading" || recovery?.state === "loading" || recovery?.state === "sending";
  const prepBusy = preparation?.state === "loading";
  const recoveryAction = prep?.state === "draft" ? "delete" : prep?.state === "submitted" ? "cancel" : null;

  async function previewRecovery() {
    if (detail?.state !== "ready" || !recoveryAction || !attemptKey || recovery || pickRequest.current ||
        preparationRequest.current || isTabHidden()) return;
    const controller = new AbortController();
    const isCurrent = captureClinicRequestContext();
    pickRequest.current = controller;
    const inspected = pick?.state === "ready" ? pick.proposal : null;
    setPick(null);
    setConfirmed(false);
    setRecovery({ state: "loading" });
    const result = await reviewPickRecovery(detail.order, controller.signal);
    const proposal = result.state === "ready" && result.proposal.action === recoveryAction &&
      result.proposal.batch_no === (prep?.batch_no ?? null) &&
      (!inspected || (inspected.pick === result.proposal.pick &&
        inspected.pick_version === result.proposal.pick_version && inspected.warehouse === result.proposal.warehouse))
      ? result.proposal : null;
    const key = proposal && isCurrent() && !isTabHidden()
      ? await signAttempt(JSON.stringify(["pick-recovery", proposal.pick])) : undefined;
    if (pickRequest.current !== controller) return;
    pickRequest.current = null;
    if (!isCurrent() || isTabHidden()) {
      clearPicking();
      return;
    }
    setRecovery(!proposal || !key ? { state: "unavailable" } :
      recoveryAttempts.current.has(key) ? { state: "attempted" } : { state: "ready", proposal, key });
  }

  async function writeRecovery() {
    if (recovery?.state !== "ready" || recovery.proposal.action !== recoveryAction || !attemptKey ||
        pickRequest.current || preparationRequest.current || isTabHidden() || recoveryAttempts.current.has(recovery.key)) return;
    const controller = new AbortController();
    const isCurrent = captureClinicRequestContext();
    pickRequest.current = controller;
    recoveryAttempts.current.add(recovery.key);
    clearPicking();
    clearBatch();
    setPreparation(null);
    setRecovery({ state: "sending" });
    const result = await confirmPickRecovery(recovery.proposal, controller.signal);
    if (pickRequest.current !== controller) return;
    pickRequest.current = null;
    if (!isCurrent() || isTabHidden()) {
      setRecovery(null);
      return;
    }
    if (result.state === "acknowledged") {
      // A confirmed deletion frees the number for a new Pick List. An uncertain write keeps it blocked.
      if (recovery.proposal.action === "delete") recoveryAttempts.current.delete(recovery.key);
      attempted.current.delete(attemptKey);
      clearBatch();
    }
    setRecovery({ state: result.state === "acknowledged" ? "acknowledged" : "unknown" });
  }

  async function previewPick() {
    if (detail?.state !== "ready" || !prep || prep.state === "manual_review" ||
        pickRequest.current || preparationRequest.current || isTabHidden()) return;
    const selected = prep.state === "unpicked" ? warehouse : null;
    const batch = prep.state === "unpicked" ? selectedLot?.batch_no : prep.batch_no;
    if (prep.state === "unpicked" && (!attemptKey || hasAttempt || (lotBalances.length > 0
      ? batch === undefined : !eligible.some(({ warehouse }) => warehouse === selected)))) return;
    const controller = new AbortController();
    const isCurrent = captureClinicRequestContext();
    pickRequest.current = controller;
    setRecovery(null);
    setPick({ state: "loading" });
    setConfirmed(false);
    const result = await reviewPick(detail.order, selected, controller.signal, batch);
    if (pickRequest.current !== controller) return;
    pickRequest.current = null;
    if (!isCurrent() || isTabHidden()) {
      clearPicking();
      return;
    }
    if (prep.state === "draft" && result.state === "ready" && result.proposal.state === "submitted") {
      setPreparation({ state: "ready", preparation: { ...prep, state: "submitted" } });
    }
    setPick(prep.state === "submitted" && result.state === "ready" && result.proposal.state !== "submitted" ?
      { state: "stale" } : result);
  }
  async function writePick() {
    if (!attemptKey || pick?.state !== "ready" || !confirmed || preparationRequest.current || pickRequest.current || isTabHidden()) return;
    const { proposal } = pick;
    if (proposal.state === "submitted") return;
    const action = proposal.state === "unpicked" ? "create" : "submit";
    const actions = attempted.current.get(attemptKey) ?? new Set<PickAction>();
    if (action === "create" ? actions.size > 0 : actions.has("submit")) return;
    const controller = new AbortController();
    const isCurrent = captureClinicRequestContext();
    pickRequest.current = controller;
    actions.add(action);
    attempted.current.set(attemptKey, actions);
    clearPicking();
    setPreparation(null);
    setWriteNotice("sending");
    const result = await confirmPick(proposal, action, controller.signal);
    if (pickRequest.current !== controller) return;
    pickRequest.current = null;
    setWriteNotice(isCurrent() && !isTabHidden() ? result.state === "acknowledged" ? "acknowledged" : "unknown" : null);
  }

  const page = view?.state === "ready" ? view.page : null;
  const loading = view?.state === "loading";
  const canBatch = Boolean(page && page.items.length > 1);
  function openBatch(trigger: HTMLButtonElement) {
    const isCurrent = pageContext.current;
    if (!page || !isCurrent?.() || isTabHidden() || batch || batchWriting.current || pickRequest.current) return;
    const rows = page.items.filter(({ request }) => batchSelection.includes(request));
    if (rows.length < 2) return;
    closeReview(false);
    batchTrigger.current = trigger;
    setBatch({ rows, isCurrent });
  }

  const title = t("authorizedOrders.title");
  const columns = [
    ["request", t("sharedPrescriptions.request")], ["medication", t("sharedPrescriptions.medication")],
    ["item_code", t("pharmacy.code")], ["company", t("sharedPrescriptions.company")],
  ] as const;
  return (
    <Card title={title} hint={t("authorizedOrders.hint")} flush actions={
      <Button variant={view ? "secondary" : "primary"} aria-disabled={loading || batchSending}
        onClick={() => void load(view?.offset ?? 0)}>
        {t(view ? "authorizedOrders.refresh" : "authorizedOrders.load")}
      </Button>
    } footer={view && (
      <>
        <span role="status" className="pc-note">
          {t("sharedPrescriptions.page", { number: view.offset / AUTHORIZED_ORDER_PAGE_SIZE + 1 })}
        </span>
        <nav className="shared-prescriptions-pages" aria-label={t("authorizedOrders.pages")}>
          <Button disabled={view.offset === 0 || loading || batchSending}
            onClick={() => void load(view.offset - AUTHORIZED_ORDER_PAGE_SIZE)}>{t("sharedPrescriptions.previous")}</Button>
          <Button disabled={!page?.has_more || batchSending}
            onClick={() => void load(view.offset + AUTHORIZED_ORDER_PAGE_SIZE)}>{t("sharedPrescriptions.next")}</Button>
        </nav>
      </>
    )}>
      {loading && <StatePanel kind="loading" title={t("common.loading")} />}
      {view && view.state !== "ready" && view.state !== "loading" &&
        <StatePanel kind="error" title={t(`authorizedOrders.queue.${view.state}`)} />}
      {page?.manual_review && <p role="status" className="shared-prescriptions-note">{t("authorizedOrders.manual")}</p>}
      {page && !page.manual_review && page.items.length === 0 &&
        <p role="status" className="shared-prescriptions-note">{t("authorizedOrders.empty")}</p>}
      {canBatch && <div className="authorized-orders-detail">
        <div className="authorized-orders-detail__header">
          <div>
            <p className="pc-note">{batchCopy.queueHint}</p>
            <p className="pc-note" role="status">{batchCopy.queueCount(batchSelection.length)}</p>
          </div>
          <Button disabled={batchSelection.length < 2 || Boolean(batch) || batchSending || pickBusy || writeNotice === "sending"}
            onClick={(event) => openBatch(event.currentTarget)}>
            {batchCopy.review}
          </Button>
        </div>
      </div>}
      {page && page.items.length > 0 && (
        <div className="pharmacy-table-wrap">
          <table className="pharmacy-table shared-prescriptions-table" role="table">
            <caption className="shell-sr-only">{title}</caption>
            <thead role="rowgroup"><tr role="row">
              {canBatch && <th scope="col">{batchCopy.select}</th>}
              {columns.map(([key, label]) => <th key={key} scope="col">{label}</th>)}
              <th scope="col">{t("authorizedOrders.review")}</th>
            </tr></thead>
            <tbody role="rowgroup">
              {page.items.map((row) => <tr key={row.request} role="row">
                {canBatch && <td role="cell" data-label={batchCopy.select}>
                  <label className="delivery-items__printed authorized-order-batch__checkbox">
                    <input type="checkbox" aria-label={batchCopy.selectOrder(row.request)}
                      disabled={Boolean(batch) || batchSending} checked={batchSelection.includes(row.request)}
                      onChange={(event) => {
                        if (!pageContext.current?.() || isTabHidden()) return;
                        const checked = event.target.checked;
                        setBatchSelection((previous) => checked ? [...previous, row.request] : previous.filter((request) => request !== row.request));
                      }} />
                  </label>
                </td>}
                {columns.map(([key, label]) => key === "request"
                  ? <th key={key} scope="row" role="rowheader" data-label={label}><bdi>{row.request}</bdi></th>
                  : <td key={key} role="cell" data-label={label}><bdi>{row[key]}</bdi></td>)}
                <td role="cell" data-label={t("authorizedOrders.review")}>
                  <Button aria-label={t("authorizedOrders.reviewFor", { request: row.request })}
                     aria-expanded={selectedRequest === row.request} aria-controls={selectedRequest === row.request ? detailId : undefined}
                     aria-disabled={selectedRequest === row.request}
                     disabled={batchSending}
                    onClick={(event) => void review(row, event.currentTarget)}>
                    {t("authorizedOrders.review")}
                  </Button>
                </td>
              </tr>)}
            </tbody>
          </table>
        </div>
      )}
      {batch && <NativeAuthorizedOrderBatch candidates={batch.rows} language={i18n.language}
        isCurrent={batch.isCurrent} signAttempt={signAttempt} attempted={attempted.current}
        close={(restoreFocus) => clearBatch(restoreFocus && batch.isCurrent() && !isTabHidden())}
        expire={() => {
          clearBatch();
          pageContext.current = null;
          setView((current) => current && { state: "expired", offset: current.offset });
        }}
        startWrite={() => {
          if (batchWriting.current) return false;
          batchWriting.current = true;
          setBatchSending(true);
          return true;
        }}
        endWrite={() => {
          batchWriting.current = false;
          if (mounted.current) setBatchSending(false);
        }}
      />}
      {detail && (
        <section className="authorized-orders-detail" id={detailId} aria-labelledby={`${detailId}-heading`}>
          <div className="authorized-orders-detail__header">
            <div>
              <h3 id={`${detailId}-heading`} ref={detailHeading} tabIndex={-1}>{t("authorizedOrders.detail")}</h3>
              <p className="pc-note"><bdi>{detail.row.medication ? `${detail.row.request} · ${detail.row.medication}` : detail.row.request}</bdi></p>
            </div>
            <Button onClick={() => closeReview(true)}>{t("authorizedOrders.close")}</Button>
          </div>
          {detail.state === "loading" ? <StatePanel kind="loading" title={t("common.loading")} /> :
            detail.state === "ready" ? <>
              <OrderFacts order={detail.order} />
              {writeNotice && <p ref={writeFeedback} tabIndex={-1} role={writeNotice === "unknown" ? "alert" : "status"} className="pc-note">
                {t(`${pickCopy}.${writeNotice}`)}
              </p>}
              <div>
                <Button variant="secondary" aria-disabled={prepBusy || pickBusy || writeNotice === "sending"}
                  onClick={() => void checkPreparation()}>
                  {t((hasAttempt && writeNotice !== "sending") || recovery?.state === "acknowledged" ||
                    recovery?.state === "unknown" ? `${pickCopy}.recheck` : "authorizedOrders.preparation.check")}
                </Button>
              </div>
              {preparation && <PreparationResult result={preparation} lotBalances={lotBalances}
                showAllocation={pick?.state !== "ready"} />}
              {prep?.state === "unpicked" && (!attemptKey
                ? <p role="status">{t(`${pickCopy}.guardUnavailable`)}</p>
                : hasAttempt
                ? <p role="status">{t(`${pickCopy}.noRepeat`)}</p>
                : eligible.length === 0 && lotBalances.length === 0
                  ? prep.balances.length > 0 && <p className="pc-note">{t(`${pickCopy}.insufficient`)}</p>
                  : <>
                    <label className="pc-field">
                      <span className="pc-field__label">{t(`${pickCopy}.warehouse`)}</span>
                      <select value={warehouse} disabled={pickBusy} onChange={(event) => {
                        setWarehouse(event.target.value);
                        setBatchNo("");
                        setPick(null);
                        setConfirmed(false);
                      }}>
                        <option value="" disabled>{t(`${pickCopy}.chooseWarehouse`)}</option>
                        {lotBalances.length > 0 ? lotBalances.map(({ warehouse, lots }) =>
                          <option key={warehouse} value={warehouse}
                            disabled={!lots?.some((lot) => lot.pickable_qty >= prep.quantity)}>{warehouse}</option>) :
                          eligible.map(({ warehouse }) => <option key={warehouse} value={warehouse}>{warehouse}</option>)}
                      </select>
                    </label>
                    {warehouseLots && <PickLotSelect lots={warehouseLots} quantity={prep.quantity}
                      value={batchNo} disabled={pickBusy} change={(batch) => {
                        setBatchNo(batch);
                        setPick(null);
                        setConfirmed(false);
                      }} />}
                    <div><Button disabled={!warehouse || pickBusy || (lotBalances.length > 0 && !selectedLot)}
                      onClick={() => void previewPick()}>{t(`${pickCopy}.preview`)}</Button></div>
                  </>)}
              {(prep?.state === "draft" || prep?.state === "submitted") &&
                <div className="authorized-orders-detail__header">
                  <Button disabled={pickBusy} onClick={() => void previewPick()}>{t(`${pickCopy}.inspect`)}</Button>
                  {attemptKey && !recovery && <Button disabled={pickBusy} onClick={() => void previewRecovery()}>
                    {t(`${recoveryCopy}.review`)}
                  </Button>}
                </div>}
              {pick?.state === "loading" && <p role="status" className="pc-note">{t(`${pickCopy}.loading`)}</p>}
              {pick && pick.state !== "loading" && pick.state !== "ready" && <p role="alert">
                {t(`${pickCopy}.${pick.state === "stale" ? "stale" : "failed"}`)}
              </p>}
              {pick?.state === "ready" &&
                <section className="authorized-orders-detail__stock pc-stack" aria-labelledby={`${detailId}-pick`}>
                  <h3 id={`${detailId}-pick`} ref={pickHeading} tabIndex={-1}>{t(`${pickCopy}.title`)}</h3>
                  <PickFacts proposal={pick.proposal} />
                  <p className="pc-note">{t(`${pickCopy}.preparationOnly`)}</p>
                  {pick.proposal.state !== "submitted" && (!attemptKey
                    ? <p role="status">{t(`${pickCopy}.guardUnavailable`)}</p>
                    : (pick.proposal.state === "unpicked" ? hasAttempt : orderAttempts?.has("submit"))
                    ? <p role="status">{t(`${pickCopy}.noRepeat`)}</p>
                    : <>
                      <label className="delivery-items__printed">
                        <input type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />
                        <span>{t(`${pickCopy}.${pick.proposal.state === "unpicked" ? "confirmUnits" : "confirmPicked"}`)}</span>
                      </label>
                      <div><Button variant="primary" disabled={!confirmed} onClick={() => void writePick()}>
                        {t(`${pickCopy}.${pick.proposal.state === "unpicked" ? "save" : "submit"}`)}
                      </Button></div>
                    </>)}
                </section>}
              {recovery?.state === "ready" ?
                <PickRecoveryPanel proposal={recovery.proposal} headingId={`${detailId}-recovery`}
                  focus={(node) => { recoveryFocus.current = node; }} confirm={() => void writeRecovery()} /> :
                recovery && <p ref={(node) => { recoveryFocus.current = node; }} tabIndex={-1}
                  role={["unavailable", "attempted", "unknown"].includes(recovery.state) ? "alert" : "status"}
                  className="pc-note">{t(`${recoveryCopy}.${recovery.state}`)}</p>}
            </> :
              <StatePanel kind="error" title={t(`authorizedOrders.reviewState.${detail.state}`)} />}
        </section>
      )}
    </Card>
  );
}
function PickRecoveryPanel({ proposal, headingId, focus, confirm }: {
  proposal: PickRecovery;
  headingId: string;
  focus: (node: HTMLHeadingElement | null) => void;
  confirm: () => void;
}) {
  const { t } = useTranslation();
  const [checked, setChecked] = useState(false);
  const action = t(`${recoveryCopy}.${proposal.action}`);
  const facts: [string, string][] = [
    [`${pickCopy}.pickId`, proposal.pick],
    ["pharmacy.code", proposal.item_code],
    [`${pickCopy}.warehouse`, proposal.warehouse],
    [`${pickCopy}.quantity`, `${proposal.quantity} ${proposal.stock_uom}`],
  ];
  if (proposal.batch_no) facts.push([`${recoveryCopy}.lot`, proposal.batch_no]);
  return (
    <section className="authorized-orders-detail__stock pc-stack" aria-labelledby={headingId}>
      <h3 id={headingId} ref={focus} tabIndex={-1}>{action}</h3>
      <p className="pc-note">{t(`${recoveryCopy}.${proposal.action}Hint`)}</p>
      <dl className="authorized-orders-detail__facts">
        {facts.map(([label, value]) => <div key={label}><dt>{t(label)}</dt><dd><bdi>{value}</bdi></dd></div>)}
      </dl>
      <label className="delivery-items__printed">
        <input type="checkbox" checked={checked} onChange={(event) => setChecked(event.target.checked)} />
        <span>{t(`${recoveryCopy}.confirm`)}</span>
      </label>
      <div><Button variant="danger" disabled={!checked} onClick={confirm}>{action}</Button></div>
    </section>
  );
}

function PickFacts({ proposal }: { proposal: PickProposal }) {
  const { t } = useTranslation();
  const facts: [string, string][] = [
    ["sharedPrescriptions.company", proposal.company],
    ["sharedPrescriptions.request", proposal.request],
    ["pharmacy.code", proposal.item_code],
    [`${pickCopy}.quantity`, `${proposal.quantity} ${proposal.stock_uom}`],
    [`${pickCopy}.warehouse`, proposal.warehouse],
  ];
  if (proposal.pick) facts.push([`${pickCopy}.pickId`, proposal.pick]);
  return <>
    <p><strong>{t(`${pickCopy}.${proposal.state}`)}</strong></p>
    <dl className="authorized-orders-detail__facts">
      {facts.map(([label, value]) => <div key={label}><dt>{t(label)}</dt><dd><bdi>{value}</bdi></dd></div>)}
      <PickLotAllocation batchNo={proposal.batch_no} expiryDate={proposal.expiry_date} />
    </dl>
  </>;
}
function PreparationResult({ result, lotBalances, showAllocation }: {
  result: PreparationView;
  lotBalances: LotBalance[];
  showAllocation: boolean;
}) {
  const { t } = useTranslation();
  if (result.state === "loading") {
    return <p className="pc-note" role="status">{t("authorizedOrders.preparation.loading")}</p>;
  }
  if (result.state !== "ready") {
    const message = result.state === "stale" || result.state === "expired" ? result.state : "failed";
    return <p role="alert">{t(`authorizedOrders.preparation.${message}`)}</p>;
  }
  const { state, balances, stock_uom, batch_no, expiry_date } = result.preparation;
  return <>
    <p role="status">
      <strong>{t(`authorizedOrders.preparation.${state}`)}</strong>
      {state === "unpicked" && balances.length === 0 && <> {t("authorizedOrders.preparation.empty")}</>}
    </p>
    {showAllocation && batch_no && <dl className="authorized-orders-detail__facts">
      <PickLotAllocation batchNo={batch_no} expiryDate={expiry_date} />
    </dl>}
    {state === "unpicked" && (lotBalances.length > 0 ?
      <PickLotPreview balances={lotBalances} quantity={result.preparation.quantity} stockUom={stock_uom} /> : <>
      {balances.length > 0 && <>
        <p><strong>{t("authorizedOrders.preparation.actualStock")}</strong></p>
        <dl className="authorized-orders-detail__facts">
          {balances.map(({ warehouse, actual_qty }) => (
            <div key={warehouse}><dt><bdi>{warehouse}</bdi></dt><dd><bdi>{actual_qty} {stock_uom}</bdi></dd></div>
          ))}
        </dl>
      </>}
      <p className="pc-note">{t("authorizedOrders.preparation.notReserved")}</p>
    </>)}
  </>;
}

function OrderFacts({ order }: { order: Order }) {
  const { t } = useTranslation();
  const fields = [
    ["patient_name", "authorizedOrders.patientName"], ["patient", "authorizedOrders.patient"],
    ["company", "sharedPrescriptions.company"], ["item_code", "pharmacy.code"],
    ["version", "dispensingReview.version"], ["quantity", "authorizedOrders.quantity"],
    ["dosage", "authorizedOrders.dosage"], ["dosage_form", "authorizedOrders.form"], ["period", "authorizedOrders.period"],
  ] as const;
  return <>
    <dl className="authorized-orders-detail__facts">
      {fields.map(([key, label]) => <div key={key}><dt>{t(label)}</dt><dd><bdi>{order[key]}</bdi></dd></div>)}
      <div className="authorized-orders-detail__instructions">
        <dt>{t("authorizedOrders.instructions")}</dt>
        <dd><bdi>{order.comment?.trim() ? order.comment : t("authorizedOrders.noInstructions")}</bdi></dd>
      </div>
    </dl>
    <dl className="authorized-orders-detail__stock">
      <div><dt>{t("authorizedOrders.stockUom")}</dt><dd><bdi>{order.stock_uom}</bdi></dd></div>
    </dl>
    <p className="pc-note">{t("authorizedOrders.noConversion")}</p>
  </>;
}

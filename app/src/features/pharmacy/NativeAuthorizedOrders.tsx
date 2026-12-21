import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import {
  AUTHORIZED_ORDER_PAGE_SIZE, readAuthorizedOrders, reviewAuthorizedOrder, reviewPreparation, type AuthorizedOrderRow,
} from "../../transport/native/authorizedOrders";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import { StatePanel } from "../../ui/StatePanel";

type Loading = { state: "loading" };
type PageView = { offset: number } & (Loading | Awaited<ReturnType<typeof readAuthorizedOrders>>);
type DetailView = { row: AuthorizedOrderRow } & (Loading | Awaited<ReturnType<typeof reviewAuthorizedOrder>>);
type Order = Extract<DetailView, { state: "ready" }>["order"];
type PreparationView = Loading | Awaited<ReturnType<typeof reviewPreparation>>;

const isTabHidden = () => document.visibilityState === "hidden";

export function NativeAuthorizedOrders() {
  const { t } = useTranslation();
  const [view, setView] = useState<PageView | null>(null);
  const [detail, setDetail] = useState<DetailView | null>(null);
  const [preparation, setPreparation] = useState<PreparationView | null>(null);
  const pageRequest = useRef<AbortController | null>(null);
  const detailRequest = useRef<AbortController | null>(null);
  const preparationRequest = useRef<AbortController | null>(null);
  const detailTrigger = useRef<HTMLButtonElement | null>(null);
  const detailHeading = useRef<HTMLHeadingElement>(null);
  const detailId = useId();
  const selectedRequest = detail?.row.request;

  useEffect(() => {
    const cancel = () => {
      pageRequest.current?.abort();
      pageRequest.current = null;
      detailRequest.current?.abort();
      detailRequest.current = null;
      preparationRequest.current?.abort();
      preparationRequest.current = null;
      detailTrigger.current = null;
    };
    const onVisibilityChange = () => {
      if (!isTabHidden()) return;
      cancel();
      setView(null);
      setDetail(null);
      setPreparation(null);
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      document.removeEventListener("visibilitychange", onVisibilityChange);
      cancel();
    };
  }, []);

  useEffect(() => {
    if (selectedRequest) detailHeading.current?.focus();
  }, [selectedRequest]);

  function closeReview(restoreFocus: boolean) {
    detailRequest.current?.abort();
    detailRequest.current = null;
    preparationRequest.current?.abort();
    preparationRequest.current = null;
    setPreparation(null);
    setDetail(null);
    if (restoreFocus) detailTrigger.current?.focus();
    detailTrigger.current = null;
  }

  async function load(offset: number) {
    if (pageRequest.current || isTabHidden()) return;
    closeReview(false);
    const controller = new AbortController();
    const isCurrent = captureClinicRequestContext();
    pageRequest.current = controller;
    setView({ state: "loading", offset });
    const result = await readAuthorizedOrders(offset, controller.signal);
    if (pageRequest.current !== controller) return;
    pageRequest.current = null;
    setView(isCurrent() && !isTabHidden() ? { ...result, offset } : null);
  }

  async function review(row: AuthorizedOrderRow, trigger: HTMLButtonElement) {
    if (pageRequest.current || isTabHidden() || selectedRequest === row.request) return;
    closeReview(false);
    const controller = new AbortController();
    const isCurrent = captureClinicRequestContext();
    detailRequest.current = controller;
    detailTrigger.current = trigger;
    setDetail({ state: "loading", row });
    const result = await reviewAuthorizedOrder(row, controller.signal);
    if (detailRequest.current !== controller) return;
    detailRequest.current = null;
    setDetail(isCurrent() && !isTabHidden() ? { ...result, row } : null);
  }

  async function checkPreparation() {
    if (detail?.state !== "ready" || preparationRequest.current || isTabHidden()) return;
    const controller = new AbortController();
    const isCurrent = captureClinicRequestContext();
    preparationRequest.current = controller;
    setPreparation({ state: "loading" });
    const result = await reviewPreparation(detail.order, controller.signal);
    if (preparationRequest.current !== controller) return;
    preparationRequest.current = null;
    setPreparation(isCurrent() && !isTabHidden() ? result : null);
  }

  const page = view?.state === "ready" ? view.page : null;
  const loading = view?.state === "loading";
  const title = t("authorizedOrders.title");
  const columns = [
    ["request", t("sharedPrescriptions.request")], ["medication", t("sharedPrescriptions.medication")],
    ["item_code", t("pharmacy.code")], ["company", t("sharedPrescriptions.company")],
  ] as const;
  return (
    <Card title={title} hint={t("authorizedOrders.hint")} flush actions={
      <Button variant={view ? "secondary" : "primary"} aria-disabled={loading}
        onClick={() => void load(view?.offset ?? 0)}>
        {t(view ? "authorizedOrders.refresh" : "authorizedOrders.load")}
      </Button>
    } footer={view && (
      <>
        <span role="status" className="pc-note">
          {t("sharedPrescriptions.page", { number: view.offset / AUTHORIZED_ORDER_PAGE_SIZE + 1 })}
        </span>
        <nav className="shared-prescriptions-pages" aria-label={t("authorizedOrders.pages")}>
          <Button disabled={view.offset === 0 || loading}
            onClick={() => void load(view.offset - AUTHORIZED_ORDER_PAGE_SIZE)}>{t("sharedPrescriptions.previous")}</Button>
          <Button disabled={!page?.has_more}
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
      {page && page.items.length > 0 && (
        <div className="pharmacy-table-wrap">
          <table className="pharmacy-table shared-prescriptions-table" role="table">
            <caption className="shell-sr-only">{title}</caption>
            <thead role="rowgroup"><tr role="row">
              {columns.map(([key, label]) => <th key={key} scope="col">{label}</th>)}
              <th scope="col">{t("authorizedOrders.review")}</th>
            </tr></thead>
            <tbody role="rowgroup">
              {page.items.map((row) => <tr key={row.request} role="row">
                {columns.map(([key, label]) => key === "request"
                  ? <th key={key} scope="row" role="rowheader" data-label={label}><bdi>{row.request}</bdi></th>
                  : <td key={key} role="cell" data-label={label}><bdi>{row[key]}</bdi></td>)}
                <td role="cell" data-label={t("authorizedOrders.review")}>
                  <Button aria-label={t("authorizedOrders.reviewFor", { request: row.request })}
                    aria-expanded={selectedRequest === row.request} aria-controls={selectedRequest === row.request ? detailId : undefined}
                    aria-disabled={selectedRequest === row.request}
                    onClick={(event) => void review(row, event.currentTarget)}>
                    {t("authorizedOrders.review")}
                  </Button>
                </td>
              </tr>)}
            </tbody>
          </table>
        </div>
      )}
      {detail && (
        <section className="authorized-orders-detail" id={detailId} aria-labelledby={`${detailId}-heading`}>
          <div className="authorized-orders-detail__header">
            <div>
              <h3 id={`${detailId}-heading`} ref={detailHeading} tabIndex={-1}>{t("authorizedOrders.detail")}</h3>
              <p className="pc-note"><bdi>{detail.row.request} · {detail.row.medication}</bdi></p>
            </div>
            <Button onClick={() => closeReview(true)}>{t("authorizedOrders.close")}</Button>
          </div>
          {detail.state === "loading" ? <StatePanel kind="loading" title={t("common.loading")} /> :
            detail.state === "ready" ? <>
              <OrderFacts order={detail.order} />
              <div>
                <Button variant="secondary" aria-disabled={preparation?.state === "loading"}
                  onClick={() => void checkPreparation()}>{t("authorizedOrders.preparation.check")}</Button>
              </div>
              {preparation && <PreparationResult result={preparation} />}
            </> :
              <StatePanel kind="error" title={t(`authorizedOrders.reviewState.${detail.state}`)} />}
        </section>
      )}
    </Card>
  );
}

function PreparationResult({ result }: { result: PreparationView }) {
  const { t } = useTranslation();
  if (result.state === "loading") {
    return <p className="pc-note" role="status">{t("authorizedOrders.preparation.loading")}</p>;
  }
  if (result.state !== "ready") {
    const message = result.state === "stale" || result.state === "expired" ? result.state : "failed";
    return <p role="alert">{t(`authorizedOrders.preparation.${message}`)}</p>;
  }
  const { state, balances, stock_uom } = result.preparation;
  return <>
    <p role="status">
      <strong>{t(`authorizedOrders.preparation.${state}`)}</strong>
      {state === "unpicked" && balances.length === 0 && <> {t("authorizedOrders.preparation.empty")}</>}
    </p>
    {state === "unpicked" && <>
      {balances.length > 0 && <>
        <p><strong>{t("authorizedOrders.preparation.actualStock")}</strong></p>
        <dl className="authorized-orders-detail__facts">
          {balances.map(({ warehouse, actual_qty }) => (
            <div key={warehouse}><dt><bdi>{warehouse}</bdi></dt><dd><bdi>{actual_qty} {stock_uom}</bdi></dd></div>
          ))}
        </dl>
      </>}
      <p className="pc-note">{t("authorizedOrders.preparation.notReserved")}</p>
    </>}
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

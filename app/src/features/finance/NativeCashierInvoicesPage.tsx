import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { Card, DataTable, PageHeader } from "../../design/components";
import { useLocale } from "../../i18n/LocaleProvider";
import {
  isPayableInvoiceStatus,
  listNativePayableInvoices,
  PAYABLE_INVOICE_PAGE_SIZE,
  PayableInvoiceReadError,
} from "../../transport/native/payable-invoice";
import {
  getNativePostedInvoiceDetail,
  NativePostedInvoiceError,
  type NativePostedInvoiceDetail,
} from "../../transport/native/posted-invoice";
import { useCapabilities } from "../shell/CapabilityProvider";
import { CashierPrivateBillingHandoff, PRIVATE_BILLING_HANDOFF_QUERY } from "./CashierPrivateBillingHandoff";
import { CashierPostedCharges } from "./CashierPostedCharges";
import { InvoiceSubmitForm, PostedInvoiceDetails } from "./finance-write";
import { postedInvoicePaymentLink } from "./posted-invoice-payment";

type InvoiceListResult =
  | Awaited<ReturnType<typeof listNativePayableInvoices>>
  | "permission"
  | "unavailable";

export function NativeCashierInvoicesPage() {
  const { t } = useTranslation();
  const { locale } = useLocale();
  const [params] = useSearchParams();
  const { status, session, authGeneration } = useSession();
  const { get } = useCapabilities();
  const canRead =
    status === "authenticated" &&
    session?.mode === "live" &&
    session.user.roles[0] === "CAS";

  if (params.get("view") === "billing-handoff") return <CashierPrivateBillingHandoff />;

  return (
    <div data-surface="CAS-02" data-testid="invoices-page">
      <PageHeader
        breadcrumb={
          <>
            <Link to={ROUTES.home}>{t("inventoryRead.home")}</Link>
            <span aria-hidden="true">/</span>
            <span>CAS-02</span>
          </>
        }
        eyebrow={t("inventoryRead.source")}
        title={t("nav.invoices")}
        actions={canRead && session?.user.roles.length === 1 ? (
          <Link
            className="pc-button pc-button--secondary"
            to={`${ROUTES.invoices}${PRIVATE_BILLING_HANDOFF_QUERY}`}
          >
            {locale === "th" ? "คิวส่งต่อข้อมูลค่าบริการ" : "Billing handoff queue"}
          </Link>
        ) : undefined}
      />
      <div className="pc-page__body">
        {canRead ? (
          <>
            <OutstandingInvoices key={authGeneration} />
            {get("write.invoice.submit") === "enabled" ? (
              <InvoiceSubmitForm key={`submit:${authGeneration}`} />
            ) : null}
          </>
        ) : (
          <Card title={t("nativePayment.invoices")}>
            {status === "loading" ? (
              <p role="status" className="pc-note">
                {t("common.loading")}
              </p>
            ) : (
              <p role="alert" className="pc-error">
                {t(
                  status === "error"
                    ? "common.unavailable"
                    : "nativePayment.permission",
                )}
              </p>
            )}
          </Card>
        )}
      </div>
    </div>
  );
}

function OutstandingInvoices() {
  const { t } = useTranslation();
  const { locale } = useLocale();
  const { session, authGeneration } = useSession();
  const [offset, setOffset] = useState(0);
  const [result, setResult] = useState<InvoiceListResult | null>(null);
  const [detail, setDetail] = useState<
    | { status: "loading" | "denied" | "unavailable" }
    | { status: "ready"; invoice: NativePostedInvoiceDetail }
    | null
  >(null);
  const detailRequest = useRef<AbortController | null>(null);
  useEffect(() => () => detailRequest.current?.abort(), []);

  useEffect(() => {
    const controller = new AbortController();
    void listNativePayableInvoices({ offset }, controller.signal).then(
      (page) => {
        if (!controller.signal.aborted) setResult(page);
      },
      (error: unknown) => {
        if (!controller.signal.aborted) {
          setResult(
            error instanceof PayableInvoiceReadError
              ? error.kind
              : "unavailable",
          );
        }
      },
    );
    return () => controller.abort();
  }, [offset]);

  function showPage(nextOffset: number) {
    detailRequest.current?.abort();
    setDetail(null);
    setResult(null);
    setOffset(nextOffset);
  }
  async function loadDetail(invoiceId: string) {
    detailRequest.current?.abort();
    const request = new AbortController();
    detailRequest.current = request;
    setDetail({ status: "loading" });
    try {
      const invoice = await getNativePostedInvoiceDetail(invoiceId, request.signal);
      if (!request.signal.aborted) setDetail({ status: "ready", invoice });
    } catch (error) {
      if (!request.signal.aborted) {
        setDetail({
          status: error instanceof NativePostedInvoiceError && error.reason === "denied"
            ? "denied"
            : "unavailable",
        });
      }
    }
  }

  const page = result && typeof result !== "string" ? result : null;
  const posted = detail?.status === "ready" ? detail.invoice : null;
  const paymentLink = posted && session?.paymentSettlement === "full_balance_v1" &&
    session.capabilities["write.payment.receive"] === "enabled" &&
    isPayableInvoiceStatus(posted.status) && posted.outstanding > 0 &&
    page?.rows.some((row) => row.id === posted.id && row.currency === posted.currency &&
      row.outstanding === posted.outstanding)
      ? postedInvoicePaymentLink(posted, authGeneration)
      : null;
  const amount = (value: number, currency: string) =>
    new Intl.NumberFormat(locale, {
      style: "currency",
      currency,
      currencyDisplay: "code",
      maximumFractionDigits: 20,
    }).format(value);

  return (
    <Card
      title={t("nativePayment.invoices")}
      hint={t("nativePayment.intro")}
      footer={
        offset > 0 || page?.hasMore ? (
          <>
            <button
              type="button"
              className="pc-button pc-button--secondary pc-button--sm"
              disabled={offset === 0}
              onClick={() => showPage(offset - PAYABLE_INVOICE_PAGE_SIZE)}
            >
              {t("inventoryRead.previous")}
            </button>
            <span className="pc-note">
              {t("inventoryRead.page", {
                page: offset / PAYABLE_INVOICE_PAGE_SIZE + 1,
              })}
            </span>
            <button
              type="button"
              className="pc-button pc-button--secondary pc-button--sm"
              disabled={!page?.hasMore}
              onClick={() => showPage(offset + PAYABLE_INVOICE_PAGE_SIZE)}
            >
              {t("action.next")}
            </button>
          </>
        ) : undefined
      }
    >
      {page ? (
        <DataTable
          caption={t("nativePayment.invoices")}
          columns={[
            { key: "invoice", label: t("nativePayment.invoice") },
            { key: "customer", label: t("nativePayment.customer") },
            { key: "date", label: t("financeWrite.detailPostingDate") },
            { key: "total", label: t("nativePayment.total"), align: "end" },
            { key: "due", label: t("nativePayment.outstanding"), align: "end" },
          ]}
          rows={page.rows.map((row) => [
            <span key="invoice" className="ops-mono">
              {row.id}{" "}
              <button
                type="button"
                className="pc-button pc-button--secondary pc-button--sm"
                aria-label={t("financeWrite.detailActionFor", { id: row.id })}
                onClick={() => void loadDetail(row.id)}
              >
                {t("financeWrite.detailAction")}
              </button>
            </span>,
            row.customerName
              ? `${row.customerName} · ${row.customer}`
              : row.customer,
            row.postingDate,
            amount(row.total, row.currency),
            amount(row.outstanding, row.currency),
          ])}
          empty={t("nativePayment.empty")}
        />
      ) : result ? (
        <p role="alert" className="pc-error">
          {t(
            result === "permission"
              ? "nativePayment.permission"
              : "common.unavailable",
          )}
        </p>
      ) : (
        <p role="status" className="pc-note">
          {t("common.loading")}
        </p>
      )}
      {detail?.status === "loading" ? <p role="status">{t("financeWrite.detailLoading")}</p> : null}
      {detail?.status === "denied" || detail?.status === "unavailable" ? (
        <p role="alert" className="pc-error">
          {t(detail.status === "denied" ? "financeWrite.detailDenied" : "financeWrite.detailUnavailable")}
        </p>
      ) : null}
      {detail?.status === "ready" ? (
        <>
          <PostedInvoiceDetails invoice={detail.invoice} />
          {paymentLink && (
            <div className="ops-form__actions">
              <Link className="pc-button pc-button--secondary" {...paymentLink}>
                {t("nativePayment.openPayment")}
              </Link>
            </div>
          )}
          <CashierPostedCharges key={detail.invoice.id} invoiceId={detail.invoice.id} />
        </>
      ) : null}
    </Card>
  );
}

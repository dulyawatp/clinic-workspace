import { useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Card, DataTable } from "../../design/components";
import { useLocale } from "../../i18n/LocaleProvider";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  RECEIPT_HISTORY_PAGE_SIZE,
  type ReceiptHistoryItem,
  type ReceiptHistoryRequest,
  searchNativePaymentHistory,
} from "../../transport/native/payment-receipt";
import { FilterField } from "../operations/ops-ui";
import { PaymentEvidence } from "./PaymentEvidence";
import { ScopedPaymentReceipt } from "./ScopedPaymentReceipt";

type HistoryPage = Awaited<ReturnType<typeof searchNativePaymentHistory>>;
type Search = {
  request: ReceiptHistoryRequest;
  outcome: HistoryPage | "unavailable" | null;
};

const receiptKey = ({ payment, invoice }: ReceiptHistoryItem) =>
  JSON.stringify([payment, invoice]);
const modeLabel = {
  Cash: "financeWrite.modeCash",
  "Credit Card": "financeWrite.modeCard",
  "Wire Transfer": "nativePayment.transferMode",
} as const;

export function ReceiptHistory() {
  const { t } = useTranslation();
  const { locale } = useLocale();
  const [query, setQuery] = useState("");
  const [date, setDate] = useState("");
  const [search, setSearch] = useState<Search | null>(null);
  const [selectedKey, setSelectedKey] = useState("");
  const pending = useRef<AbortController | null>(null);
  useLayoutEffect(() => () => pending.current?.abort(), []);

  async function load(request: ReceiptHistoryRequest) {
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    const { signal } = controller;
    const isCurrent = captureClinicRequestContext();
    setSelectedKey("");
    setSearch({ request, outcome: null });
    try {
      const outcome = await searchNativePaymentHistory(request, signal);
      if (!signal.aborted && isCurrent()) setSearch({ request, outcome });
    } catch {
      if (!signal.aborted && isCurrent())
        setSearch({ request, outcome: "unavailable" });
    }
  }

  const page =
    search?.outcome && search.outcome !== "unavailable" ? search.outcome : null;
  const selected = page?.items.find((item) => receiptKey(item) === selectedKey);
  const offset = search?.request.offset ?? 0;

  return (
    <>
      <Card title={t("receiptHistory.title")} hint={t("receiptHistory.hint")}>
        <div className="ops-form">
          <search aria-label={t("receiptHistory.title")}>
            <form
              className="ops-filters"
              onSubmit={(event) => {
                event.preventDefault();
                void load({ query: query.trim(), date, offset: 0 });
              }}
            >
              <FilterField label={t("receiptHistory.query")}>
                <input
                  type="search"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                />
              </FilterField>
              <FilterField label={t("receiptHistory.dateFilter")}>
                <input
                  type="date"
                  value={date}
                  onChange={(event) => setDate(event.target.value)}
                />
              </FilterField>
              <button className="pc-button pc-button--secondary" type="submit">
                {t("receiptHistory.search")}
              </button>
            </form>
          </search>
          {page ? (
            <DataTable
              caption={t("receiptHistory.title")}
              columns={[
                { key: "receipt", label: t("receiptHistory.payment") },
                { key: "invoice", label: t("nativePayment.invoice") },
                { key: "customer", label: t("nativePayment.customer") },
                { key: "date", label: t("receiptHistory.date") },
                { key: "method", label: t("nativePayment.method") },
                {
                  key: "amount",
                  label: t("receiptHistory.amount"),
                  align: "end",
                },
              ]}
              rows={page.items.map((item) => {
                const key = receiptKey(item);
                return [
                  <button
                    key="receipt"
                    type="button"
                    className={`pc-button pc-button--${selectedKey === key ? "primary" : "secondary"} pc-button--sm ops-mono`}
                    aria-label={t("receiptHistory.select", {
                      id: item.payment,
                    })}
                    aria-pressed={selectedKey === key}
                    onClick={() => setSelectedKey(key)}
                  >
                    {item.payment}
                  </button>,
                  <span key="invoice" className="ops-mono">
                    {item.invoice}
                  </span>,
                  item.customer,
                  item.posting_date,
                  t(modeLabel[item.mode]),
                  new Intl.NumberFormat(locale, {
                    style: "currency",
                    currency: item.currency,
                    currencyDisplay: "code",
                    maximumFractionDigits: 20,
                  }).format(item.amount),
                ];
              })}
              empty={t("receiptHistory.empty")}
            />
          ) : search?.outcome === "unavailable" ? (
            <p className="pc-error" role="alert">
              {t("receiptHistory.unavailable")}
            </p>
          ) : (
            <p className="pc-note" role="status">
              {t(search ? "common.loading" : "receiptHistory.idle")}
            </p>
          )}
          {search && (offset > 0 || page?.has_more) && (
            <nav
              className="ops-form__actions"
              aria-label={t("receiptHistory.pages")}
            >
              <button
                type="button"
                className="pc-button pc-button--secondary pc-button--sm"
                disabled={offset === 0 || search.outcome === null}
                onClick={() =>
                  void load({
                    ...search.request,
                    offset: offset - RECEIPT_HISTORY_PAGE_SIZE,
                  })
                }
              >
                {t("inventoryRead.previous")}
              </button>
              <span className="pc-note">
                {t("inventoryRead.page", {
                  page: offset / RECEIPT_HISTORY_PAGE_SIZE + 1,
                })}
              </span>
              <button
                type="button"
                className="pc-button pc-button--secondary pc-button--sm"
                disabled={!page?.has_more}
                onClick={() =>
                  void load({
                    ...search.request,
                    offset: offset + RECEIPT_HISTORY_PAGE_SIZE,
                  })
                }
              >
                {t("action.next")}
              </button>
            </nav>
          )}
          {selected && (
            <fieldset
              className="ops-form__actions"
              style={{ border: 0, margin: 0, minWidth: 0, padding: 0 }}
              aria-label={t("receiptHistory.selected", {
                id: selected.payment,
              })}
            >
              <p className="pc-note">
                {t("receiptHistory.selected", { id: selected.payment })}
              </p>
              <ScopedPaymentReceipt {...selected} />
              {!selected.can_attach && (
                <p className="pc-note">{t("receiptHistory.noImages")}</p>
              )}
            </fieldset>
          )}
        </div>
      </Card>
      {selected?.can_attach && (
        <PaymentEvidence
          key={selectedKey}
          payment={selected.payment}
          invoice={selected.invoice}
          keepUploadOnSelectionChange
        />
      )}
    </>
  );
}

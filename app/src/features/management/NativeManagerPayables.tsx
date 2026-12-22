import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import { formatDate } from "../../i18n/format";
import { useLocale } from "../../i18n/LocaleProvider";
import {
  type ManagerPayablesReport,
  managerPayablesPageSize,
  readNativeManagerPayables,
} from "../../transport/native/manager-payables";
import "./native-manager-payables.css";

const columns = ["invoice", "supplier", "postingDate", "dueDate", "total", "outstanding"] as const;

export function NativeManagerPayables({ authority }: { authority: string | null }) {
  const { t } = useTranslation();
  return (
    <Card title={t("managerPayables.title")} hint={t("managerPayables.scope")}>
      {authority ? <PayablesResults key={authority} /> : (
        <p className="pc-note" role="alert">{t("managerPayables.denied")}</p>
      )}
    </Card>
  );
}

function PayablesResults() {
  const { t } = useTranslation();
  const { locale } = useLocale();
  const [request, setRequest] = useState({ offset: 0 });
  const [result, setResult] = useState<{ request: typeof request; data: ManagerPayablesReport } | null>(null);

  // Authority changes remount the results; page changes hide the old rows immediately.
  useEffect(() => {
    const controller = new AbortController();
    void readNativeManagerPayables(request.offset, controller.signal).then((data) => {
      if (!controller.signal.aborted) setResult({ request, data });
    });
    return () => controller.abort();
  }, [request]);

  const current = result?.request === request ? result.data : null;
  if (!current) return <p className="pc-note" role="status">{t("managerPayables.loading")}</p>;
  if (current.state === "denied") return <p className="pc-note" role="alert">{t("managerPayables.denied")}</p>;
  const previous = () => setRequest({ offset: request.offset - managerPayablesPageSize });
  if (current.state === "failed") {
    return (
      <div className="pc-stack">
        <p className="pc-note" role="alert">{t("managerPayables.failed")}</p>
        <div className="ops-filters">
          <Button onClick={() => setRequest({ ...request })}>{t("action.retry")}</Button>
          {request.offset > 0 && <Button onClick={previous}>{t("managerPayables.previous")}</Button>}
        </div>
      </div>
    );
  }

  const { company, rows, offset, has_more } = current.report;
  const number = new Intl.NumberFormat(locale, { maximumSignificantDigits: 21 });
  return (
    <div className="pc-stack">
      <p className="pc-note">{t("managerPayables.company")}: <strong>{company}</strong></p>
      {rows.length ? (
        <div className="pc-tablewrap manager-payables-table">
          {/* Explicit roles keep table semantics when narrow layouts stack the cells. */}
          <table className="pc-data" role="table">
            <caption>{t("managerPayables.records")}</caption>
            <thead role="rowgroup">
              <tr role="row">
                {columns.map((column) => (
                  <th key={column} role="columnheader" scope="col" className={amountColumn(column)}>
                    {t(`managerPayables.${column}`)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody role="rowgroup">
              {rows.map((row) => {
                const cells = {
                  invoice: row.invoice,
                  supplier: row.supplier,
                  postingDate: formatDate(row.posting_date, locale),
                  dueDate: row.due_date ? formatDate(row.due_date, locale) : t("managerPayables.noDueDate"),
                  total: `${row.currency} ${number.format(row.grand_total)}`,
                  outstanding: `${row.currency} ${number.format(row.outstanding_amount)}`,
                };
                return (
                  <tr key={row.invoice} role="row">
                    {columns.map((column) => (
                      <td key={column} role="cell" className={amountColumn(column)}>
                        <span className="manager-payables-label" aria-hidden="true">{t(`managerPayables.${column}`)}</span>
                        {cells[column]}
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="pc-note" role="status">{t(offset === 0 ? "managerPayables.empty" : "managerPayables.emptyPage")}</p>
      )}
      {(offset > 0 || has_more) && (
        <nav className="ops-filters" aria-label={t("managerPayables.pages")}>
          <Button disabled={offset === 0} onClick={previous}>
            {t("managerPayables.previous")}
          </Button>
          <Button disabled={!has_more} onClick={() => setRequest({ offset: offset + managerPayablesPageSize })}>
            {t("managerPayables.next")}
          </Button>
        </nav>
      )}
    </div>
  );
}

function amountColumn(column: typeof columns[number]) {
  return column === "total" || column === "outstanding" ? "pc-num" : undefined;
}

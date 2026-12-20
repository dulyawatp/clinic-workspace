import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import {
  readSharedPrescriptionHistory,
  SHARED_PRESCRIPTION_PAGE_SIZE,
} from "../../transport/native/dispensing";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import { StatePanel } from "../../ui/StatePanel";

type HistoryView = { offset: number } & (
  | { state: "loading" }
  | Awaited<ReturnType<typeof readSharedPrescriptionHistory>>
);

function isTabHidden() {
  return document.visibilityState === "hidden";
}

export function NativeSharedPrescriptionHistory() {
  const { t } = useTranslation();
  const [view, setView] = useState<HistoryView | null>(null);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => {
    const cancel = () => {
      const controller = pending.current;
      pending.current = null;
      controller?.abort();
    };
    const onVisibilityChange = () => {
      if (!isTabHidden()) return;
      cancel();
      setView(null);
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      document.removeEventListener("visibilitychange", onVisibilityChange);
      cancel();
    };
  }, []);

  async function load(offset: number) {
    if (pending.current || isTabHidden()) return;
    const controller = new AbortController();
    const isCurrent = captureClinicRequestContext();
    pending.current = controller;
    setView({ state: "loading", offset });
    const result = await readSharedPrescriptionHistory(offset, controller.signal);
    if (pending.current !== controller) return;
    pending.current = null;
    if (isCurrent()) {
      setView(isTabHidden() ? null : { ...result, offset });
    }
  }

  const title = t("sharedPrescriptions.title");
  const loading = view?.state === "loading";
  const page = view?.state === "ready" ? view.page : undefined;
  const previous = Boolean(view && view.offset > 0 && !loading);
  const next = page?.has_more === true;
  const columns = [
    ["request", t("sharedPrescriptions.request")],
    ["medication", t("sharedPrescriptions.medication")],
    ["item_code", t("pharmacy.code")],
    ["company", t("sharedPrescriptions.company")],
    ["status", t("sharedPrescriptions.nativeStatus")],
  ] as const;

  return (
    <Card
      title={title}
      hint={t("sharedPrescriptions.hint")}
      flush
      actions={
        <Button
          variant={view ? "secondary" : "primary"}
          aria-disabled={loading}
          onClick={() => void load(view?.offset ?? 0)}
        >
          {t(view ? "sharedPrescriptions.refresh" : "sharedPrescriptions.load")}
        </Button>
      }
      footer={view && (
        <>
          <span className="pc-note" role="status">
            {t("sharedPrescriptions.page", { number: view.offset / SHARED_PRESCRIPTION_PAGE_SIZE + 1 })}
          </span>
          <nav className="shared-prescriptions-pages" aria-label={t("sharedPrescriptions.pages")}>
            <Button aria-disabled={!previous} onClick={() => {
              if (previous) void load(view.offset - SHARED_PRESCRIPTION_PAGE_SIZE);
            }}>
              {t("sharedPrescriptions.previous")}
            </Button>
            <Button aria-disabled={!next} onClick={() => {
              if (next) void load(view.offset + SHARED_PRESCRIPTION_PAGE_SIZE);
            }}>
              {t("sharedPrescriptions.next")}
            </Button>
          </nav>
        </>
      )}
    >
      {loading && <StatePanel kind="loading" title={t("common.loading")} />}
      {view && view.state !== "ready" && view.state !== "loading" && (
        <StatePanel kind="error" title={t(
          view.state === "denied" ? "state.denied.title"
            : view.state === "expired" ? "sharedPrescriptions.expired"
              : "sharedPrescriptions.error",
        )} />
      )}
      {page?.manual_review && (
        <p className="shared-prescriptions-note" role="status">
          {t("sharedPrescriptions.incomplete")}
        </p>
      )}
      {page && page.items.length === 0 && !page.manual_review && (
        <p className="shared-prescriptions-note" role="status">{t("sharedPrescriptions.empty")}</p>
      )}
      {page && page.items.length > 0 && (
        <div className="pharmacy-table-wrap">
          <table className="pharmacy-table shared-prescriptions-table" role="table">
            <caption className="shell-sr-only">{title}</caption>
            <thead role="rowgroup">
              <tr role="row">
                {columns.map(([key, label]) => <th key={key} scope="col">{label}</th>)}
              </tr>
            </thead>
            <tbody role="rowgroup">
              {page.items.map((item) => (
                <tr key={item.request} role="row">
                  {columns.map(([key, label]) => key === "request" ? (
                    <th key={key} scope="row" role="rowheader" data-label={label}>{item.request}</th>
                  ) : (
                    <td key={key} role="cell" data-label={label}>{item[key]}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

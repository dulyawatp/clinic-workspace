import { useLayoutEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, Card } from "../../design/components";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  mapPurchaseReceiptFromOrder,
  type PurchaseOrderReceiptSource,
  readNativeProcurementDraft,
  readPurchaseOrderReceiptSource,
} from "../../transport/native/native-procurement-mapping";
import { readPurchasePermission } from "../../transport/native/purchase-permission";

type Stage = "search" | "prepare";
type Problem = "search" | "permission" | "prepare";

function mappedLine(document: Readonly<Record<string, unknown>>, orderId: string, lineId: string) {
  const items: unknown = document.items;
  if (!Array.isArray(items) || items.length !== 1) return null;
  const row: unknown = items[0];
  if (!row || typeof row !== "object" || !("purchase_order" in row) ||
      row.purchase_order !== orderId || !("purchase_order_item" in row) ||
      row.purchase_order_item !== lineId) return null;
  return row as Readonly<Record<string, unknown>>;
}

export function NativePoReceiptReview() {
  const { t } = useTranslation();
  const [input, setInput] = useState("");
  const [source, setSource] = useState<PurchaseOrderReceiptSource | null>(null);
  const [lineId, setLineId] = useState("");
  const [review, setReview] = useState<Readonly<Record<string, unknown>> | null>(null);
  const [stage, setStage] = useState<Stage | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const active = useRef<AbortController | null>(null);

  useLayoutEffect(() => {
    return () => active.current?.abort();
  }, []);

  function clearReview() {
    active.current?.abort();
    active.current = null;
    setReview(null);
    setStage(null);
    setProblem(null);
  }

  const orderId = input.trim();
  const line = source?.items.find((item) => item.lineId === lineId);

  async function run(action: Stage) {
    if (active.current || !orderId ||
        (action === "prepare" && (source?.purchaseOrder !== orderId || !line))) return;
    const controller = new AbortController();
    const { signal } = controller;
    const isCurrent = captureClinicRequestContext();
    const current = () => !signal.aborted && active.current === controller && isCurrent();
    active.current = controller;
    setReview(null);
    setProblem(null);
    setStage(action);
    if (action === "search") {
      setSource(null);
      setLineId("");
    }

    try {
      if (action === "search") {
        const found = await readPurchaseOrderReceiptSource(orderId, signal);
        if (current()) {
          if (found.purchaseOrder === orderId) setSource(found);
          else setProblem("search");
        }
        return;
      }
      const allowed = await readPurchasePermission("Purchase Receipt", "create", undefined, signal);
      if (!current()) return;
      if (allowed !== true) {
        setProblem("permission");
        return;
      }
      const draft = await mapPurchaseReceiptFromOrder(orderId, lineId, signal);
      if (!current()) return;
      const row = mappedLine(readNativeProcurementDraft(draft), orderId, lineId);
      if (row) setReview(row);
      else setProblem("prepare");
    } catch {
      if (current()) setProblem(action);
    } finally {
      if (!signal.aborted && active.current === controller) {
        active.current = null;
        setStage(null);
      }
    }
  }

  const facts = review && [
    [t("poReceiptReview.quantity"), review.qty],
    [t("poReceiptReview.uom"), review.uom],
    [t("receiptDraft.warehouse"), review.warehouse],
  ] as const;

  return (
    <Card
      title={t("poReceiptReview.title")}
      hint={t("poReceiptReview.hint")}
    >
      <div className="pc-stack">
        <form onSubmit={(event) => {
          event.preventDefault();
          void run("search");
        }}>
          <div className="admin-write-fields">
            <label className="admin-write-field">
              {t("purchaseActions.order")}
              <input
                value={input}
                maxLength={140}
                required
                onChange={(event) => {
                  clearReview();
                  setInput(event.target.value);
                  setSource(null);
                  setLineId("");
                }}
              />
            </label>
          </div>
          <div className="ops-form__actions">
            <Button type="submit" disabled={!!stage || !orderId}>
              {t("poReceiptReview.find")}
            </Button>
          </div>
        </form>
        {source && <>
          <p className="pc-note">
            {t("receiptDraft.supplier")}: <bdi>{source.supplier}</bdi>
          </p>
          {source.items.length ? <>
            <div className="admin-write-fields">
              <label className="admin-write-field">
                {t("poReceiptReview.lineField")}
                <select value={lineId} onChange={(event) => {
                  clearReview();
                  setLineId(event.target.value);
                }}>
                  <option value="">{t("poReceiptReview.selectLine")}</option>
                  {source.items.map(({ lineId: nativeId, itemCode, label }, index) => (
                    <option value={nativeId} key={nativeId}>
                      {t("poReceiptReview.line", { number: index + 1, item: itemCode })}{label ? ` · ${label}` : ""}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <div className="ops-form__actions">
              <Button type="button" disabled={!!stage || !line} onClick={() => void run("prepare")}>
                {t("poReceiptReview.prepare")}
              </Button>
            </div>
          </> : <p className="pc-note">{t("poReceiptReview.empty")}</p>}
        </>}
        {stage && <p role="status" className="pc-note">{t("purchaseActions.working")}</p>}
        {problem && (
          <p role="alert" className="pc-error">
            {t(`poReceiptReview.problem.${problem}`)}
          </p>
        )}
        {facts && <>
          <h3>{t("poReceiptReview.results")}</h3>
          <dl className="receipt-draft-facts receipt-review-facts">
            {facts.map(([label, value]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd><bdi>{(typeof value === "string" && value !== "") || (typeof value === "number" && Number.isFinite(value))
                  ? value : "—"}</bdi></dd>
              </div>
            ))}
          </dl>
        </>}
        <p className="pc-note">{t("poReceiptReview.notSaved")}</p>
      </div>
    </Card>
  );
}

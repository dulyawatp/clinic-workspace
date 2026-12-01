import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "../../design/components";
import type { ReceiptLotChoice } from "./NativeReceiptLots";
import "./receipt-lots.css";

type DeleteResult = "deleted" | "linked" | "stale" | "conflict" | "denied" | "rejected" | "unknown";
type Props = {
  record: ReceiptLotChoice & { itemCode: string };
  deleteRecord?: () => Promise<DeleteResult>;
  onClose: (deleted: boolean) => void;
};

/** Batch master action, separate from editing the working copy of a receipt. */
export function NativeLotRecordDetails({ record, deleteRecord, onClose }: Props) {
  const { t } = useTranslation();
  const copy = (key: string) => t(`receiptLots.${key}`);
  const title = useRef<HTMLHeadingElement>(null);
  const feedback = useRef<HTMLParagraphElement>(null);
  const submitting = useRef(false);
  const [state, setState] = useState<DeleteResult | "ready" | "confirm" | "busy">("ready");
  useEffect(() => { title.current?.focus(); }, []);
  useEffect(() => { if (state !== "ready") feedback.current?.focus(); }, [state]);

  async function remove() {
    if (!deleteRecord || submitting.current || state !== "confirm") return;
    submitting.current = true;
    setState("busy");
    try {
      setState(await deleteRecord());
    } catch {
      setState("unknown");
    } finally {
      submitting.current = false;
    }
  }
  return <section className="receipt-lots" aria-label={copy("details")}>
    <h4 ref={title} tabIndex={-1}>{copy("details")}</h4>
    <dl className="receipt-draft-facts">
      <div><dt>{t("receiptDraft.item")}</dt><dd><bdi>{record.itemCode}</bdi></dd></div>
      <div><dt>{copy("identifier")}</dt><dd><bdi>{record.lot}</bdi></dd></div>
      <div><dt>{copy("expiry")}</dt><dd><bdi>{record.expiry ?? copy("expiryUnavailable")}</bdi></dd></div>
    </dl>
    {state !== "ready" && <p ref={feedback} tabIndex={-1}
      role={state !== "confirm" && state !== "busy" && state !== "deleted" ? "alert" : "status"} className="pc-note">
      {state === "confirm"
        ? t("receiptLots.deleteConfirm", { lot: record.lot, item: record.itemCode })
        : copy(`delete_${state}`)}
    </p>}
    <div className="pc-row">
      {deleteRecord && state === "ready" &&
        <Button variant="danger" onClick={() => setState("confirm")}>{copy("delete")}</Button>}
      {deleteRecord && state === "confirm" && <>
        <Button variant="danger" onClick={() => { void remove(); }}>{copy("deleteAccept")}</Button>
        <Button variant="ghost" onClick={() => { setState("ready"); title.current?.focus(); }}>{t("action.cancel")}</Button>
      </>}
      {state !== "confirm" && <Button disabled={state === "busy"} onClick={() => onClose(state === "deleted")}>
        {copy("backToReceipt")}
      </Button>}
    </div>
  </section>;
}

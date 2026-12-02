import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useSession } from "../../app/SessionProvider";
import { Button, Card } from "../../design/components";
import { InventoryReadError, type InventoryRows, searchReceivableItems } from "../../transport/native/inventory-read";
import { useCapabilities } from "../shell/CapabilityProvider";
import { ReceiveStockForm } from "./stock-write";
import { NativeReceiptDraft } from "./NativeReceiptDraft";
import "./receipt-items.css";

type Item = InventoryRows["items"];
type Results = Awaited<ReturnType<typeof searchReceivableItems>> | "denied" | "unavailable" | null;

export function NativeReceiptItems({ focusEntry = false }: { focusEntry?: boolean }) {
  const { t } = useTranslation();
  const { get } = useCapabilities();
  const { session } = useSession();
  const enrolled = session?.eligibleWorkspaces !== undefined;
  const posting = get("write.stock.receive");
  const id = useId();
  const search = useRef<HTMLInputElement>(null);
  const change = useRef<HTMLButtonElement>(null);
  const nextFocus = useRef<"search" | "change">();
  const [input, setInput] = useState("");
  const [request, setRequest] = useState<{ term: string }>();
  const [results, setResults] = useState<Results>(null);
  const [selected, setSelected] = useState<Item>();
  const [saving, setSaving] = useState(false);
  const [reviewing, setReviewing] = useState(false);
  const [changing, setChanging] = useState(false);
  useEffect(() => { if (focusEntry) search.current?.focus(); }, [focusEntry]);
  useEffect(() => {
    if (nextFocus.current === "search") search.current?.focus();
    if (nextFocus.current === "change") change.current?.focus();
    nextFocus.current = undefined;
  }, [changing, selected]);

  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    void searchReceivableItems(request.term, controller.signal).then((page) => {
      if (!controller.signal.aborted) setResults(page);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setResults(error instanceof InventoryReadError && error.kind === "permission"
        ? "denied" : "unavailable");
    });
    return () => controller.abort();
  }, [request]);

  function finishChanging() {
    nextFocus.current = "change";
    setChanging(false);
  }

  const showPicker = !enrolled || !selected || (changing && !saving);
  const picker = <div className="pc-stack">
        {!enrolled && posting !== "enabled" && <p role="status" className="pc-note">{t(posting === "denied"
          ? "receiptItems.postDenied" : "receiptItems.postUnavailable")}</p>}
        <form role="search" aria-label={t("receiptItems.title")} className="receipt-item-search" onSubmit={(event) => {
          event.preventDefault();
          const term = input.trim();
          if (!term || saving) return;
          if (!enrolled) setSelected(undefined);
          setResults(null);
          setRequest({ term });
        }}>
          <label className="pc-field" htmlFor={id}>
            <span className="pc-field__label">{t("receiptItems.search")}</span>
            <input ref={search} type="search" id={id} value={input} maxLength={140}
              disabled={enrolled && saving} onChange={(event) => setInput(event.target.value)} />
          </label>
          <div><Button type="submit" disabled={!input.trim() || saving}>{t("action.search")}</Button></div>
        </form>
        {!enrolled && selected && <p role="status" aria-label={t("receiptItems.selected")} className="pc-note">
          {t("receiptItems.selection", { name: selected.item_name, code: selected.item_code, unit: selected.stock_uom })}
        </p>}
        {request && (results === null ? <p role="status">{t("common.loading")}</p> :
          typeof results === "string" ? <p role="alert">{t(`receiptItems.${results}`)}</p> :
          results.rows.length === 0 ? <p role="status">{t("receiptItems.empty")}</p> :
          <>
            <ul className="receipt-item-results" aria-label={t("receiptItems.results")}>
              {results.rows.map((item) => <li key={item.name}>
                <Button disabled={saving} variant={item.item_code === selected?.item_code ? "primary" : "secondary"}
                  aria-pressed={item.item_code === selected?.item_code} onClick={() => {
                    if (enrolled) finishChanging();
                    setSelected(item);
                  }}>
                  <span>{item.item_name} · <bdi>{item.item_code}</bdi></span>
                </Button>
              </li>)}
            </ul>
            {results.hasMore && <p className="pc-note">{t("receiptItems.narrow")}</p>}
          </>)}
      </div>

  if (enrolled) return <NativeReceiptDraft item={selected} lockItem={setSaving} showReview={setReviewing} itemEntry={
    !reviewing && <section aria-labelledby={`${id}-item`} className="receipt-entry__item">
      <h3 id={`${id}-item`}>{t(selected ? "receiptItems.selected" : "receiptItems.title")}</h3>
      {selected && <div className="receipt-entry__selection">
        <div role="status" aria-labelledby={`${id}-item`}>
          <strong dir="auto">{selected.item_name}</strong>
          <p className="pc-note"><bdi>{selected.item_code}</bdi> · <bdi>{selected.stock_uom}</bdi></p>
        </div>
        <button ref={change} type="button" className="pc-button pc-button--secondary" disabled={saving} onClick={() => {
          if (changing) finishChanging();
          else {
            nextFocus.current = "search";
            setChanging(true);
          }
        }}>{t(changing && !saving ? "action.cancel" : "receiptItems.change")}</button>
      </div>}
      {showPicker && picker}
    </section>
  } />;
  return <>
    {!reviewing && <Card title={t("receiptItems.title")}>{picker}</Card>}
    <ReceiveStockForm key={selected?.item_code ?? ""} selectedItemCode={selected?.item_code ?? ""} onSaving={setSaving} />
  </>;
}

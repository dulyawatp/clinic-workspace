import { useEffect, useId, useRef, useState } from "react";
import { Button } from "../../design/components";
import { useLocale } from "../../i18n/LocaleProvider";
import { InventoryReadError, searchTransferItems, searchTransferWarehouses } from "../../transport/native/inventory-read";
import "./transfer-lookup.css";

type Matches = { rows: { code: string; label?: string }[]; hasMore: boolean };
type Results = Matches | "loading" | "denied" | "unavailable";

export function TransferLookup({ kind, company, disabled, fieldId, onChoose }: {
  kind: "item" | "source" | "target";
  company: string;
  disabled: boolean;
  fieldId: string;
  onChoose: (code: string) => void;
}) {
  const { locale } = useLocale();
  const th = locale === "th";
  const item = kind === "item";
  const label = {
    item: th ? "ค้นหาสินค้าในสต็อก" : "Find stock item",
    source: th ? "ค้นหาคลังต้นทาง" : "Find source warehouse",
    target: th ? "ค้นหาคลังปลายทาง" : "Find destination warehouse",
  }[kind];
  const id = useId();
  const searchField = useRef<HTMLInputElement>(null);
  const request = useRef<AbortController>();
  const [open, setOpen] = useState(false);
  const [input, setInput] = useState("");
  const [results, setResults] = useState<Results>();
  const blocked = disabled || (!item && !company);
  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => { if (open) searchField.current?.focus(); }, [open]);

  function close() {
    request.current?.abort();
    setOpen(false);
    setInput("");
    setResults(undefined);
  }

  async function search() {
    const term = input.trim();
    if (blocked || !term) return;
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setResults("loading");
    try {
      const matches = item
        ? await searchTransferItems(term, controller.signal).then(({ rows, hasMore }) =>
          ({ rows: rows.map((row) => ({ code: row.item_code, label: row.item_name })), hasMore }))
        : await searchTransferWarehouses(company, term, controller.signal).then(({ rows, hasMore }) =>
          ({ rows: rows.map((row) => ({ code: row.name })), hasMore }));
      if (!controller.signal.aborted) setResults(matches);
    } catch (error) {
      if (!controller.signal.aborted) {
        setResults(error instanceof InventoryReadError && error.kind === "permission" ? "denied" : "unavailable");
      }
    }
  }

  return (
    <div className="transfer-lookup">
      <Button id={`${id}-toggle`} type="button" disabled={blocked} aria-expanded={open}
        aria-controls={`${id}-search`} onClick={() => { if (open) close(); else setOpen(true); }}>
        {label}
      </Button>
      <div id={`${id}-search`} hidden={!open}>
        {open && <div className="transfer-lookup__body" role="search" aria-label={label}>
          <label className="pc-field">
            <span className="pc-field__label">{item
              ? (th ? "ชื่อหรือรหัสสินค้า" : "Item name or code")
              : (th ? "ชื่อคลัง" : "Warehouse name")}</span>
            <input ref={searchField} type="search" maxLength={140} value={input} disabled={blocked}
              onChange={(event) => {
                request.current?.abort();
                setInput(event.target.value);
                setResults(undefined);
              }}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  void search();
                }
                if (event.key === "Escape") {
                  event.preventDefault();
                  close();
                  document.getElementById(`${id}-toggle`)?.focus();
                }
              }} />
          </label>
          <p className="pc-note">{item
            ? (th ? "ค้นจากทะเบียนสินค้า ไม่ได้ยืนยันสต็อกหรือล็อต" : "Catalogue only. Does not confirm stock or lot availability.")
            : (th ? "ค้นเฉพาะคลังของบริษัทที่ระบุ ไม่ได้ยืนยันสต็อก" : "Searches warehouses for the entered company. Does not confirm stock.")}</p>
          <div><Button type="button" disabled={blocked || !input.trim()} onClick={() => void search()}>{item
            ? (th ? "ค้นหาสินค้า" : "Search items") : (th ? "ค้นหาคลัง" : "Search warehouses")}</Button></div>
          {results === "loading" && <p className="pc-note" role="status">{th ? "กำลังค้นหา…" : "Searching…"}</p>}
          {results === "denied" && <p className="pc-note" role="alert">{item
            ? (th ? "คุณไม่มีสิทธิ์ค้นหาสินค้าในสต็อก" : "You do not have access to search stock items.")
            : (th ? "คุณไม่มีสิทธิ์ค้นหาคลัง" : "You do not have access to search warehouses.")}</p>}
          {results === "unavailable" && <p className="pc-note" role="alert">{item
            ? (th ? "ค้นหาสินค้าไม่สำเร็จ ลองใหม่หรือกรอกรหัสให้ตรง" : "Could not search stock items. Try again or enter the exact code.")
            : (th ? "ค้นหาคลังไม่สำเร็จ ลองใหม่หรือกรอกชื่อคลังให้ตรง" : "Could not search warehouses. Try again or enter the exact warehouse name.")}</p>}
          {results && typeof results === "object" && <>
            {results.rows.length ? <ul className="transfer-lookup__results" aria-label={th ? "ผลการค้นหา" : "Search results"}>
              {results.rows.map(({ code, label: name }) => <li key={code}>
                <Button type="button" disabled={blocked} onClick={() => {
                  onChoose(code);
                  close();
                  document.getElementById(fieldId)?.focus();
                }}>
                  <span>{name && <><bdi>{name}</bdi>{" · "}</>}<bdi>{code}</bdi></span>
                </Button>
              </li>)}
            </ul> : <p className="pc-note" role="status">{item
              ? (th ? "ไม่พบสินค้าในสต็อก" : "No stock items found.")
              : (th ? "ไม่พบคลังในบริษัทนี้" : "No warehouses found for this company.")}</p>}
            {results.hasMore && <p className="pc-note" role="status">{th
              ? "ยังมีผลลัพธ์อีก ระบุคำค้นให้เจาะจงขึ้น" : "More matches are available. Try a more specific search."}</p>}
          </>}
        </div>}
      </div>
    </div>
  );
}

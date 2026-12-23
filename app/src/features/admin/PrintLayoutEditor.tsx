import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Badge, Button } from "../../design/components";
import {
  applyPrintLayoutDraft,
  createPrintLayout,
  type LayoutPage,
  type LayoutRecord,
  listPrintLayouts,
  loadPrintLayout,
  savePrintLayoutDraft,
} from "../../transport/native/print-layouts";
import { PrintLayoutCanvas } from "./PrintLayoutCanvas";
import { parsePrintLayout, type PrintLayout } from "./print-layout";
import { usePrintLayoutCopy } from "./print-layout-copy";
import "./print-layout-editor.css";

type Failure = Exclude<Awaited<ReturnType<typeof loadPrintLayout>>["kind"], "ready">;
type Issue = Failure | "unsupported" | "content" | "title";
type Action = "create" | "save" | "apply";

function blankLayout(): PrintLayout {
  return { header: { columns: [] }, footer: { columns: [] }, sections: [{ label: "", columns: [{ label: "", fields: [] }] }] };
}

export default function PrintLayoutEditor() {
  const copy = usePrintLayoutCopy();
  const request = useRef<AbortController | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const sharedDraftHeading = useRef<HTMLHeadingElement>(null);
  const sharedDraftHeadingId = useId();
  const search = useRef<HTMLInputElement>(null);
  const [pending, setPending] = useState(false);
  const [listing, setListing] = useState<LayoutPage>();
  const [page, setPage] = useState(1);
  const [query, setQuery] = useState("");
  const [searchTerm, setSearchTerm] = useState("");
  const [view, setView] = useState<"list" | "new" | "format">("list");
  const [name, setName] = useState("");
  const [title, setTitle] = useState("");
  const [record, setRecord] = useState<LayoutRecord>();
  const [sharedDraft, setSharedDraft] = useState<LayoutRecord>();
  const [layout, setLayout] = useState<PrintLayout>();
  const [baseline, setBaseline] = useState("");
  const [canvasVersion, setCanvasVersion] = useState(0);
  const [issue, setIssue] = useState<Issue>();
  const [recovery, setRecovery] = useState<"conflict" | "uncertain">();
  const [createRecoveryTarget, setCreateRecoveryTarget] = useState("");
  const [unknownCreation, setUnknownCreation] = useState("");
  const [notice, setNotice] = useState<Action>();
  const [confirm, setConfirm] = useState<"reload" | "back">();

  const start = useCallback(() => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setPending(true);
    return controller;
  }, []);

  const finish = useCallback((controller: AbortController) => {
    if (controller.signal.aborted) return false;
    request.current = null;
    setPending(false);
    return true;
  }, []);

  const list = useCallback(async (nextPage: number, term: string) => {
    const controller = start();
    setIssue(undefined);
    setListing(undefined);
    setPage(nextPage);
    setSearchTerm(term);
    const result = await listPrintLayouts(nextPage, controller.signal, term || undefined);
    if (!finish(controller)) return;
    if (result.kind === "ready") setListing(result.value);
    else setIssue(result.kind);
  }, [finish, start]);

  useEffect(() => {
    void list(1, "");
    return () => request.current?.abort();
  }, [list]);

  useEffect(() => {
    if (sharedDraft) sharedDraftHeading.current?.focus();
    else if (view === "list") search.current?.focus();
    else heading.current?.focus();
  }, [view, sharedDraft]);

  function accept(next: LayoutRecord) {
    setSharedDraft(undefined);
    setRecord(next);
    setName(next.name);
    setView("format");
    setRecovery(undefined);
    setCreateRecoveryTarget("");
    setUnknownCreation((unknown) => unknown === next.name ? "" : unknown);
    setCanvasVersion((version) => version + 1);
    try {
      const parsed = parsePrintLayout(next.format_data);
      setLayout(parsed);
      setBaseline(JSON.stringify(parsed));
      return true;
    } catch {
      setLayout(undefined);
      setBaseline("");
      setIssue("unsupported");
      return false;
    }
  }

  async function read(target: string) {
    if (request.current) return;
    const controller = start();
    setIssue(undefined);
    setConfirm(undefined);
    setNotice(undefined);
    const result = await loadPrintLayout(target, controller.signal);
    if (!finish(controller)) return;
    if (result.kind === "ready") {
      const next = result.value;
      if (next.hasDraft && (next.canWrite || next.canApply)) setSharedDraft(next);
      else accept(next);
    } else setIssue(result.kind === "invalid" ? "unsupported" : result.kind);
  }

  function open(target: string) {
    setView("format");
    setName(target);
    setRecord(undefined);
    setLayout(undefined);
    setBaseline("");
    setRecovery(unknownCreation === target ? "uncertain" : undefined);
    void read(target);
  }

  function create() {
    if (!listing?.canCreate || unknownCreation) return;
    const initial = blankLayout();
    setView("new");
    setTitle("");
    setLayout(initial);
    setBaseline(JSON.stringify(initial));
    setIssue(undefined);
    setNotice(undefined);
    setCanvasVersion((version) => version + 1);
  }

  const raw = layout ? JSON.stringify(layout) : "";
  const dirty = raw !== baseline || (view === "new" && title.trim() !== "");
  const permissionLost = issue === "denied" || issue === "expired" || issue === "forbidden";
  const writable = !permissionLost && (view === "new" || Boolean(record?.canWrite));
  const canApply = !permissionLost && Boolean(record?.canApply);

  async function write(action: Action) {
    if (request.current || recovery || confirm || sharedDraft || !layout) return;
    if (action === "apply") {
      if (!canApply || !record?.hasDraft || dirty) return;
    } else if (!writable || (action === "save" && !record)) return;
    const trimmed = title.trim();
    if (action === "create" && (!trimmed || trimmed.length > 90)) {
      setIssue("title");
      return;
    }
    try {
      parsePrintLayout(raw);
    } catch {
      setIssue("content");
      return;
    }

    const controller = start();
    setIssue(undefined);
    setNotice(undefined);
    const result = action === "create"
      ? await createPrintLayout(trimmed, raw, controller.signal)
      : action === "save"
        ? await savePrintLayoutDraft(record!.name, record!.modified, raw, controller.signal)
        : await applyPrintLayoutDraft(record!.name, record!.modified, record!.format_data, controller.signal);
    if (!finish(controller)) return;
    if (result.kind === "ready") {
      if (accept(result.value)) setNotice(action);
    } else {
      setIssue(result.kind);
      if (result.kind === "conflict" || result.kind === "uncertain") {
        setRecovery(result.kind);
        if (action === "create") {
          const target = `Clinic Layout - ${trimmed}`;
          setCreateRecoveryTarget(target);
          if (result.kind === "uncertain") setUnknownCreation(target);
        }
      }
    }
  }

  function back() {
    setView("list");
    setRecord(undefined);
    setSharedDraft(undefined);
    setLayout(undefined);
    setRecovery(undefined);
    setCreateRecoveryTarget("");
    setConfirm(undefined);
    setNotice(undefined);
    void list(page, searchTerm);
  }

  const problem = issue && ({
    conflict: copy("มีการเปลี่ยนแปลงรูปแบบนี้ที่เซิร์ฟเวอร์ โปรดโหลดรูปแบบที่บันทึกไว้อีกครั้งก่อนทำต่อ", "The saved format changed. Reload it before making another write."),
    uncertain: copy("ยังยืนยันผลการบันทึกไม่ได้ โปรดโหลดรูปแบบที่บันทึกไว้อีกครั้ง อย่าบันทึกซ้ำ", "The write could not be confirmed. Reload the saved format; do not submit it again."),
    unsupported: copy("รูปแบบนี้มีการตั้งค่าที่ตัวแก้ไขไม่รองรับ จึงไม่สามารถแก้ไขได้", "This format uses unsupported settings. It cannot be edited here."),
    content: copy("ใช้ข้อความธรรมดาและระบุขนาดเป็นจำนวนเต็มตั้งแต่ 1 ถึง 144", "Use plain text and enter a whole number from 1 to 144 for size."),
    title: copy("ระบุชื่อรูปแบบไม่เกิน 90 ตัวอักษร", "Enter a format title of up to 90 characters."),
    invalid: copy("เซิร์ฟเวอร์ไม่ยอมรับคำขอนี้ โปรดตรวจสอบชื่อและเนื้อหารูปแบบ", "The server did not accept this request. Check the format name and content."),
    forbidden: copy("คุณไม่มีสิทธิ์ทำรายการนี้", "You do not have permission for this action."),
    denied: copy("พื้นที่ทำงานนี้ไม่มีสิทธิ์ใช้รูปแบบการพิมพ์", "Print layouts are not available in this workspace."),
    expired: copy("เซสชันหมดอายุ โปรดเข้าสู่ระบบใหม่", "Your session expired. Sign in again."),
    unavailable: copy("ไม่สามารถติดต่อบริการรูปแบบการพิมพ์ได้ในขณะนี้", "The print layout service is unavailable right now."),
  } satisfies Record<Issue, string>)[issue];
  const status = notice && ({
    create: copy("บันทึกรูปแบบฉบับแรกแล้ว ยังไม่เปิดใช้งานทางคลินิก", "Initial format saved. It remains disabled for clinical use."),
    save: copy("บันทึกฉบับร่างแล้ว รูปแบบที่ใช้งานอยู่ยังไม่เปลี่ยน", "Draft saved. The applied format has not changed."),
    apply: copy("นำฉบับร่างไปใช้กับรูปแบบแล้ว โดยไม่ได้เปิดใช้งานทางคลินิก", "Draft applied to format. Clinical use was not enabled."),
  } satisfies Record<Action, string>)[notice];
  const reloadTarget = view === "format" ? name : createRecoveryTarget;
  const blocked = pending || Boolean(recovery) || Boolean(confirm);

  return (
    <div className="print-layout-editor">
      {view === "list" ? <>
        <div className="ple-toolbar">
          <form onSubmit={(event) => { event.preventDefault(); void list(1, query.trim()); }}>
            <label className="ple-control">
              {copy("ค้นหาชื่อรูปแบบหรือป้ายชื่อช่อง", "Search format names or field labels")}
              <input ref={search} type="search" value={query} maxLength={90} onChange={(event) => setQuery(event.target.value)} />
            </label>
            <Button type="submit">{copy("ค้นหา", "Search")}</Button>
          </form>
          {listing?.canCreate && <Button variant="primary" disabled={Boolean(unknownCreation)} onClick={create}>{copy("รูปแบบใหม่", "New format")}</Button>}
        </div>
        {unknownCreation && (
          <div className="ple-feedback">
            <p>{copy("ยังยืนยันการสร้างรูปแบบไม่ได้ ตรวจสอบรูปแบบนี้ก่อนสร้างใหม่", "Creation is unconfirmed. Check this format before creating another.")}</p>
            <Button disabled={pending} onClick={() => open(unknownCreation)}>{copy("ตรวจสอบรูปแบบที่บันทึก", "Check saved format")}</Button>
          </div>
        )}
        {listing && (
          listing.items.length ? (
            <ul className="ple-formats">
              {listing.items.map((item) => (
                <li key={item.name}>
                  <Button variant="ghost" onClick={() => open(item.name)}>{item.name}</Button>
                  {item.hasDraft && <Badge tone="warning">{copy("มีฉบับร่าง", "Draft saved")}</Badge>}
                </li>
              ))}
            </ul>
          ) : (
            <p className="ple-empty">{searchTerm
              ? copy("ไม่พบรูปแบบที่ตรงกับคำค้น", "No formats match this search.")
              : copy("ยังไม่มีรูปแบบการพิมพ์บันทึกทางคลินิก", "No Clinical Note print formats yet.")}</p>
          )
        )}
        {listing && (page > 1 || listing.hasNext) && (
          <nav className="ple-actions" aria-label={copy("หน้ารายการรูปแบบ", "Format pages")}>
            <Button disabled={page === 1} onClick={() => void list(page - 1, searchTerm)}>{copy("ก่อนหน้า", "Previous")}</Button>
            <span>{copy(`หน้า ${page}`, `Page ${page}`)}</span>
            <Button disabled={!listing.hasNext} onClick={() => void list(page + 1, searchTerm)}>{copy("ถัดไป", "Next")}</Button>
          </nav>
        )}
      </> : (
        <header className="ple-toolbar ple-toolbar--editor">
          <div>
            <Button variant="ghost" disabled={pending || Boolean(confirm) || Boolean(sharedDraft)} onClick={() => dirty ? setConfirm("back") : back()}>
              {copy("กลับไปรายการรูปแบบ", "Back to formats")}
            </Button>
            <h3 ref={heading} tabIndex={-1}>{view === "new" ? copy("รูปแบบใหม่", "New format") : name}</h3>
          </div>
          <div className="ple-actions">
            {record && <Badge tone={record.hasDraft ? "warning" : "neutral"}>{record.hasDraft
              ? copy("ฉบับร่างที่บันทึกแล้ว", "Saved draft")
              : copy("รูปแบบที่บันทึกแล้ว", "Saved format")}</Badge>}
            {dirty && <Badge tone="info">{copy("ยังไม่ได้บันทึก", "Unsaved changes")}</Badge>}
          </div>
        </header>
      )}
      <div role="status" className="ple-status">
        {pending ? copy("กำลังดำเนินการ…", "Working…") : status}
      </div>
      {sharedDraft && (
        <section className="ple-feedback" aria-labelledby={sharedDraftHeadingId}>
          <h4 ref={sharedDraftHeading} id={sharedDraftHeadingId} tabIndex={-1}>
            {copy("มีฉบับร่างที่ใช้ร่วมกัน", "A shared draft already exists")}
          </h4>
          <p>{copy(
            "ฉบับร่างนี้อาจมีการแก้ไขจากผู้ดูแลคนอื่น หากทำต่อ ระบบจะเปิดฉบับร่างนี้ การบันทึกครั้งถัดไปจะอัปเดตฉบับร่างที่ใช้ร่วมกัน และการทำต่อในขั้นนี้จะยังไม่บันทึกหรือนำไปใช้",
            "This draft may contain another admin’s edits. Continuing opens that draft. Your next save updates the shared draft. Continuing does not save or apply anything.",
          )}</p>
          <div className="ple-actions">
            <Button onClick={back}>{copy("ยกเลิกและกลับไปรายการรูปแบบ", "Cancel and return to formats")}</Button>
            <Button variant="primary" onClick={() => accept(sharedDraft)}>{copy("ทำต่อด้วยฉบับร่างที่ใช้ร่วมกัน", "Continue with shared draft")}</Button>
          </div>
        </section>
      )}
      {!sharedDraft && (problem || recovery || confirm) && (
        <div className="ple-feedback">
          {(problem || recovery) && <p role="alert">{problem ?? copy("โปรดตรวจสอบรูปแบบที่บันทึกไว้ก่อนทำต่อ", "Reload the saved format before continuing.")}</p>}
          {recovery && !pending && !confirm && (
            reloadTarget
              ? <Button onClick={() => dirty ? setConfirm("reload") : void read(reloadTarget)}>{copy("โหลดรูปแบบที่บันทึกไว้อีกครั้ง", "Reload saved format")}</Button>
              : <Button onClick={back}>{copy("โหลดรายการรูปแบบอีกครั้ง", "Reload format list")}</Button>
          )}
          {confirm && <>
            <p>{copy("การเปลี่ยนแปลงที่ยังไม่ได้บันทึกในหน้านี้จะหายไป", "Unsaved edits on this page will be lost.")}</p>
            <div className="ple-actions">
              <Button variant="primary" onClick={() => confirm === "back" ? back() : void read(reloadTarget)}>
                {confirm === "back"
                  ? copy("ทิ้งการแก้ไขและกลับ", "Discard edits and go back")
                  : copy("โหลดใหม่และทิ้งการแก้ไข", "Reload and discard local edits")}
              </Button>
              <Button onClick={() => setConfirm(undefined)}>{copy("ยกเลิก", "Cancel")}</Button>
            </div>
          </>}
          {!recovery && !confirm && view === "format" && !record && !pending && !permissionLost &&
            <Button onClick={() => void read(name)}>{copy("โหลดรูปแบบที่บันทึกไว้อีกครั้ง", "Reload saved format")}</Button>}
        </div>
      )}
      {layout && !permissionLost && !sharedDraft && <>
        {view === "new" && (
          <label className="ple-control ple-title">
            {copy("ชื่อรูปแบบ", "Format title")}
            <input value={title} maxLength={90} disabled={blocked} onChange={(event) => {
              setTitle(event.target.value);
              setIssue(undefined);
            }} />
          </label>
        )}
        {view === "format" && !writable && <p className="pc-note">{copy("ดูได้เท่านั้น คุณไม่มีสิทธิ์แก้ไขรูปแบบนี้", "Read only. You cannot edit this format.")}</p>}
        <PrintLayoutCanvas key={canvasVersion} layout={layout} disabled={blocked || !writable} readOnly={!writable} onChange={(next) => {
          setLayout(next);
          setNotice(undefined);
          if (issue === "content" || issue === "invalid") setIssue(undefined);
        }} />
        {(writable || canApply) && (
          <footer className="ple-toolbar ple-save">
            <p>{view === "new"
              ? copy("สร้างรูปแบบฉบับแรกโดยยังไม่เปิดใช้งาน ไม่ตั้งเป็นค่าเริ่มต้นหรือกำหนดให้แพทย์", "Creates an initial saved format, disabled for clinical use. It does not set a default or assign a physician.")
              : copy("บันทึกฉบับร่างก่อนนำไปใช้ การนำไปใช้เปลี่ยนเฉพาะการจัดวางที่บันทึกไว้ ไม่ได้เปิดใช้งานทางคลินิก", "Save changes as a draft before applying. Applying only updates the saved layout; it does not enable clinical use.")}</p>
            <div className="ple-actions">
              {view === "new"
                ? <Button variant="primary" disabled={blocked || !title.trim()} onClick={() => void write("create")}>{copy("สร้างรูปแบบ", "Create format")}</Button>
                : <>
                  {writable && <Button variant={dirty ? "primary" : "secondary"} disabled={blocked || !dirty} onClick={() => void write("save")}>{copy("บันทึกฉบับร่าง", "Save draft")}</Button>}
                  {canApply && <Button variant={!dirty && record?.hasDraft ? "primary" : "secondary"} disabled={blocked || dirty || !record?.hasDraft} onClick={() => void write("apply")}>{copy("นำฉบับร่างที่บันทึกไปใช้", "Apply saved draft")}</Button>}
                </>}
            </div>
          </footer>
        )}
      </>}
    </div>
  );
}

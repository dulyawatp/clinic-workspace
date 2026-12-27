import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Badge, Button } from "../../design/components";
import { certificateLayoutPrefix, certificateLayoutTitle } from "../../transport/native/certificate-formats";
import {
  applyPrintLayoutDraft,
  createPrintLayout,
  type LayoutPage,
  type LayoutRecord,
  listPrintLayouts,
  loadAppliedPrintLayout,
  loadPrintLayout,
  previewPrintLayout,
  publishPrintLayout,
  savePrintLayoutDraft,
} from "../../transport/native/print-layouts";
import { PrintLayoutCanvas } from "./PrintLayoutCanvas";
import { parsePrintLayout, type PrintLayout } from "./print-layout";
import { usePrintLayoutCopy } from "./print-layout-copy";
import "./print-layout-editor.css";

type Failure = Exclude<Awaited<ReturnType<typeof loadPrintLayout>>["kind"], "ready">;
type Issue = Failure | "unsupported" | "applied" | "content" | "title";
type Action = "create" | "save" | "apply";
type Preview =
  | { kind: "loading" }
  | { kind: "ready"; url: string; inline: boolean }
  | { kind: "failed"; failure: Failure };

function blankLayout(): PrintLayout {
  return { header: { columns: [] }, footer: { columns: [] }, sections: [{ label: "", columns: [{ label: "", fields: [] }] }] };
}

export default function PrintLayoutEditor() {
  const copy = usePrintLayoutCopy();
  const request = useRef<AbortController | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const sharedDraftHeading = useRef<HTMLHeadingElement>(null);
  const sharedDraftHeadingId = useId();
  const previewHeading = useRef<HTMLHeadingElement>(null);
  const previewHeadingId = useId();
  const previewTrigger = useRef<HTMLButtonElement | null>(null);
  const restorePreviewFocus = useRef(false);
  const previewUrl = useRef<string>();
  const search = useRef<HTMLInputElement>(null);
  const publicationInput = useRef<HTMLInputElement>(null);
  const publicationTrigger = useRef<HTMLButtonElement | null>(null);
  const publishHeadingId = useId();
  const publishScopeId = useId();
  const publishTitleErrorId = useId();
  const [pending, setPending] = useState(false);
  const [listing, setListing] = useState<LayoutPage>();
  const [page, setPage] = useState(1);
  const [query, setQuery] = useState("");
  const [searchTerm, setSearchTerm] = useState("");
  const [view, setView] = useState<"list" | "new" | "format">("list");
  const [name, setName] = useState("");
  const [title, setTitle] = useState("");
  const [record, setRecord] = useState<LayoutRecord>();
  const [loaded, setLoaded] = useState(false);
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
  const [preview, setPreview] = useState<Preview>();
  const [publicationTitle, setPublicationTitle] = useState<string>();
  const [publicationFeedback, setPublicationFeedback] = useState<{ kind: Failure | "ready"; name: string }>();
  const showingPreview = Boolean(preview);
  const publicationTitleResult = certificateLayoutTitle.safeParse(publicationTitle?.trim());
  const invalidPublicationTitle = Boolean(publicationTitle?.trim()) && !publicationTitleResult.success;

  const start = useCallback(() => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setPending(true);
    return controller;
  }, []);

  const finish = useCallback((controller: AbortController) => {
    if (request.current !== controller || controller.signal.aborted) return false;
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

  const clearPreviewUrl = useCallback(() => {
    if (previewUrl.current) URL.revokeObjectURL(previewUrl.current);
    previewUrl.current = undefined;
  }, []);
  useEffect(() => {
    void list(1, "");
    return () => {
      request.current?.abort();
      clearPreviewUrl();
    };
  }, [list, clearPreviewUrl]);

  useEffect(() => {
    if (sharedDraft) sharedDraftHeading.current?.focus();
    else if (view === "list") search.current?.focus();
    else heading.current?.focus();
  }, [view, sharedDraft]);
  useEffect(() => {
    if (showingPreview) previewHeading.current?.focus();
    else if (restorePreviewFocus.current) {
      restorePreviewFocus.current = false;
      previewTrigger.current?.focus();
    }
  }, [showingPreview]);
  const publishing = publicationTitle !== undefined;
  useEffect(() => {
    if (publishing) publicationInput.current?.focus();
  }, [publishing]);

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
    setPublicationFeedback((previous) => previous?.kind === "uncertain" ? previous : undefined);
    const result = await loadPrintLayout(target, controller.signal);
    if (!finish(controller)) return;
    if (result.kind === "ready") {
      const next = result.value;
      setLoaded(true);
      if (next.hasDraft && (next.canWrite || next.canApply)) setSharedDraft(next);
      else accept(next);
    } else setIssue(result.kind === "invalid" ? "unsupported" : result.kind);
  }

  function open(target: string) {
    if (view !== "list" || request.current) return;
    setView("format");
    setName(target);
    setRecord(undefined);
    setLoaded(false);
    setLayout(undefined);
    setBaseline("");
    setRecovery(unknownCreation === target ? "uncertain" : undefined);
    void read(target);
  }

  const canStartNew = view === "list" && Boolean(listing?.canCreate) && !unknownCreation;
  function beginNew(initial: PrintLayout) {
    setView("new");
    setName("");
    setTitle("");
    setRecord(undefined);
    setLoaded(false);
    setSharedDraft(undefined);
    setRecovery(undefined);
    setCreateRecoveryTarget("");
    setConfirm(undefined);
    setLayout(initial);
    setBaseline(JSON.stringify(initial));
    setIssue(undefined);
    setNotice(undefined);
    setCanvasVersion((version) => version + 1);
  }

  function create() {
    if (!canStartNew || request.current) return;
    beginNew(blankLayout());
  }

  async function duplicate(target: string) {
    if (!canStartNew || request.current) return;
    const controller = start();
    setIssue(undefined);
    const result = await loadAppliedPrintLayout(target, controller.signal);
    if (!finish(controller)) return;
    if (result.kind !== "ready") {
      setIssue(result.kind === "invalid" ? "applied" : result.kind);
      return;
    }
    if (result.value.name !== target) {
      setIssue("unavailable");
      return;
    }
    try {
      beginNew(parsePrintLayout(result.value.format_data));
    } catch {
      setIssue("applied");
    }
  }

  const raw = layout ? JSON.stringify(layout) : "";
  const dirty = raw !== baseline || (view === "new" && title.trim() !== "");
  const permissionLost = issue === "denied" || issue === "expired" || issue === "forbidden";
  const writable = !permissionLost && (view === "new" || Boolean(record?.canWrite));
  const canApply = !permissionLost && Boolean(record?.canApply);
  const canPublish = view === "format" && loaded && Boolean(record?.modified.trim()) && Boolean(layout) &&
    listing?.canCreate === true && listing.certificateFields === true && !permissionLost &&
    !sharedDraft && !unknownCreation && publicationFeedback?.kind !== "uncertain";

  async function publish() {
    if (!canPublish || !record || request.current || dirty || recovery || confirm || preview ||
        publicationTitle === undefined) return;
    if (!publicationTitleResult.success) return;
    const controller = start();
    setIssue(undefined);
    setNotice(undefined);
    setPublicationFeedback(undefined);
    const result = await publishPrintLayout(record.name, record.modified, publicationTitleResult.data, controller.signal)
      .catch(() => ({ kind: "uncertain" as const }));
    if (!finish(controller)) return;
    setPublicationTitle(undefined);
    setPublicationFeedback({
      kind: result.kind,
      name: result.kind === "ready" ? result.value.name : certificateLayoutPrefix + publicationTitleResult.data,
    });
    if (result.kind === "conflict") setRecovery("conflict");
    if (result.kind === "forbidden" || result.kind === "expired" || result.kind === "denied") setIssue(result.kind);
    heading.current?.focus();
  }

  async function openPreview() {
    if (request.current || preview || recovery || confirm || sharedDraft || publishing || permissionLost || !layout) return;
    const controller = start();
    setPreview({ kind: "loading" });
    const result = await previewPrintLayout(raw, record && { name: record.name, modified: record.modified }, controller.signal);
    if (!finish(controller)) return;
    if (result.kind !== "ready") {
      if (record && result.kind === "conflict") setRecovery("conflict");
      setPreview({ kind: "failed", failure: result.kind });
      return;
    }
    try {
      const url = URL.createObjectURL(result.value);
      previewUrl.current = url;
      setPreview({ kind: "ready", url, inline: navigator.pdfViewerEnabled === true });
    } catch {
      setPreview({ kind: "failed", failure: "unavailable" });
    }
  }
  function closePreview() {
    request.current?.abort();
    request.current = null;
    setPending(false);
    clearPreviewUrl();
    restorePreviewFocus.current = true;
    setPreview(undefined);
  }

  async function write(action: Action) {
    if (request.current || recovery || confirm || sharedDraft || publishing || !layout) return;
    if (action === "apply") {
      if (!canApply || !record?.hasDraft || dirty) return;
    } else if (!writable || (action === "save" && !record)) return;
    if (action === "create" && (view !== "new" || unknownCreation)) return;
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
    setPublicationFeedback((previous) => previous?.kind === "uncertain" ? previous : undefined);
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
    setLoaded(false);
    setSharedDraft(undefined);
    setLayout(undefined);
    setRecovery(undefined);
    setCreateRecoveryTarget("");
    setConfirm(undefined);
    setNotice(undefined);
    setPublicationTitle(undefined);
    setPublicationFeedback((previous) => previous?.kind === "uncertain" ? previous : undefined);
    void list(page, searchTerm);
  }

  const problem = issue && ({
    conflict: copy("มีการเปลี่ยนแปลงรูปแบบนี้ที่เซิร์ฟเวอร์ โปรดโหลดรูปแบบที่บันทึกไว้อีกครั้งก่อนทำต่อ", "The saved format changed. Reload it before making another write."),
    uncertain: copy("ยังยืนยันผลการบันทึกไม่ได้ โปรดโหลดรูปแบบที่บันทึกไว้อีกครั้ง อย่าบันทึกซ้ำ", "The write could not be confirmed. Reload the saved format; do not submit it again."),
    unsupported: copy("รูปแบบนี้มีการตั้งค่าที่ตัวแก้ไขไม่รองรับ จึงไม่สามารถแก้ไขได้", "This format uses unsupported settings. It cannot be edited here."),
    applied: copy("รูปแบบที่นำไปใช้ยังไม่มีข้อมูลที่ทำสำเนาได้", "There is no usable applied layout to duplicate."),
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
  const blocked = pending || Boolean(recovery) || Boolean(confirm) || publishing;
  const publicationError = publicationFeedback && (publicationFeedback.kind === "uncertain"
    ? copy("ยังยืนยันการเผยแพร่ไม่ได้ ตรวจสอบชื่อนี้ในรายการแบบฟอร์มใบรับรองแพทย์ก่อน อย่าเผยแพร่ซ้ำ",
      "Publication could not be confirmed. Check this name in Medical certificate templates. Do not publish again.")
    : publicationFeedback.kind === "conflict"
      ? copy("รูปแบบต้นฉบับเปลี่ยนไปหรือชื่อนี้ถูกใช้แล้ว โหลดต้นฉบับใหม่และตรวจสอบชื่อในรายการแบบฟอร์มใบรับรองแพทย์",
        "The source changed or this title is already in use. Reload the saved source and check the title in Medical certificate templates.")
      : publicationFeedback.kind === "invalid" || publicationFeedback.kind === "unavailable"
        ? copy("เผยแพร่ไม่ได้ ตรวจสอบชื่อและการตั้งค่าใบรับรองแพทย์", "Could not publish. Check the title and certificate settings.")
        : undefined);
  const previewTitle = copy("ตัวอย่าง PDF", "PDF preview");
  const previewFailure = preview?.kind === "failed" && ({
    expired: copy("เซสชันหมดอายุ โปรดเข้าสู่ระบบใหม่", "Your session expired. Sign in again."),
    forbidden: copy("คุณไม่มีสิทธิ์ดูตัวอย่าง PDF นี้", "You do not have permission to preview this PDF."),
    denied: copy("พื้นที่ทำงานนี้ไม่มีสิทธิ์ดูตัวอย่าง PDF", "PDF preview is not available in this workspace."),
    conflict: copy("รูปแบบที่บันทึกไว้เปลี่ยนแล้ว โปรดตรวจสอบการแก้ไขก่อนโหลดรูปแบบใหม่", "The saved format changed. Review your edits before reloading the saved format."),
    invalid: copy("ไม่สามารถใช้รูปแบบนี้สร้างตัวอย่างได้ โปรดตรวจสอบเนื้อหารูปแบบ", "This layout cannot be previewed. Check the layout content."),
    unavailable: copy("สร้างตัวอย่าง PDF ไม่ได้ โปรดกลับไปแก้ไขแล้วลองอีกครั้ง", "Could not generate the PDF preview. Go back to editing and try again."),
    uncertain: copy("สร้างตัวอย่าง PDF ไม่ได้ โปรดกลับไปแก้ไขแล้วลองอีกครั้ง", "Could not generate the PDF preview. Go back to editing and try again."),
  } satisfies Record<Failure, string>)[preview.failure];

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
          {listing?.canCreate && <Button variant="primary" disabled={pending || !canStartNew} onClick={create}>{copy("รูปแบบใหม่", "New format")}</Button>}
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
                  <div className="ple-format-details">
                    <Button variant="ghost" disabled={pending} onClick={() => open(item.name)}>{item.name}</Button>
                    {item.hasDraft && <Badge tone="warning">{copy("มีฉบับร่าง", "Draft saved")}</Badge>}
                  </div>
                  {listing.canCreate && <Button
                    className="ple-format-duplicate"
                    disabled={pending || !canStartNew}
                    aria-label={copy(`ทำสำเนา ${item.name}`, `Duplicate ${item.name}`)}
                    onClick={() => void duplicate(item.name)}
                  >
                    {copy("ทำสำเนา", "Duplicate")}
                  </Button>}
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
            {!preview && <Button variant="ghost" disabled={pending || Boolean(confirm) || Boolean(sharedDraft) || publishing} onClick={() => dirty ? setConfirm("back") : back()}>
              {copy("กลับไปรายการรูปแบบ", "Back to formats")}
            </Button>}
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
      {!preview && <div role="status" className="ple-status">
        {pending ? copy("กำลังดำเนินการ…", "Working…") : publicationFeedback?.kind === "ready"
          ? <>{copy("เผยแพร่แล้ว:", "Published:")} <bdi>{publicationFeedback.name}</bdi></>
          : status}
      </div>}
      {publicationError && <div className="ple-feedback" role="alert">
        <strong><bdi>{publicationFeedback?.name}</bdi></strong>
        <p>{publicationError}</p>
      </div>}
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
      {!preview && !sharedDraft && (problem || recovery || confirm) && (
        <div className="ple-feedback">
          {(problem || (recovery && !publicationError)) && <p role="alert">{problem ?? copy("โปรดตรวจสอบรูปแบบที่บันทึกไว้ก่อนทำต่อ", "Reload the saved format before continuing.")}</p>}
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
      {preview && (
        <section className="ple-pdf" aria-labelledby={previewHeadingId} onKeyDown={(event) => {
          if (event.key === "Escape") closePreview();
        }}>
          <div className="ple-toolbar ple-pdf__toolbar">
            <h4 ref={previewHeading} id={previewHeadingId} tabIndex={-1}>{previewTitle}</h4>
            <div className="ple-actions">
              <Button onClick={closePreview}>{copy("กลับไปแก้ไข", "Back to editing")}</Button>
              {preview.kind === "ready" && <>
                <a className="pc-button pc-button--secondary" href={preview.url} download="sample-print-layout.pdf">
                  {copy("ดาวน์โหลด", "Download")}
                </a>
                <a className="pc-button pc-button--primary" href={preview.url} target="_blank" rel="noopener noreferrer">
                  {copy("เปิดเพื่อพิมพ์", "Open to print")}
                </a>
              </>}
            </div>
          </div>
          {preview.kind === "failed" ? <div className="ple-feedback"><p role="alert">{previewFailure}</p></div> : (
            <div className={preview.kind === "ready" ? "ple-pdf__notice" : "pc-note"} role="status">
              {preview.kind === "loading" ? copy("กำลังสร้างตัวอย่าง PDF…", "Generating PDF preview…") : copy(
                "ใช้ข้อมูลตัวอย่างเท่านั้น การดูตัวอย่างจะไม่บันทึกหรือนำการแก้ไขไปใช้",
                "Sample data only. Previewing does not save or apply changes.",
              )}
            </div>
          )}
          {preview.kind === "ready" && (preview.inline ? (
            <iframe className="ple-pdf__frame" src={`${preview.url}#view=Fit`} title={previewTitle}
              referrerPolicy="no-referrer" onErrorCapture={() => setPreview((current) =>
                current === preview ? { ...preview, inline: false } : current)} />
          ) : (
            <p className="pc-note">{copy(
              "เบราว์เซอร์ไม่สามารถแสดง PDF ที่นี่ได้ เปิดเพื่อพิมพ์หรือดาวน์โหลดไฟล์เดียวกันได้",
              "This browser cannot display the PDF here. Open it to print or download the same file.",
            )}</p>
          ))}
        </section>
      )}
      {layout && !permissionLost && !sharedDraft && <div className="ple-editing" hidden={showingPreview}>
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
        <PrintLayoutCanvas key={canvasVersion} layout={layout} disabled={showingPreview || blocked || !writable} readOnly={!writable}
          certificateFields={listing?.certificateFields === true} onChange={(next) => {
          setLayout(next);
          setNotice(undefined);
          if (issue === "content" || issue === "invalid") setIssue(undefined);
        }} />
        <footer className="ple-toolbar ple-save">
          {(writable || canApply) && <p>{view === "new"
            ? copy("สร้างรูปแบบฉบับแรกโดยยังไม่เปิดใช้งาน ไม่ตั้งเป็นค่าเริ่มต้นหรือกำหนดให้แพทย์", "Creates an initial saved format, disabled for clinical use. It does not set a default or assign a physician.")
            : copy("บันทึกฉบับร่างก่อนนำไปใช้ การนำไปใช้เปลี่ยนเฉพาะการจัดวางที่บันทึกไว้ ไม่ได้เปิดใช้งานทางคลินิก", "Save changes as a draft before applying. Applying only updates the saved layout; it does not enable clinical use.")}</p>}
          <div className="ple-actions">
            <Button disabled={blocked} onClick={(event) => {
              previewTrigger.current = event.currentTarget;
              void openPreview();
            }}>
              {copy("ดูตัวอย่าง PDF", "Preview PDF")}
            </Button>
            {view === "new"
              ? <Button variant="primary" disabled={blocked || !title.trim()} onClick={() => void write("create")}>{copy("สร้างรูปแบบ", "Create format")}</Button>
              : <>
                {writable && <Button variant={dirty ? "primary" : "secondary"} disabled={blocked || !dirty} onClick={() => void write("save")}>{copy("บันทึกฉบับร่าง", "Save draft")}</Button>}
                {canApply && <Button variant={!dirty && record?.hasDraft ? "primary" : "secondary"} disabled={blocked || dirty || !record?.hasDraft} onClick={() => void write("apply")}>{copy("นำฉบับร่างที่บันทึกไปใช้", "Apply saved draft")}</Button>}
                {canPublish && <Button disabled={blocked || dirty} aria-expanded={publishing}
                  onClick={(event) => {
                    publicationTrigger.current = event.currentTarget;
                    setPublicationFeedback(undefined);
                    setPublicationTitle("");
                  }}>{copy("เผยแพร่รูปแบบใบรับรองแพทย์", "Publish certificate layout")}</Button>}
              </>}
          </div>
        </footer>
        {publishing && <section className="ple-feedback ple-publication" aria-labelledby={publishHeadingId}>
          <h4 id={publishHeadingId}>{copy("เผยแพร่เป็นรูปแบบใบรับรองแพทย์ใหม่", "Publish as a new certificate layout")}</h4>
          <p id={publishScopeId}>{copy(
            "ระบบจะสร้างรูปแบบใบรับรองแพทย์แยกจากรูปแบบต้นฉบับ โดยใช้เฉพาะรูปแบบที่นำไปใช้แล้ว ไม่ใช่ฉบับร่าง ต้นฉบับและค่าเริ่มต้นจะไม่เปลี่ยน หากต้องการให้แพทย์ใช้ ให้แชร์จากรายการแบบฟอร์มใบรับรองแพทย์",
            "This creates a separate certificate layout using the applied version, not the draft. It does not change the source or default. Share it with a doctor from Medical certificate templates.",
          )}</p>
          <label className="ple-control">
            {copy("ชื่อใบรับรองแพทย์", "Certificate title")}
            <input ref={publicationInput} value={publicationTitle} readOnly={pending}
              aria-invalid={invalidPublicationTitle}
              aria-describedby={invalidPublicationTitle ? publishTitleErrorId : undefined}
              onChange={(event) => setPublicationTitle(event.target.value)} />
          </label>
          {invalidPublicationTitle && (
            <p id={publishTitleErrorId} role="status">{copy("ใช้ชื่อเป็นข้อความบรรทัดเดียวไม่เกิน 90 ตัวอักษร", "Use a plain-text title of up to 90 characters on one line.")}</p>
          )}
          <div className="ple-actions">
            <Button variant="primary" disabled={pending || !publicationTitleResult.success}
              aria-describedby={publishScopeId} onClick={() => void publish()}>
              {copy("ยืนยันการเผยแพร่", "Confirm publication")}
            </Button>
            <Button disabled={pending} onClick={() => {
              setPublicationTitle(undefined);
              requestAnimationFrame(() => publicationTrigger.current?.focus());
            }}>{copy("ยกเลิก", "Cancel")}</Button>
          </div>
        </section>}
      </div>}
    </div>
  );
}

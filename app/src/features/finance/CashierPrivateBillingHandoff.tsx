import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { Badge, Button, Card, DataTable, PageHeader } from "../../design/components";
import { useLocale } from "../../i18n/LocaleProvider";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  canReviewPrivateBillingEstimate,
  HandoffDenied,
  hasPrivateBillingMedication,
  issuePrivateBillingInvoice,
  listPrivateBillingHandoffs,
  previewPrivateBillingInvoice,
  type PrivateBillingQueue,
  type PrivateBillingSnapshot,
  readPrivateBillingHandoff,
  readPrivateBillingInvoiceIssueStatus,
  reviewPrivateBillingEstimate,
} from "../../transport/native/private-billing-handoff";
import "./cashier-private-billing-handoff.css";

export const PRIVATE_BILLING_HANDOFF_QUERY = "?view=billing-handoff";

export function CashierPrivateBillingHandoff() {
  const { locale } = useLocale();
  const th = locale === "th";
  const { status, session, authGeneration } = useSession();
  const [issueAttempts, setIssueAttempts] = useState<ReadonlySet<string>>(() => new Set());
  const attemptKey = (number: string) => JSON.stringify([session?.user.id, number]);
  const canRead = status === "authenticated" && session?.mode === "live" &&
    session.user.roles.length === 1 && session.user.roles[0] === "CAS";
  return (
    <div data-surface="CAS-02">
      <PageHeader
        title={th ? "คิวส่งต่อข้อมูลค่าบริการ" : "Billing handoff queue"}
        breadcrumb={<Link to={ROUTES.invoices}>{th ? "กลับไปยังใบแจ้งหนี้" : "Back to invoices"}</Link>}
      />
      <div className="pc-page__body">
        {canRead ? <HandoffQueue
          key={authGeneration}
          issueAttempted={(number) => issueAttempts.has(attemptKey(number))}
          markIssueAttempt={(number) => setIssueAttempts((previous) => new Set([...previous, attemptKey(number)]))}
        /> : (
          <Card>
            <p role="status" className="pc-note">
              {status === "loading" ? (th ? "กำลังตรวจสอบสิทธิ์…" : "Checking access…")
                : status === "error" ? (th ? "ไม่สามารถเปิดข้อมูลได้ในขณะนี้" : "Could not load the handoff.")
                : (th ? "คุณไม่มีสิทธิ์เปิดข้อมูลนี้" : "Handoff access not permitted.")}
            </p>
          </Card>
        )}
      </div>
    </div>
  );
}

type QueueState = "idle" | "loading" | "denied" | "error" | PrivateBillingQueue;
type LookupState = "loading" | "missing" | "unavailable" | PrivateBillingSnapshot;
type ReadyEstimate = Extract<Awaited<ReturnType<typeof reviewPrivateBillingEstimate>>, { state: "ready" }>;
type ReadyPreview = Extract<Awaited<ReturnType<typeof previewPrivateBillingInvoice>>, { state: "ready" }>;
type IssueState = "review" | "issuing" | "checking" | "unconfirmed" | Awaited<ReturnType<typeof issuePrivateBillingInvoice>> | null;
type SnapshotLine = PrivateBillingSnapshot["rows"][number];

function billingKind(kind: SnapshotLine["kind"], th: boolean) {
  if (kind === "procedure") return th ? "คำขอหัตถการ" : "Procedure order";
  return kind === "medication" ? (th ? "ยา" : "Medication")
    : kind === "lab" ? "Lab" : (th ? "ค่าตรวจแพทย์" : "Consultation");
}

function noChargeLabel(th: boolean) {
  return th ? "ไม่คิดเงิน" : "No charge";
}

function billingQuantity(row: SnapshotLine, format: Intl.NumberFormat, unknown: string) {
  if (row.quantity === null) return unknown;
  const formatted = format.format(row.quantity);
  if (row.kind === "medication") return `${formatted} ${row.stock_uom}`;
  return row.kind === "lab" && row.quantity !== 0 && formatted === format.format(0)
    ? String(row.quantity) : formatted;
}

function HandoffQueue({ issueAttempted, markIssueAttempt }: {
  issueAttempted: (number: string) => boolean;
  markIssueAttempt: (number: string) => void;
}) {
  const { locale } = useLocale();
  const th = locale === "th";
  const [queue, setQueue] = useState<QueueState>("idle");
  const [selected, setSelected] = useState<{ number: string; state: LookupState } | null>(null);
  const [estimate, setEstimate] = useState<"loading" | "unavailable" | ReadyEstimate | null>(null);
  const [preview, setPreview] = useState<"loading" | "unavailable" | ReadyPreview | null>(null);
  const [issue, setIssue] = useState<IssueState>(null);
  const queueRequest = useRef<AbortController | null>(null);
  const detailRequest = useRef<AbortController | null>(null);
  const estimateRequest = useRef<AbortController | null>(null);
  const previewRequest = useRef<AbortController | null>(null);
  const previewContextIsCurrent = useRef<(() => boolean) | null>(null);
  const issueRequest = useRef<AbortController | null>(null);
  const detailHeading = useRef<HTMLHeadingElement>(null);
  const issueReviewHeading = useRef<HTMLHeadingElement>(null);
  const issueTrigger = useRef<HTMLDivElement>(null);
  const issueStatus = useRef<HTMLDivElement>(null);
  const detailId = useId();
  const issueReviewId = useId();
  useEffect(() => () => {
    queueRequest.current?.abort();
    detailRequest.current?.abort();
    estimateRequest.current?.abort();
    previewRequest.current?.abort();
    issueRequest.current?.abort();
  }, []);
  const selectedNumber = selected?.number;
  useEffect(() => {
    if (selectedNumber) detailHeading.current?.focus();
  }, [selectedNumber]);
  useEffect(() => {
    if (issue === "review") issueReviewHeading.current?.focus();
    if (issue === "issuing") issueStatus.current?.focus();
  }, [issue]);

  const queueNotice = {
    idle: "",
    loading: th ? "กำลังโหลดรายการส่งต่อ…" : "Loading billing handoffs…",
    denied: th ? "คุณไม่มีสิทธิ์เปิดข้อมูลนี้" : "Handoff access not permitted.",
    error: th ? "โหลดรายการไม่สำเร็จ ลองโหลดอีกครั้ง" : "Could not load the billing queue. Try loading it again.",
    over_limit: th ? "แสดง 50 นัด คิวนี้ยังมีรายการอื่น" : "Showing 50 appointments. More handoffs are available in this queue.",
    ready: th ? "ยังไม่มีข้อมูลส่งต่อในคิวนี้" : "No handoffs are available in this queue.",
  };
  const detailNotice = {
    loading: th ? "กำลังโหลดข้อมูลที่ส่งต่อ…" : "Loading handoff…",
    missing: th ? "ไม่พบข้อมูลที่เปิดได้สำหรับการค้นหานี้" : "No handoff is available for this lookup.",
    unavailable: th ? "ไม่สามารถเปิดข้อมูลได้ในขณะนี้" : "Could not load the handoff.",
  };
  const snapshot = selected && typeof selected.state !== "string" ? selected.state : null;
  const hasMedication = snapshot !== null && hasPrivateBillingMedication(snapshot);
  const hasProcedure = snapshot?.rows.some((row) => row.kind === "procedure");
  const canReviewPricing = snapshot !== null && canReviewPrivateBillingEstimate(snapshot);
  const readyEstimate = canReviewPricing && typeof estimate === "object" ? estimate : null;
  const readyPreview = canReviewPricing && typeof preview === "object" ? preview : null;
  const attempted = snapshot !== null && issueAttempted(snapshot.appointment_number);

  function clearPricing() {
    estimateRequest.current?.abort();
    estimateRequest.current = null;
    setEstimate(null);
    previewRequest.current?.abort();
    previewRequest.current = null;
    previewContextIsCurrent.current = null;
    setPreview(null);
    issueRequest.current?.abort();
    issueRequest.current = null;
    setIssue(null);
  }

  async function loadQueue() {
    if (queueRequest.current) return;
    clearPricing();
    detailRequest.current?.abort();
    detailRequest.current = null;
    setSelected(null);
    const request = new AbortController();
    queueRequest.current = request;
    setQueue("loading");
    try {
      const result = await listPrivateBillingHandoffs(request.signal);
      if (!request.signal.aborted) setQueue(result);
    } catch (error) {
      if (!request.signal.aborted) setQueue(error instanceof HandoffDenied ? "denied" : "error");
    } finally {
      if (queueRequest.current === request) queueRequest.current = null;
    }
  }

  async function openDetail(number: string) {
    clearPricing();
    detailRequest.current?.abort();
    const request = new AbortController();
    detailRequest.current = request;
    setSelected({ number, state: "loading" });
    try {
      const snapshot = await readPrivateBillingHandoff(number, request.signal);
      if (!request.signal.aborted) setSelected({ number, state: snapshot.state === "ready" ? snapshot : "missing" });
    } catch (error) {
      if (!request.signal.aborted) {
        if (error instanceof HandoffDenied) {
          setSelected(null);
          setQueue("denied");
        } else {
          setSelected({ number, state: "unavailable" });
        }
      }
    } finally {
      if (detailRequest.current === request) detailRequest.current = null;
    }
  }

  async function reviewEstimate() {
    if (estimateRequest.current || !snapshot || !canReviewPricing) return;
    const request = new AbortController();
    estimateRequest.current = request;
    setEstimate("loading");
    try {
      const result = await reviewPrivateBillingEstimate(snapshot, request.signal);
      if (!request.signal.aborted) setEstimate(result.state === "ready" ? result : "unavailable");
    } catch (error) {
      if (!request.signal.aborted) {
        if (error instanceof HandoffDenied) {
          clearPricing();
          setSelected(null);
          setQueue("denied");
        } else {
          setEstimate("unavailable");
        }
      }
    } finally {
      if (estimateRequest.current === request) estimateRequest.current = null;
    }
  }

  async function showPreview() {
    if (previewRequest.current || issueRequest.current || attempted || !snapshot || !canReviewPricing) return;
    setIssue(null);
    const request = new AbortController();
    previewRequest.current = request;
    previewContextIsCurrent.current = captureClinicRequestContext();
    setPreview("loading");
    try {
      const result = await previewPrivateBillingInvoice(snapshot, request.signal);
      if (!request.signal.aborted) setPreview(result.state === "ready" ? result : "unavailable");
    } catch (error) {
      if (!request.signal.aborted) {
        if (error instanceof HandoffDenied) {
          clearPricing();
          setSelected(null);
          setQueue("denied");
        } else {
          setPreview("unavailable");
        }
      }
    } finally {
      if (previewRequest.current === request) previewRequest.current = null;
    }
  }

  async function confirmIssue() {
    const contextIsCurrent = previewContextIsCurrent.current;
    if (issue !== "review" || !readyPreview?.issue_review || previewRequest.current ||
      !contextIsCurrent?.() || issueRequest.current || attempted) return;
    const request = new AbortController();
    issueRequest.current = request;
    const stillCurrent = () => !request.signal.aborted && contextIsCurrent();
    markIssueAttempt(readyPreview.appointment_number);
    estimateRequest.current?.abort();
    setEstimate(null);
    setPreview(null);
    setIssue("issuing");
    try {
      let result;
      try {
        result = await issuePrivateBillingInvoice(readyPreview, request.signal);
      } catch (error) {
        if (!stillCurrent()) return;
        if (error instanceof HandoffDenied) throw error;
        setIssue("checking");
        result = await readPrivateBillingInvoiceIssueStatus(readyPreview, request.signal);
      }
      if (stillCurrent()) setIssue(result);
    } catch {
      if (stillCurrent()) setIssue("unconfirmed");
    } finally {
      if (issueRequest.current === request) issueRequest.current = null;
    }
  }

  return (
    <Card
      className="cashier-handoff-queue"
      title={th ? "ข้อมูลที่ส่งต่อ" : "Available handoffs"}
      hint={th
        ? "เลือกเลขที่นัดเพื่อดูข้อมูล ณ เวลาที่ส่ง ไม่ใช่รายการค้างชำระ"
        : "Choose an appointment to see what was handed off. This is not a list of unpaid visits."}
    >
      <div className="pc-stack">
        <div>
          <Button variant="primary" disabled={queue === "loading"} onClick={() => void loadQueue()}>
            {th ? "โหลดรายการส่งต่อค่าบริการ" : "Load billing handoffs"}
          </Button>
        </div>
        <p role="status" className="pc-note">
          {typeof queue === "string" ? queueNotice[queue]
            : queue.truncated ? queueNotice.over_limit : queue.numbers.length ? "" : queueNotice.ready}
        </p>
        {typeof queue !== "string" && queue.numbers.length > 0 && (
          <DataTable
            caption={th ? "นัดที่มีข้อมูลส่งต่อ" : "Appointments with handoffs"}
            columns={[
              { key: "number", label: th ? "เลขที่นัด" : "Appointment number" },
              { key: "open", label: th ? "ข้อมูลที่ส่งต่อ" : "Handoff" },
            ]}
            rows={queue.numbers.map((number) => [
              <bdi className="ops-mono">{number}</bdi>,
              <Button
                aria-label={th ? `เปิดข้อมูลนัด ${number}` : `Open handoff for ${number}`}
                aria-expanded={selected?.number === number}
                aria-controls={selected?.number === number ? detailId : undefined}
                onClick={() => void openDetail(number)}
              >
                {th ? "เปิดข้อมูล" : "Open handoff"}
              </Button>,
            ])}
          />
        )}
        {selected && (
          <section id={detailId} aria-labelledby={`${detailId}-heading`} className="pc-stack cashier-handoff-review">
            <h3 id={`${detailId}-heading`} ref={detailHeading} tabIndex={-1}>
              {th ? "ข้อมูล ณ เวลาที่ส่ง" : "Handoff snapshot"}
            </h3>
            {typeof selected.state !== "string" && (
              <p className="pc-note cashier-handoff-appointment"><strong>{th ? "เลขที่นัด:" : "Appointment number:"}</strong>{" "}
                <bdi className="ops-mono">{selected.state.appointment_number}</bdi></p>
            )}
            <div role="status">
              {typeof selected.state === "string" ? <p className="pc-note">{detailNotice[selected.state]}</p> : !canReviewPricing ? (
                <div className="pc-banner pc-banner--warn">
                  <div className="pc-banner__body">
                    <div className="pc-banner__title">{th
                      ? "นัดนี้ยังดูราคาประเมินและตัวอย่างใบแจ้งหนี้ไม่ได้"
                      : "Estimate and invoice preview are unavailable for this visit."}</div>
                    <div>{th
                      ? "ตรวจสอบรายการที่ส่งต่อด้านล่าง นัดนี้อาจยังมีค่าใช้จ่าย"
                      : "Check the handoff lines below. Unavailable pricing does not mean there is no charge."}</div>
                  </div>
                </div>
              ) : (
                <div className={readyEstimate ? "pc-banner" : "pc-banner pc-banner--warn"}>
                  <div className="pc-banner__body">
                    <div className="pc-banner__title">{readyEstimate
                      ? (th ? "ราคาประเมินเท่านั้น" : "Estimate only")
                      : (th ? "ยังไม่ได้ยืนยันราคาและยอดรวม" : "Prices and total not confirmed")}</div>
                    {readyEstimate && <div>{th ? "ประเมินเฉพาะรายการที่คิดเงินตามราคาขายก่อนภาษีและส่วนลด"
                      : "Billable items are estimated at selling prices before taxes and discounts."}</div>}
                    <div>{readyEstimate
                      ? (th
                        ? "ไม่ใช่ใบแจ้งหนี้ปัจจุบันหรือยอดที่ต้องชำระ ยังไม่ได้ออกใบแจ้งหนี้หรือรับชำระเงินจากการตรวจราคานี้"
                        : "This is not a current invoice or amount due. Reviewing the estimate does not issue an invoice or take payment.")
                       : hasMedication
                         ? (th
                           ? "ข้อมูลค่าบริการและรายการยา ณ เวลาที่ส่ง ไม่ใช่ใบแจ้งหนี้ปัจจุบันหรือยอดที่ต้องชำระ"
                           : "This shows the services and medication at handoff, not a current invoice or amount due.")
                          : hasProcedure
                            ? (th
                              ? "ข้อมูลค่าบริการ ณ เวลาที่ส่ง รวมถึงคำขอหัตถการ ไม่ใช่ใบแจ้งหนี้ปัจจุบันหรือยอดที่ต้องชำระ"
                              : "This shows billing information at handoff, including procedure orders. It is not a current invoice or amount due.")
                            : (th
                              ? "ข้อมูลค่าตรวจแพทย์และ Lab ณ เวลาที่ส่งเท่านั้น ไม่ใช่ใบแจ้งหนี้ปัจจุบันหรือยอดที่ต้องชำระ"
                              : "Consultation and Lab snapshot only. This is not a current invoice or amount due.")}</div>
                  </div>
                </div>
              )}
            </div>
            {typeof selected.state !== "string" && <>
              {canReviewPricing && !attempted && <div className="cashier-handoff-estimate-action">
                <Button aria-disabled={estimate === "loading" ? true : undefined} onClick={() => void reviewEstimate()}>
                  {th ? "ตรวจราคาประเมิน" : "Review estimate"}
                </Button>
                <Button aria-disabled={preview === "loading" ? true : undefined} onClick={() => void showPreview()}>
                  {th ? "ดูตัวอย่างใบแจ้งหนี้" : "Preview invoice"}
                </Button>
                <p className="pc-note" role="status">
                  {estimate === "loading" ? (th ? "กำลังตรวจราคาประเมิน…" : "Checking estimate…")
                    : estimate === "unavailable" ? (th ? "ไม่สามารถแสดงราคาประเมินได้" : "Estimate unavailable.") : ""}
                </p>
                <p className="pc-note" role="status">
                  {preview === "loading" ? (th ? "กำลังเตรียมตัวอย่างใบแจ้งหนี้…" : "Preparing invoice preview…")
                    : preview === "unavailable" ? (th ? "ไม่สามารถแสดงตัวอย่างใบแจ้งหนี้ได้" : "Invoice preview unavailable.")
                    : preview ? (th ? "ตัวอย่างใบแจ้งหนี้พร้อมให้ดูแล้ว" : "Invoice preview ready.") : ""}
                </p>
              </div>}
              <Snapshot result={selected.state} estimate={readyEstimate} />
              {readyPreview && <InvoicePreview result={readyPreview} />}
              {readyPreview?.issue_review && !attempted && <>
                <div ref={issueTrigger}>
                  <Button aria-expanded={issue === "review"}
                    aria-controls={issue === "review" ? issueReviewId : undefined}
                    onClick={() => setIssue(issue === "review" ? null : "review")}>
                    {th ? "ทบทวนก่อนออกใบแจ้งหนี้" : "Review and issue invoice"}
                  </Button>
                </div>
                {issue === "review" && (
                  <section className="pc-banner" id={issueReviewId} aria-labelledby={`${issueReviewId}-heading`}>
                    <div className="pc-banner__body pc-stack">
                      <h4 className="pc-banner__title" id={`${issueReviewId}-heading`} ref={issueReviewHeading} tabIndex={-1}>
                        {th ? "ตรวจสอบก่อนออกใบแจ้งหนี้" : "Review invoice before issuing"}
                      </h4>
                      <div>
                        <span className="cashier-handoff-appointment">
                          {th ? "เลขที่นัด:" : "Appointment:"}{" "}<bdi>{readyPreview.appointment_number}</bdi>
                        </span>
                        <br />
                        {th ? "ยอดรวม:" : "Total:"}{" "}<strong><bdi>{readyPreview.grand_total}</bdi>{" "}{th ? "บาท" : readyPreview.currency}</strong>
                      </div>
                      <div>{th
                        ? "การยืนยันจะออกใบแจ้งหนี้สำหรับนัดนี้ แต่จะไม่รับชำระเงิน"
                        : "Confirming issues an invoice for this appointment but does not take payment."}</div>
                      {hasProcedure && <div>{th
                        ? "ใบแจ้งหนี้ไม่ได้ยืนยันว่าทำหัตถการแล้ว"
                        : "An invoice does not confirm that a procedure was performed."}</div>}
                      <div className="cashier-handoff-estimate-action">
                        <Button variant="primary" onClick={() => void confirmIssue()}>
                          {th ? "ยืนยันออกใบแจ้งหนี้" : "Confirm and issue invoice"}
                        </Button>
                        <Button onClick={() => { setIssue(null); issueTrigger.current?.querySelector("button")?.focus(); }}>
                          {th ? "ยกเลิก" : "Cancel"}
                        </Button>
                      </div>
                    </div>
                  </section>
                )}
              </>}
              {attempted && (
                <div ref={issueStatus} tabIndex={-1} role="status"
                  className={issue === "issuing" || issue === "checking" || (issue && typeof issue === "object")
                    ? "pc-banner" : "pc-banner pc-banner--warn"}>
                  <div className="pc-banner__body">
                    {issue === "issuing" ? (th ? "กำลังออกใบแจ้งหนี้…" : "Issuing invoice…")
                      : issue === "checking" ? (th ? "กำลังตรวจสอบว่าออกใบแจ้งหนี้แล้วหรือไม่…" : "Checking whether the invoice was issued…")
                      : issue && typeof issue === "object" ? <>
                        <div className="pc-banner__title">{th ? "ออกใบแจ้งหนี้แล้ว" : "Invoice issued"}</div>
                        <div className="cashier-handoff-appointment">
                          {th ? "เลขที่ใบแจ้งหนี้:" : "Invoice number:"}{" "}<bdi className="ops-mono">{issue.invoice}</bdi>
                        </div>
                        <div>{th ? "ยอดรวม:" : "Total:"}{" "}<bdi>{issue.grand_total}</bdi>{" "}{th ? "บาท" : issue.currency}</div>
                        <div>{th ? "ยังไม่ได้รับชำระเงิน" : "No payment was taken."}</div>
                      </> : (th
                        ? "ไม่สามารถยืนยันผลการออกใบแจ้งหนี้จากหน้านี้ได้ โปรดตรวจสอบรายการใบแจ้งหนี้และอย่าออกซ้ำ"
                        : "This screen cannot confirm the issue result. Check the invoice list and do not issue again.")}
                  </div>
                </div>
              )}
            </>}
          </section>
        )}
      </div>
    </Card>
  );
}

function InvoicePreview({ result }: { result: ReadyPreview }) {
  const { locale } = useLocale();
  const th = locale === "th";
  const headingId = useId();
  const quantity = new Intl.NumberFormat(locale, { maximumFractionDigits: 20 });
  const qtyLabel = th ? "จำนวน" : "Qty";
  const rateLabel = th ? "ราคาต่อหน่วย (บาท)" : "Rate (THB)";
  const amountLabel = th ? "จำนวนเงิน (บาท)" : "Amount (THB)";
  return (
    <section aria-labelledby={headingId} className="pc-stack">
      <div className="pc-banner">
        <div className="pc-banner__body">
          <h4 id={headingId} className="pc-banner__title">
            {th ? "ตัวอย่างใบแจ้งหนี้ที่ยังไม่ได้บันทึก" : "Unsaved invoice preview"}
          </h4>
          <div>{th
            ? "ERPNext คำนวณตัวอย่างจากข้อมูลที่ส่งต่อโดยไม่บันทึกใบแจ้งหนี้ และยังไม่ได้ตรวจสอบขั้นสุดท้าย"
            : "ERPNext calculated this preview from the handoff without saving an invoice. This is not a final validation."}</div>
          <div>{th
            ? "ยังไม่ได้ออกใบแจ้งหนี้ ตัวอย่างนี้ไม่ใช่ยอดที่ต้องชำระ และยังไม่ได้รับชำระเงิน"
            : "No invoice was issued. This is not an amount due, and no payment was taken."}</div>
        </div>
      </div>
      <div className="cashier-handoff-lines">
        <div className="pc-tablewrap">
          <table className="pc-data" role="table">
            <caption>{th ? "รายการในตัวอย่างใบแจ้งหนี้" : "Invoice preview lines"}</caption>
            <thead role="rowgroup">
              <tr role="row">
                <th role="columnheader" scope="col">{th ? "ประเภท" : "Type"}</th>
                <th role="columnheader" scope="col">{th ? "บริการ" : "Service"}</th>
                <th role="columnheader" scope="col" className="pc-num">{qtyLabel}</th>
                <th role="columnheader" scope="col" className="pc-num">{rateLabel}</th>
                <th role="columnheader" scope="col" className="pc-num">{amountLabel}</th>
              </tr>
            </thead>
            <tbody role="rowgroup">
              {result.rows.map((row, index) => (
                <tr role="row" key={index}>
                  <td role="cell">{billingKind(row.kind, th)}</td>
                  <td role="cell">
                    <strong><bdi className={row.kind === "procedure" ? "cashier-handoff-procedure-name" : undefined}>{row.service_display}</bdi></strong>
                    {row.state === "no_charge" && <>{" "}<Badge tone="neutral">{noChargeLabel(th)}</Badge></>}
                  </td>
                  <td role="cell" className="pc-num" data-label={qtyLabel}>
                    <bdi>{billingQuantity(row, quantity, th ? "ไม่ทราบ" : "Unknown")}</bdi>
                  </td>
                  <td role="cell" className="pc-num cashier-handoff-price" data-label={rateLabel}><bdi>{row.rate}</bdi></td>
                  <td role="cell" className="pc-num cashier-handoff-price" data-label={amountLabel}><bdi>{row.amount}</bdi></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <dl className="cashier-handoff-estimate-total">
          <dt>{th ? "ยอดรวมในตัวอย่างใบแจ้งหนี้" : "Invoice preview total"}</dt>
          <dd><bdi>{result.grand_total}</bdi>{" "}{th ? "บาท" : result.currency}</dd>
        </dl>
      </div>
    </section>
  );
}

function Snapshot({ result, estimate }: { result: PrivateBillingSnapshot; estimate: ReadyEstimate | null }) {
  const { locale } = useLocale();
  const th = locale === "th";
  const quantity = new Intl.NumberFormat(locale, { maximumFractionDigits: 20 });
  const unknown = th ? "ไม่ทราบ" : "Unknown";
  const rateLabel = th ? "ราคาต่อหน่วย (บาท)" : "Rate (THB)";
  const amountLabel = th ? "จำนวนเงิน (บาท)" : "Amount (THB)";
  const billingStatus = {
    Pending: th ? "รอดำเนินการ" : "Pending",
    "Partly Invoiced": th ? "ออกใบแจ้งหนี้บางส่วนแล้ว" : "Partly invoiced",
    Invoiced: th ? "ออกใบแจ้งหนี้แล้ว" : "Invoiced",
  };
  const hasUnknownStatus = result.rows.some((row) => row.state === "unknown" || row.billing_status_at_snapshot === null);
  return (
    <div className="cashier-handoff-lines">
      <div className="pc-tablewrap">
        {/* Explicit roles preserve table semantics when narrow rows use grid. */}
        <table className="pc-data" role="table">
          <caption>{th ? "ข้อมูลค่าบริการ ณ เวลาที่ส่ง" : "Billing source snapshot"}</caption>
          <thead role="rowgroup">
            <tr role="row">
              <th role="columnheader" scope="col">{th ? "ประเภท" : "Type"}</th>
              <th role="columnheader" scope="col">{th ? "บริการ" : "Service"}</th>
              <th role="columnheader" scope="col" className="pc-num">{th ? "จำนวน" : "Qty"}</th>
              <th role="columnheader" scope="col">{th ? "สถานะ ณ เวลาที่ส่ง" : "Status at handoff"}</th>
              {estimate && <>
                <th role="columnheader" scope="col" className="pc-num">{rateLabel}</th>
                <th role="columnheader" scope="col" className="pc-num">{amountLabel}</th>
              </>}
            </tr>
          </thead>
          <tbody role="rowgroup">
            {result.rows.map((row, index) => {
              const status = row.state === "unknown" ? null : row.billing_status_at_snapshot;
              const noCharge = row.state === "no_charge";
              const prices = estimate?.rows[index];
              const displayedQuantity = billingQuantity(row, quantity, unknown);
              return (
                <tr role="row" key={index}>
                  <td role="cell">{billingKind(row.kind, th)}</td>
                  <td role="cell">{row.service_display === null ? unknown : <strong><bdi className={row.kind === "procedure" ? "cashier-handoff-procedure-name" : undefined}>{row.service_display}</bdi></strong>}</td>
                  <td role="cell" className="pc-num" data-label={th ? "จำนวน" : "Qty"}>
                    {row.kind === "medication" ? <bdi>{displayedQuantity}</bdi> : displayedQuantity}
                  </td>
                  <td role="cell" className="cashier-handoff-line-status">
                    <Badge tone={noCharge || status === null ? "neutral" : status === "Pending" ? "warning" : "info"}>
                      {noCharge ? noChargeLabel(th) : status === null ? unknown : billingStatus[status]}
                    </Badge>
                  </td>
                  {prices && <>
                    <td role="cell" className="pc-num cashier-handoff-price" data-label={rateLabel}><bdi>{prices.rate}</bdi></td>
                    <td role="cell" className="pc-num cashier-handoff-price" data-label={amountLabel}><bdi>{prices.amount}</bdi></td>
                  </>}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {estimate && <dl className="cashier-handoff-estimate-total">
        <dt>{th ? "ยอดรวมโดยประมาณ" : "Estimated total"}</dt>
        <dd><bdi>{estimate.grand_total}</bdi>{" "}{th ? "บาท" : estimate.currency}</dd>
      </dl>}
      {hasUnknownStatus && <p className="pc-note cashier-handoff-status-note">
        {th ? "สถานะไม่ทราบไม่ได้หมายความว่าไม่มีค่าใช้จ่าย" : "Unknown status does not mean there is no charge."}
      </p>}
    </div>
  );
}

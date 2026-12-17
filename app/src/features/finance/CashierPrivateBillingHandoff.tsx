import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { Badge, Button, Card, DataTable, PageHeader } from "../../design/components";
import { useLocale } from "../../i18n/LocaleProvider";
import {
  HandoffDenied,
  listPrivateBillingHandoffs,
  type PrivateBillingQueue,
  type PrivateBillingSnapshot,
  readPrivateBillingHandoff,
} from "../../transport/native/private-billing-handoff";
import "./cashier-private-billing-handoff.css";

export const PRIVATE_BILLING_HANDOFF_QUERY = "?view=billing-handoff";

export function CashierPrivateBillingHandoff() {
  const { locale } = useLocale();
  const th = locale === "th";
  const { status, session, authGeneration } = useSession();
  const canRead = status === "authenticated" && session?.mode === "live" &&
    session.user.roles.length === 1 && session.user.roles[0] === "CAS";
  return (
    <div data-surface="CAS-02">
      <PageHeader
        title={th ? "คิวส่งต่อข้อมูลค่าบริการ" : "Billing handoff queue"}
        breadcrumb={<Link to={ROUTES.invoices}>{th ? "กลับไปยังใบแจ้งหนี้" : "Back to invoices"}</Link>}
      />
      <div className="pc-page__body">
        {canRead ? <HandoffQueue key={authGeneration} /> : (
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

function HandoffQueue() {
  const { locale } = useLocale();
  const th = locale === "th";
  const [queue, setQueue] = useState<QueueState>("idle");
  const [selected, setSelected] = useState<{ number: string; state: LookupState } | null>(null);
  const queueRequest = useRef<AbortController | null>(null);
  const detailRequest = useRef<AbortController | null>(null);
  const detailHeading = useRef<HTMLHeadingElement>(null);
  const detailId = useId();
  useEffect(() => () => {
    queueRequest.current?.abort();
    detailRequest.current?.abort();
  }, []);
  const selectedNumber = selected?.number;
  useEffect(() => {
    if (selectedNumber) detailHeading.current?.focus();
  }, [selectedNumber]);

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

  async function loadQueue() {
    if (queueRequest.current) return;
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

  return (
    <Card
      className="cashier-handoff-queue"
      title={th ? "ข้อมูลที่ส่งต่อ" : "Available handoffs"}
      hint={th
        ? "เลือกเลขที่นัดเพื่อดูข้อมูลค่าตรวจแพทย์และ Lab ณ เวลาที่ส่ง ไม่ใช่รายการค้างชำระ"
        : "Choose an appointment to review the consultation and Lab snapshot. This is not a list of unpaid visits."}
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
              {typeof selected.state === "string" ? <p className="pc-note">{detailNotice[selected.state]}</p> : (
                <div className="pc-banner pc-banner--warn">
                  <div className="pc-banner__body">
                    <div className="pc-banner__title">{th ? "ยังไม่ได้ยืนยันราคาและยอดรวม" : "Prices and total not confirmed"}</div>
                    <div>{th
                      ? "ข้อมูลค่าตรวจแพทย์และ Lab ณ เวลาที่ส่งเท่านั้น ไม่ใช่ใบแจ้งหนี้ปัจจุบันหรือยอดที่ต้องชำระ"
                      : "Consultation and Lab snapshot only. This is not a current invoice or amount due."}</div>
                  </div>
                </div>
              )}
            </div>
            {typeof selected.state !== "string" && <Snapshot result={selected.state} />}
          </section>
        )}
      </div>
    </Card>
  );
}

function Snapshot({ result }: { result: PrivateBillingSnapshot }) {
  const { locale } = useLocale();
  const th = locale === "th";
  const quantity = new Intl.NumberFormat(locale, { maximumFractionDigits: 20 });
  const unknown = th ? "ไม่ทราบ" : "Unknown";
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
            </tr>
          </thead>
          <tbody role="rowgroup">
            {result.rows.map((row, index) => {
              const status = row.state === "unknown" ? null : row.billing_status_at_snapshot;
              return (
                <tr role="row" key={index}>
                  <td role="cell">{row.kind === "lab" ? "Lab" : (th ? "ค่าตรวจแพทย์" : "Consultation")}</td>
                  <td role="cell">{row.service_display === null ? unknown : <strong><bdi>{row.service_display}</bdi></strong>}</td>
                  <td role="cell" className="pc-num" data-label={th ? "จำนวน" : "Qty"}>{row.quantity === null ? unknown : quantity.format(row.quantity)}</td>
                  <td role="cell">
                    <Badge tone={status === "Pending" ? "warning" : status === null ? "neutral" : "info"}>
                      {status === null ? unknown : billingStatus[status]}
                    </Badge>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {hasUnknownStatus && <p className="pc-note cashier-handoff-status-note">
        {th ? "สถานะไม่ทราบไม่ได้หมายความว่าไม่มีค่าใช้จ่าย" : "Unknown status does not mean there is no charge."}
      </p>}
    </div>
  );
}

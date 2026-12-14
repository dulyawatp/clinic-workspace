import { useEffect, useId, useRef, useState } from "react";
import { useSession } from "../../app/SessionProvider";
import { Button, Card, DataTable } from "../../design/components";
import { useLocale } from "../../i18n/LocaleProvider";
import {
  type CashierAppointmentQueue,
  type CashierAppointmentReview,
  readCashierAppointmentQueue,
  reviewCashierAppointment,
} from "../../transport/native/cashier-appointment-billing";

type Appointment = CashierAppointmentQueue["rows"][number];
type Review = { appointment: Appointment; result: CashierAppointmentReview | "unavailable" | null };

function visitLabel(appointment: Appointment) {
  return [appointment.patient_label, appointment.appointment_date, appointment.appointment_time]
    .filter(Boolean)
    .join(" · ");
}

export function CashierAppointmentBilling() {
  const { status, session, authGeneration } = useSession();
  const { locale } = useLocale();
  const th = locale === "th";
  const title = th ? "ออกบิลจากนัด" : "Appointment billing";
  const hint = th
    ? "เลือกนัดเพื่อตรวจทานยอด ยังไม่สามารถออกใบแจ้งหนี้จากหน้านี้"
    : "Select an appointment to review charges. Invoice issue is not available here.";
  const canRead = status === "authenticated" && session?.mode === "live" && session.user.roles[0] === "CAS";

  return (
    <Card title={title} hint={hint}>
      {canRead ? <AppointmentQueue key={authGeneration} /> : (
        <p role="status" className="pc-note">
          {status === "loading"
            ? (th ? "กำลังโหลดรายการนัด…" : "Loading appointments…")
            : (th ? "ไม่สามารถเปิดรายการนัดได้" : "Appointment queue unavailable.")}
        </p>
      )}
    </Card>
  );
}

function AppointmentQueue() {
  const { locale } = useLocale();
  const th = locale === "th";
  const [offsets, setOffsets] = useState([0]);
  const offset = offsets.at(-1) ?? 0;
  const [page, setPage] = useState<CashierAppointmentQueue | "unavailable" | null>(null);
  const [review, setReview] = useState<Review | null>(null);
  const request = useRef<AbortController | null>(null);
  const returnFocus = useRef<HTMLButtonElement | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const headingId = useId();
  const selectedRef = review?.appointment.appointment_ref;
  const reviewTitle = th ? "ตรวจทานยอดจากระบบ" : "Review charges";

  useEffect(() => {
    const controller = new AbortController();
    void readCashierAppointmentQueue(offset, controller.signal).then(
      (data) => { if (!controller.signal.aborted) setPage(data); },
      () => { if (!controller.signal.aborted) setPage("unavailable"); },
    );
    return () => controller.abort();
  }, [offset]);
  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    if (selectedRef) heading.current?.focus();
  }, [selectedRef]);

  function closeReview(restoreFocus: boolean) {
    request.current?.abort();
    setReview(null);
    if (restoreFocus) returnFocus.current?.focus();
    returnFocus.current = null;
  }

  function showPage(next: number[]) {
    closeReview(false);
    setPage(null);
    setOffsets(next);
  }

  async function loadReview(appointment: Appointment, trigger: HTMLButtonElement) {
    if (selectedRef === appointment.appointment_ref) {
      heading.current?.focus();
      return;
    }
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    returnFocus.current = trigger;
    setReview({ appointment, result: null });
    try {
      const result = await reviewCashierAppointment(appointment.appointment_ref, controller.signal);
      if (!controller.signal.aborted) setReview({ appointment, result });
    } catch {
      if (!controller.signal.aborted) setReview({ appointment, result: "unavailable" });
    }
  }

  const next = page && page !== "unavailable" ? page.next_offset : null;
  return (
    <div className="pc-stack">
      {page === null ? (
        <p role="status" className="pc-note">{th ? "กำลังโหลดรายการนัด…" : "Loading appointments…"}</p>
      ) : page === "unavailable" ? (
        <p role="status" className="pc-note">{th ? "ไม่สามารถเปิดรายการนัดได้" : "Appointment queue unavailable."}</p>
      ) : page.rows.length === 0 ? (
        <p role="status" className="pc-note">
          {next !== null || offset > 0
            ? (th ? "ไม่มีรายการนัดในหน้านี้" : "No appointments on this page.")
            : (th ? "ระบบไม่ส่งรายการนัดกลับมา" : "No appointments returned.")}
        </p>
      ) : (
        <DataTable
          caption={th ? "นัดหมายสำหรับตรวจทานยอด" : "Appointments for review"}
          columns={[
            { key: "visit", label: th ? "นัดหมาย" : "Appointment" },
            { key: "review", label: th ? "ตรวจทานยอด" : "Review" },
          ]}
          rows={page.rows.map((appointment) => {
            const label = visitLabel(appointment);
            const selected = selectedRef === appointment.appointment_ref;
            return [label, (
              <Button
                aria-label={`${reviewTitle}: ${label}`}
                aria-expanded={selected}
                aria-controls={selected ? `${headingId}-review` : undefined}
                onClick={(event) => void loadReview(appointment, event.currentTarget)}
              >
                {th ? "ตรวจทานยอด" : "Review charges"}
              </Button>
            )];
          })}
        />
      )}
      {(offsets.length > 1 || next !== null) && (
        <div className="pc-row">
          <Button size="sm" disabled={offsets.length === 1} onClick={() => showPage(offsets.slice(0, -1))}>
            {th ? "หน้าก่อนหน้า" : "Previous page"}
          </Button>
          <Button size="sm" disabled={next === null} onClick={() => { if (next !== null) showPage([...offsets, next]); }}>
            {th ? "หน้าถัดไป" : "Next page"}
          </Button>
        </div>
      )}
      {review && (
        <section id={`${headingId}-review`} className="pc-stack" aria-labelledby={headingId}>
          <div>
            <h3 id={headingId} tabIndex={-1} ref={heading}>{reviewTitle}</h3>
            <p className="pc-note">{visitLabel(review.appointment)}</p>
            <Button onClick={() => closeReview(true)}>{th ? "ปิดการตรวจทาน" : "Close review"}</Button>
          </div>
          {review.result && review.result !== "unavailable" && review.result.state === "ready" ? (
            <ReviewedCharges review={review.result} />
          ) : (
            <p role="status" className="pc-note">
              {review.result === null
                ? (th ? "กำลังโหลดยอดจากระบบ…" : "Loading charges…")
                : (th ? "ไม่สามารถตรวจทานยอดของนัดนี้ได้" : "Appointment review unavailable.")}
            </p>
          )}
        </section>
      )}
    </div>
  );
}

function ReviewedCharges({ review }: { review: Extract<CashierAppointmentReview, { state: "ready" }> }) {
  const { locale } = useLocale();
  const th = locale === "th";
  const number = new Intl.NumberFormat(locale, { maximumFractionDigits: 20 });
  const money = (value: number) => `${number.format(value)} ${review.currency}`;

  return (
    <>
      <p role="status" className="pc-note">
        {th ? "สำหรับตรวจทานเท่านั้น · ยังไม่ได้ออกใบแจ้งหนี้หรือรับชำระ" : "Review only · Not issued or paid."}
      </p>
      <DataTable
        caption={th ? "รายการจากระบบ" : "Reviewed charges"}
        columns={[
          { key: "label", label: th ? "รายการ" : "Charge" },
          { key: "qty", label: th ? "จำนวน" : "Quantity", align: "end" },
          { key: "rate", label: th ? "ราคาต่อหน่วย" : "Rate", align: "end" },
          { key: "amount", label: th ? "จำนวนเงิน" : "Amount", align: "end" },
        ]}
        rows={review.lines.map((line) => [
          th ? (line.kind === "consultation" ? "ค่าตรวจแพทย์" : "ค่าตรวจ Lab") : line.label,
          number.format(line.qty),
          money(line.rate),
          money(line.amount),
        ])}
      />
      <dl className="pc-dl">
        <div><dt>{th ? "ยอดสุทธิ" : "Net total"}</dt><dd>{money(review.net_total)}</dd></div>
        <div><dt>{th ? "ภาษีและค่าธรรมเนียม" : "Taxes and charges"}</dt><dd>{money(review.taxes_and_charges)}</dd></div>
        <div><dt>{th ? "ยอดรวมทั้งสิ้น" : "Grand total"}</dt><dd><strong>{money(review.grand_total)}</strong></dd></div>
      </dl>
    </>
  );
}

import { Card, DataTable } from "../../design/components";
import { useLocale } from "../../i18n/LocaleProvider";

type VisitSourceItem = {
  kind: "consultation" | "lab";
  sourceRef: string;
  quantity: number | null;
  billing: "unpriced" | "nonbillable" | "fully_billed" | "unknown";
  templateRef?: string;
  itemRef?: string;
  lifecycleStatus?: string | null;
  nativeBillingStatus?: string | null;
};

export type VisitSourceReview =
  | { status: "ready"; items: readonly VisitSourceItem[]; financialUnconfirmed?: boolean }
  | { status: "loading" | "denied" | "unavailable" | "unknown" };

function nativeStatus(value: string, th: boolean) {
  switch (value) {
    case "active-Request Status":
      return th ? "ใช้งานอยู่" : "Active";
    case "Revoked":
    case "revoked-Request Status":
      return th ? "ยกเลิกคำขอแล้ว" : "Revoked";
    case "Pending":
      return th ? "รอดำเนินการ" : "Pending";
    case "Partly Invoiced":
      return th ? "ออกใบแจ้งหนี้บางส่วนแล้ว" : "Partly invoiced";
    case "Invoiced":
      return th ? "ออกใบแจ้งหนี้แล้ว" : "Invoiced";
    default:
      return value;
  }
}

export function CashierVisitSources({
  appointmentNumber,
  review,
}: {
  appointmentNumber?: string;
  review: VisitSourceReview;
}) {
  const { locale } = useLocale();
  const th = locale === "th";
  const quantity = new Intl.NumberFormat(locale, { maximumFractionDigits: 20 });
  const billingLabels = {
    unpriced: th ? "ยังไม่แสดงราคา" : "Unpriced",
    nonbillable: th ? "ไม่คิดค่าบริการ" : "Nonbillable",
    fully_billed: th ? "ออกใบแจ้งหนี้ครบแล้ว" : "Fully billed",
    unknown: th ? "ไม่ทราบสถานะ" : "Unknown",
  };
  const notices = {
    loading: th ? "กำลังตรวจสอบที่มาของรายการในนัด…" : "Loading appointment sources…",
    denied: th ? "คุณไม่มีสิทธิ์ตรวจทานรายการนัด" : "Appointment source review not permitted.",
    unavailable: th ? "ไม่สามารถเปิดรายการของนัดนี้ได้ในขณะนี้" : "Appointment source review unavailable.",
    unknown: th ? "ไม่สามารถตรวจสอบรายการของนัดนี้ได้" : "Could not verify the sources for this appointment.",
    ready: th ? "ไม่พบรายการค่าตรวจแพทย์หรือ Lab สำหรับนัดนี้" : "No consultation or Lab items found for this appointment.",
  };

  return (
    <Card
      title={th ? "ตรวจทานที่มาของรายการในนัด" : "Appointment source review"}
      hint={
        th
          ? "เฉพาะค่าตรวจแพทย์และรายการ Lab ไม่ใช่ใบแจ้งหนี้หรือยอดรวมของนัด"
          : "Consultation and Lab only. This is not an invoice or a total for the visit."
      }
    >
      <div className="pc-stack">
        {appointmentNumber && (
          <dl className="pc-dl">
            <div>
              <dt>{th ? "เลขที่นัด" : "Appointment number"}</dt>
              <dd><bdi className="ops-mono">{appointmentNumber}</bdi></dd>
            </div>
          </dl>
        )}
        {review.status === "ready" && review.financialUnconfirmed && (
          <p role="status" className="pc-note">
            {th
              ? "ตรวจสอบที่มาของรายการแล้ว แต่ยังยืนยันสถานะค่าบริการไม่ได้"
              : "Sources verified within scope. Financial status could not be confirmed."}
          </p>
        )}
        {review.status === "ready" && review.items.length > 0 ? (
          <DataTable
            caption={th ? "ที่มาของค่าตรวจแพทย์และรายการ Lab" : "Consultation and Lab sources"}
            columns={[
              { key: "service", label: th ? "บริการ" : "Service" },
              { key: "source", label: th ? "รายการต้นทางในระบบ" : "Native source" },
              { key: "quantity", label: th ? "จำนวน" : "Quantity", align: "end" },
              { key: "billing", label: th ? "สถานะค่าบริการ" : "Billing status" },
            ]}
            rows={review.items.map((item) => {
              const consult = item.kind === "consultation";
              return [
                consult ? (th ? "ค่าตรวจแพทย์" : "Consultation") : "Lab",
                <div>
                  <span>
                    {consult
                      ? (th ? "นัดหมาย" : "Appointment")
                      : (th ? "คำขอรับบริการ" : "Service Request")}{" "}
                    <bdi className="ops-mono">{item.sourceRef}</bdi>
                  </span>
                  {item.templateRef && (
                    <div className="pc-note">
                      {th ? "แบบตรวจ Lab:" : "Lab template:"}{" "}
                      <bdi className="ops-mono">{item.templateRef}</bdi>
                    </div>
                  )}
                  {item.itemRef && (
                    <div className="pc-note">
                      {th ? "รหัสรายการ:" : "Item code:"}{" "}
                      <bdi className="ops-mono">{item.itemRef}</bdi>
                    </div>
                  )}
                </div>,
                item.quantity === null ? (th ? "ไม่ทราบจำนวน" : "Unknown") : quantity.format(item.quantity),
                <div>
                  {billingLabels[item.billing]}
                  {item.lifecycleStatus && (
                    <div className="pc-note">
                      {th ? "สถานะคำขอ:" : "Request status:"}{" "}
                      <bdi>{nativeStatus(item.lifecycleStatus, th)}</bdi>
                    </div>
                  )}
                  {item.nativeBillingStatus && (
                    <div className="pc-note">
                      {th ? "สถานะค่าบริการในระบบ:" : "Stored billing status:"}{" "}
                      <bdi>{nativeStatus(item.nativeBillingStatus, th)}</bdi>
                    </div>
                  )}
                </div>,
              ];
            })}
          />
        ) : (
          <p role="status" className="pc-note">
            {notices[review.status]}
          </p>
        )}
      </div>
    </Card>
  );
}

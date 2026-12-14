import { useEffect, useId, useState } from "react";
import { DataTable } from "../../design/components";
import { useLocale } from "../../i18n/LocaleProvider";
import {
  type CashierPostedCharges as PostedCharges,
  readCashierPostedCharges,
} from "../../transport/native/cashier-posted-charges";

const chargeLabels = {
  consultation: { en: "Consultation", th: "ค่าตรวจแพทย์" },
  lab: { en: "Laboratory", th: "ค่าตรวจ Lab" },
  procedure: { en: "Procedure", th: "ค่าหัตถการ" },
  medication: { en: "Medication charge", th: "ค่ายา" },
} as const;

export function CashierPostedCharges({ invoiceId }: { invoiceId: string }) {
  const { locale } = useLocale();
  const th = locale === "th";
  const heading = useId();
  const [result, setResult] = useState<PostedCharges | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    void readCashierPostedCharges(invoiceId, controller.signal).then(
      (value) => { if (!controller.signal.aborted) setResult(value); },
      () => { if (!controller.signal.aborted) setResult({ state: "unavailable" }); },
    );
    return () => controller.abort();
  }, [invoiceId]);

  const format = new Intl.NumberFormat(locale, { maximumFractionDigits: 20 });
  const money = (value: number, currency: string) => `${format.format(value)} ${currency}`;

  return (
    <section className="finance-posted-detail" aria-labelledby={heading}>
      <h4 id={heading}>{th ? "ค่าบริการจากนัดที่บันทึกในใบแจ้งหนี้" : "Stored appointment charges"}</h4>
      {result?.state === "ready" ? (
        <>
          <p className="pc-note">
            {th
              ? "แสดงเฉพาะยอดที่บันทึกในใบแจ้งหนี้ฉบับนี้ นัดนี้อาจมีค่าบริการอื่น"
              : "Stored amounts for this invoice only. The visit may have other charges."}
          </p>
          <DataTable
            caption={th ? "รายการค่าบริการในใบแจ้งหนี้" : "Posted charge lines"}
            columns={[
              { key: "kind", label: th ? "รายการ" : "Charge" },
              { key: "qty", label: th ? "จำนวน" : "Quantity", align: "end" },
              { key: "rate", label: th ? "ราคาต่อหน่วย" : "Rate", align: "end" },
              { key: "amount", label: th ? "จำนวนเงิน" : "Amount", align: "end" },
              { key: "discount_rate", label: th ? "ส่วนลด (%)" : "Discount (%)", align: "end" },
              { key: "discount", label: th ? "จำนวนเงินส่วนลด" : "Discount amount", align: "end" },
            ]}
            rows={result.lines.map((line) => [
              <span>{chargeLabels[line.kind][locale]} · <bdi className="ops-mono">{line.item_code}</bdi></span>,
              format.format(line.qty),
              money(line.rate, result.currency),
              money(line.amount, result.currency),
              `${format.format(line.discount_percentage)}%`,
              money(line.discount_amount, result.currency),
            ])}
          />
          <dl className="pc-dl">
            <div><dt>{th ? "ยอดสุทธิที่บันทึก" : "Stored net total"}</dt><dd>{money(result.net_total, result.currency)}</dd></div>
            <div><dt>{th ? "ภาษีและค่าธรรมเนียมที่บันทึก" : "Stored taxes and charges"}</dt><dd>{money(result.taxes_and_charges, result.currency)}</dd></div>
            <div><dt>{th ? "ยอดรวมที่บันทึก" : "Stored grand total"}</dt><dd><strong>{money(result.grand_total, result.currency)}</strong></dd></div>
            <div><dt>{th ? "ยอดค้างชำระที่บันทึก" : "Stored outstanding balance"}</dt><dd>{money(result.outstanding_amount, result.currency)}</dd></div>
          </dl>
        </>
      ) : (
        <p role="status" className="pc-note">
          {result === null
            ? (th ? "กำลังโหลดค่าบริการที่บันทึก…" : "Loading stored appointment charges…")
            : (th ? "ไม่สามารถแสดงค่าบริการที่บันทึกได้" : "Stored appointment charges unavailable.")}
        </p>
      )}
    </section>
  );
}

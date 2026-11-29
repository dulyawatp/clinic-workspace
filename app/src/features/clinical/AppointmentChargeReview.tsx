import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { Card } from "../../design/components";
import { formatDate } from "../../i18n/format";
import { useLocale } from "../../i18n/LocaleProvider";
import { readDoctorAppointmentCharge } from "../../transport/native/native-doctor-appointment-charge";

export function AppointmentChargeReview({ appointment, scope }: { appointment: string; scope: string }) {
  const { t } = useTranslation();
  const { locale } = useLocale();
  const query = useQuery({
    queryKey: ["appointment-charge-review", scope, appointment],
    queryFn: ({ signal }) => readDoctorAppointmentCharge(appointment, signal),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const charge = query.isFetchedAfterMount && !query.isError ? query.data : undefined;
  const feedback = query.isError ? "appointmentCharge.unavailable" :
    charge?.state === "denied" ? "appointmentCharge.denied" :
    charge?.state === "not_billable" ? "appointmentCharge.notBillable" :
    !charge ? "common.loading" : null;

  return <Card title={t("appointmentCharge.title")} hint={t("visitCharges.estimateHint")}>
    <div className="visit-preview-stack">
      {feedback && <p className="pc-note" role="status">{t(feedback)}</p>}
      {charge && charge.state !== "denied" && <dl className="visit-charges-meta">
        <div><dt>{t("liveAppointments.reference")}</dt><dd><bdi>{charge.appointment}</bdi></dd></div>
        <div><dt>{t("liveAppointments.date")}</dt><dd>
          <time dateTime={charge.date}>{formatDate(charge.date, locale)}</time>
        </dd></div>
        <div><dt>{t("appointmentCharge.status")}</dt><dd>
          {t(charge.status === "Closed" ? "status.closed" : "status.checkedIn")}
        </dd></div>
      </dl>}
      {charge?.state === "billable" && <dl className="visit-charges-line">
          <div><dt>{t("appointmentCharge.service")}</dt><dd><bdi>{charge.service}</bdi></dd></div>
          <div><dt>{t("appointmentCharge.amount")}</dt><dd><strong>
            {new Intl.NumberFormat(locale === "th" ? "th-TH" : "en-GB", {
              style: "currency", currency: charge.currency, currencyDisplay: "code", maximumFractionDigits: 20,
              ...(charge.amount < 1e-20 ? { notation: "scientific" } : {}),
            }).format(charge.amount)}
          </strong></dd></div>
      </dl>}
    </div>
  </Card>;
}

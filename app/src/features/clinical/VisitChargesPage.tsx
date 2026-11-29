import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { useSession } from "../../app/SessionProvider";
import { Card } from "../../design/components";
import type { AppError } from "../../domain/errors";
import { nativeTransportEnabled } from "../../transport/native/flag";
import { isAppointmentRef, openLinkedBilling } from "../../transport/native/linked-encounter";
import { PageHeader } from "../../ui/PageHeader";
import { StatePanel } from "../../ui/StatePanel";
import { AppointmentChargeReview } from "./AppointmentChargeReview";
import { VisitSavedPlanCharges } from "./VisitSavedPlanCharges";
import "./linked-visit.css";

export function VisitChargesPage() {
  const { t } = useTranslation();
  const [params] = useSearchParams();
  const { authGeneration, session, status } = useSession();
  const ref = params.get("appointment_ref");
  const validRef = params.size === 1 && ref && isAppointmentRef(ref) ? ref : null;
  const doctor = status === "authenticated" && session?.user.roles.length === 1 && session.user.roles[0] === "DOC";
  const allowed = doctor && nativeTransportEnabled() && session?.mode === "live" &&
    session.eligibleWorkspaces?.includes("DOC") === true;
  const scope = JSON.stringify([authGeneration, session?.sessionEpoch, validRef]);
  const billing = useQuery<string, AppError>({
    queryKey: ["visit-charge-authorization", scope],
    queryFn: ({ signal }) => openLinkedBilling(validRef!, signal),
    enabled: Boolean(allowed && validRef),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const denied = !allowed || !validRef || ["FORBIDDEN", "AUTH_EXPIRED"].some((code) => code === billing.error?.code);
  return <>
    <PageHeader title={t("visitCharges.title")} breadcrumb={
      <Link to={doctor ? ROUTES.doctor : ROUTES.home}>{t(doctor ? "surface.DOC-01" : "nav.today")}</Link>
    } />
    <div className="shell-page-body">
      <div className="visit-charges">
        {denied ? <StatePanel kind="permission-denied" title={t("appointmentCharge.denied")} /> :
          billing.isError ? <StatePanel kind="error" title={t("appointmentCharge.unavailable")} /> :
          billing.isFetchedAfterMount && billing.isSuccess
            ? <div className="visit-charges-content" key={scope}>
              <AppointmentChargeReview scope={scope} appointment={billing.data} />
              <VisitSavedPlanCharges scope={scope} appointment={billing.data} />
              <Card title={t("visitCharges.invoiceTitle")}>
                <p className="pc-note">{t("visitCharges.invoiceUnavailable")}</p>
              </Card>
            </div>
            : <StatePanel kind="loading" title={t("common.loading")} />}
      </div>
    </div>
  </>;
}

import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { Badge, Card } from "../../design/components";
import { readDoctorVisitChargeDetail } from "../../transport/native/native-doctor-appointment-charge";

type Line = { id: string; title: string | null; item?: string | null; state: "unpriced" | "unsupported" };
type Part = { state: "available" | "unavailable"; complete: boolean; items: Line[]; source?: "restricted_identity" };

function SavedPlanPart({ title, part }: { title: string; part: Part }) {
  const { t } = useTranslation();
  return <div className="visit-charges-plan-part">
    <h3>{title}</h3>
    {part.state === "unavailable" ? <p className="pc-note">{t("visitCharges.partUnavailable")}</p> : <>
      {!part.complete ? <p className="pc-note">{t(part.source === "restricted_identity" ?
        "visitCharges.partRestricted" : "visitCharges.partIncomplete")}</p> :
        !part.items.length && <p className="pc-note">{t("visitCharges.partEmpty")}</p>}
      {part.items.length > 0 && <ul className="visit-charges-plan-lines">
        {part.items.map(({ id, title: name, item, state }) => <li key={id}>
          <div>
            <strong><bdi>{name ?? item ?? t("visitCharges.nameUnavailable")}</bdi></strong>
            {name && item && item !== name && <p className="pc-note"><bdi>{item}</bdi></p>}
          </div>
          <Badge tone={state === "unsupported" ? "warning" : "neutral"}>{t(`visitCharges.${state}`)}</Badge>
        </li>)}
      </ul>}
    </>}
  </div>;
}

export function VisitSavedPlanCharges({ appointment, scope }: { appointment: string; scope: string }) {
  const { t } = useTranslation();
  const query = useQuery({
    queryKey: ["visit-charge-saved-plan", scope, appointment],
    queryFn: ({ signal }) => readDoctorVisitChargeDetail(appointment, signal),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const result = query.isFetchedAfterMount && !query.isError ? query.data : undefined;
  return <Card title={t("visitCharges.savedPlan")} hint={t("visitCharges.savedPlanHint")}>
    {result?.state === "available" ? <div className="visit-charges-plan">
      <SavedPlanPart title={t("workspace.medications")} part={{
        ...result.detail.medications,
        items: result.detail.medications.items.map((row) => ({ ...row, title: row.medication })),
      }} />
      <SavedPlanPart title={t("workspace.procedures")} part={{
        ...result.detail.procedures,
        items: result.detail.procedures.items.map((row) => ({ ...row, title: row.procedure })),
      }} />
    </div> : <p className="pc-note" role="status">{t(query.isError ? "visitCharges.savedPlanUnavailable" :
      result?.state === "denied" ? "visitCharges.savedPlanDenied" : "common.loading")}</p>}
  </Card>;
}

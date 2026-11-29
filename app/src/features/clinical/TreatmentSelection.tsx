import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Badge } from "../../design/components";

export function TreatmentSelection({ id, children }: { id?: string; children: ReactNode }) {
  const { t } = useTranslation();
  return <div id={id} className="linked-treatment-selection">
    <Badge tone="info">{t("linkedTreatment.selected")}</Badge>
    <p>{children}</p>
  </div>;
}

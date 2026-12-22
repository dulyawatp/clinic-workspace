import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { Card, PageHeader } from "../../design/components";

export function NativeAdminPage({
  surface,
  testId,
  title,
  breadcrumb,
  unavailableTitle = "liveAppointments.live",
  showUnavailable = true,
  children,
}: {
  surface: "ADM-01" | "ADM-02" | "ADM-03" | "ADM-04" | "ADM-05";
  testId: string;
  title?: string;
  breadcrumb?: ReactNode;
  unavailableTitle?: string;
  showUnavailable?: boolean;
  children?: ReactNode;
}) {
  const { t } = useTranslation();

  return (
    <div data-surface={surface} data-testid={testId}>
      <PageHeader
        breadcrumb={
          breadcrumb ?? (surface === "ADM-01" ? undefined : (
            <Link to={ROUTES.admin}>{t("surface.ADM-01")}</Link>
          ))
        }
        title={title ?? t(`surface.${surface}`)}
      />
      <div className="pc-page__body">
        {showUnavailable && (
          <Card title={t(unavailableTitle)}>
            <p className="pc-note">{t("common.unavailable")}</p>
          </Card>
        )}
        {children}
      </div>
    </div>
  );
}

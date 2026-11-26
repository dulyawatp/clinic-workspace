import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { ROUTES } from "../../app/routes";
import { Card, PageHeader } from "../../design/components";

export function NativeNursingUnavailable({
  surface,
}: {
  surface: "NUR-01" | "NUR-02";
}) {
  const { t } = useTranslation();
  const isHome = surface === "NUR-01";

  return (
    <div
      data-surface={surface}
      data-testid={isHome ? "nurse-home" : "nurse-tasks"}
    >
      <PageHeader
        breadcrumb={
          <Link to={isHome ? ROUTES.home : ROUTES.nurse}>
            {t(isHome ? "action.goHome" : "surface.NUR-01")}
          </Link>
        }
        title={t(`surface.${surface}`)}
      />
      <div className="pc-page__body">
        <Card>
          <p className="pc-note">{t("surfaceShell.title")}</p>
        </Card>
      </div>
    </div>
  );
}

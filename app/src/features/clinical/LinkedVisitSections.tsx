import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Badge } from "../../design/components";
import { SurfaceIcon } from "./SurfaceIcon";

const groups = [
  ["visit-assessment", "linkedWorkspace.assessment", "clipboard"],
  ["visit-plan", "linkedWorkspace.plan", "pulse"],
  ["visit-evidence", "linkedWorkspace.evidence", "camera"],
] as const;

export function LinkedVisitSections({ details, note, medications, procedures, photos, lab }: {
  details: ReactNode;
  note: ReactNode;
  medications: ReactNode;
  procedures: ReactNode;
  photos?: ReactNode;
  lab: ReactNode;
}) {
  const { t } = useTranslation();
  const entries = [[
    [t("workspace.details"), details],
    [t("workspace.note"), note, <Badge tone="info">{t("workspace.separateRecord")}</Badge>],
  ], [
    [t("workspace.medications"), medications],
    [t("workspace.procedures"), procedures],
  ], [
    [t("workspace.photos"), photos ?? <p className="pc-note">{t("workspace.nativePhotosUnavailable")}</p>],
    [t("workspace.lab"), lab, <Badge tone="neutral">{t("workspace.privateAttachment")}</Badge>],
  ]] satisfies [string, ReactNode, ReactNode?][][];

  return <>
    <nav className="linked-visit-nav" aria-label={t("workspace.sections")}>
      {groups.map(([id, label, icon]) => (
        <a key={id} href={`#${id}`} onClick={(event) => {
          if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
          const heading = document.getElementById(id);
          if (!heading) return;
          event.preventDefault();
          heading.focus({ preventScroll: true });
          heading.scrollIntoView?.({ block: "start" });
        }}>
          <SurfaceIcon name={icon} />{t(label)}
        </a>
      ))}
    </nav>
    <div className="linked-visit-sections">
      {groups.map(([id, label, icon], index) => (
        <section key={id} className="linked-visit-section" aria-labelledby={id}>
          <h2 id={id} tabIndex={-1}><SurfaceIcon name={icon} />{t(label)}</h2>
          {entries[index]?.map(([title, body, badge], row) => (
            <section key={row} className="linked-visit-subsection" aria-labelledby={`${id}-${row}`}>
              <div className="visit-preview-heading"><h3 id={`${id}-${row}`}>{title}</h3>{badge}</div>
              {body}
            </section>
          ))}
        </section>
      ))}
    </div>
  </>;
}

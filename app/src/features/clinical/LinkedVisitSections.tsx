import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Badge } from "../../design/components";
import { SurfaceIcon } from "./SurfaceIcon";

const clinicalGroups = [
  ["visit-assessment", "linkedWorkspace.assessment", "clipboard"],
  ["visit-plan", "linkedWorkspace.plan", "pulse"],
] as const;
const photosGroup = ["visit-photos", "linkedWorkspace.photos", "camera", "workspace.photos"] as const;
const labsGroup = ["visit-labs", "linkedWorkspace.labs", "flask", "workspace.lab"] as const;
const groups = [...clinicalGroups, photosGroup, labsGroup] as const;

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
  ]] satisfies [string, ReactNode, ReactNode?][][];

  function renderSection([id, label, icon, heading]: typeof groups[number], body: ReactNode, badge?: ReactNode) {
    return <section key={id} className="linked-visit-section" aria-labelledby={id}>
      <div className="linked-visit-section-head">
        <h2 id={id} tabIndex={-1}><SurfaceIcon name={icon} />{t(heading ?? label)}</h2>
        {badge}
      </div>
      {body}
    </section>;
  }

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
      <div className="linked-visit-column">
        {clinicalGroups.map((group, index) => {
          const [id] = group;
          return renderSection(group, entries[index]?.map(([title, body, badge], row) => (
            <section key={row} className="linked-visit-subsection" aria-labelledby={`${id}-${row}`}>
              <div className="visit-preview-heading"><h3 id={`${id}-${row}`}>{title}</h3>{badge}</div>
              {body}
            </section>
          )));
        })}
      </div>
      <div className="linked-visit-column">
        {renderSection(photosGroup, <div className="linked-visit-subsection">
          {photos ?? <p className="pc-note">{t("workspace.nativePhotosUnavailable")}</p>}
        </div>)}
        {renderSection(labsGroup, <div className="linked-visit-subsection">{lab}</div>,
          <Badge tone="neutral">{t("workspace.privateAttachment")}</Badge>)}
      </div>
    </div>
  </>;
}

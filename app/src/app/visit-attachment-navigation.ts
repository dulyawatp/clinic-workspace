import { createContext, useContext, useId, useLayoutEffect } from "react";

export type VisitAttachmentState = { dirty: boolean; busy: boolean; modal: boolean };
export const VisitAttachmentNavigation = createContext<
  ((id: string, state: VisitAttachmentState | null) => void) | null
>(null);

/** Report transient state only, never files, evidence or drawing content. */
export function useVisitAttachmentNavigation(dirty: boolean, busy = false, modal = false) {
  const id = useId();
  const report = useContext(VisitAttachmentNavigation);
  useLayoutEffect(() => {
    if (!report || (!dirty && !busy && !modal)) return;
    report(id, { dirty, busy, modal });
    return () => report(id, null);
  }, [report, id, dirty, busy, modal]);
  return report !== null;
}

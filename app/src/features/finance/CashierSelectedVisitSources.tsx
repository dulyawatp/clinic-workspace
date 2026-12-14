import { useEffect, useState } from "react";
import { useSession } from "../../app/SessionProvider";
import {
  CashierVisitSourceError,
  readCashierVisitSources,
} from "../../transport/native/cashier-visit-sources";
import { CashierVisitSources, type VisitSourceReview } from "./CashierVisitSources";

const billingLabels = {
  unknown: "unknown",
  source_only: "unpriced",
  explicitly_nonbillable: "nonbillable",
  fully_billed: "fully_billed",
} as const;

/**
 * Consumer only. Wire to an authorized Cashier entry point for a human-visible
 * native appointment number. Never pass a private alias.
 */
export function CashierSelectedVisitSources({ appointmentNumber }: { appointmentNumber: string }) {
  const { status, session, authGeneration } = useSession();
  if (status === "loading") return <CashierVisitSources review={{ status: "loading" }} />;
  if (status === "error") return <CashierVisitSources review={{ status: "unavailable" }} />;
  if (status !== "authenticated" || session?.mode !== "live" || session.user.roles[0] !== "CAS") {
    return <CashierVisitSources review={{ status: "denied" }} />;
  }
  return <ExactSelection key={`${authGeneration}:${appointmentNumber}`} appointmentNumber={appointmentNumber} />;
}

function ExactSelection({ appointmentNumber }: { appointmentNumber: string }) {
  const [selection, setSelection] = useState<{
    review: VisitSourceReview;
    displayNumber?: string;
  }>({ review: { status: "loading" } });

  useEffect(() => {
    const request = new AbortController();
    void readCashierVisitSources(appointmentNumber, request.signal).then(
      (result) => {
        if (request.signal.aborted) return;
        if (result.completeness === "unknown") {
          setSelection({ review: { status: "unknown" } });
          return;
        }
        setSelection({
          displayNumber: appointmentNumber,
          review: {
            status: "ready",
            financialUnconfirmed: result.state === "unknown",
            items: result.sources.map(({ status, ...row }) => ({
              ...row,
              billing: billingLabels[status],
            })),
          },
        });
      },
      (error: unknown) => {
        if (!request.signal.aborted) {
          setSelection({
            review: { status: error instanceof CashierVisitSourceError ? error.kind : "unavailable" },
          });
        }
      },
    );
    return () => request.abort();
  }, [appointmentNumber]);

  return <CashierVisitSources appointmentNumber={selection.displayNumber} review={selection.review} />;
}

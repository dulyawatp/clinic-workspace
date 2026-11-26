import { useEffect, useRef, useState } from "react";
import { captureClinicRequestContext } from "../../transport/native/frappe";
import {
  canSubmitReceptionCheckin,
  fetchReceptionEligibility,
  submitReceptionCheckin,
} from "../../transport/native/reception-checkin";
import { ProductionReceptionCheckInView } from "./ProductionReceptionCheckInView";

type State =
  | "checking"
  | "unavailable"
  | "ready"
  | "submitting"
  | "success"
  | "uncertain";
// Retained for this JS session across workspace/page remounts. Never persist the token.
const unknown = new Set<string>();
export function ReceptionCheckInController({
  appointmentId,
  modified,
  owner,
}: {
  appointmentId: string;
  modified: string;
  owner: string;
}) {
  const marker = JSON.stringify([owner, appointmentId]);
  const [state, setState] = useState<State>(() =>
    unknown.has(marker) ? "uncertain" : "checking",
  );
  const confirmation = useRef<string | null>(null);
  const busy = useRef(false);
  const active = useRef(false);
  const generation = useRef(0);
  const requestIsCurrent = useRef<() => boolean>(() => false);
  useEffect(() => {
    let mounted = true;
    active.current = true;
    const current = captureClinicRequestContext();
    requestIsCurrent.current = current;
    if (!unknown.has(marker)) {
      void fetchReceptionEligibility(appointmentId, modified)
        .then((result) => {
          if (!mounted || !current()) return;
          if (result.eligible) {
            confirmation.current = result.confirmation;
            setState("ready");
          } else setState("unavailable");
        })
        .catch(() => {
          if (mounted && current()) setState("unavailable");
        });
    }
    return () => {
      mounted = false;
      active.current = false;
      generation.current += 1;
      confirmation.current = null;
    };
  }, [appointmentId, modified, marker]);
  function confirm() {
    if (
      busy.current ||
      unknown.has(marker) ||
      state !== "ready" ||
      !confirmation.current ||
      !requestIsCurrent.current()
    )
      return;
    if (!canSubmitReceptionCheckin()) {
      setState("unavailable");
      return;
    }
    busy.current = true;
    const token = confirmation.current;
    confirmation.current = null;
    unknown.add(marker);
    setState("submitting");
    const current = captureClinicRequestContext();
    const started = generation.current;
    void submitReceptionCheckin(appointmentId, token)
      .then(() => {
        if (!current() || started !== generation.current) return;
        unknown.delete(marker);
        if (active.current) setState("success");
      })
      .catch(() => {
        if (active.current && current() && started === generation.current)
          setState("uncertain");
      });
  }
  return <ProductionReceptionCheckInView state={state} onConfirm={confirm} />;
}

import { useEffect, useRef, useState } from "react";
import { useSession } from "../../app/SessionProvider";
import { Button, Card } from "../../design/components";
import { useLocale } from "../../i18n/LocaleProvider";
import {
  isHandoffAppointmentNumber,
  publishPrivateBillingHandoff,
} from "../../transport/native/private-billing-handoff";

/** Mount only from a freshly verified native number on the completed linked visit. */
export function DoctorBillingHandoff({ appointmentNumber }: { appointmentNumber: string }) {
  const { status, session, authGeneration } = useSession();
  if (status !== "authenticated" || session?.mode !== "live" ||
    session.user.roles.length !== 1 || session.user.roles[0] !== "DOC" ||
    !isHandoffAppointmentNumber(appointmentNumber)) return null;

  const marker = markerKey(session.user.id, appointmentNumber);
  return <PublishForm key={`${authGeneration}:${marker}`} marker={marker} appointmentNumber={appointmentNumber} />;
}

// Same-tab recovery marker; no names, recipients, raw identifiers or visit data.
function markerKey(actor: string, appointment: string) {
  const scope = JSON.stringify([actor, appointment]);
  let fingerprint = 0xcbf29ce484222325n;
  for (let i = 0; i < scope.length; i++) {
    fingerprint = BigInt.asUintN(64, (fingerprint ^ BigInt(scope.charCodeAt(i))) * 0x100000001b3n);
  }
  return `clinic.billing-handoff.${fingerprint.toString(16)}`;
}

type PublishState = "idle" | "pending" | "published" | "uncertain" | "blocked";

function initialState(marker: string): PublishState {
  try {
    const value = sessionStorage.getItem(marker);
    return value === null ? "idle" : value === "published" ? "published" : "uncertain";
  } catch {
    return "blocked";
  }
}

function PublishForm({ appointmentNumber, marker }: { appointmentNumber: string; marker: string }) {
  const { locale } = useLocale();
  const th = locale === "th";
  const [state, setState] = useState<PublishState>(() => initialState(marker));
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);

  async function publish() {
    if (state !== "idle" || active.current) return;
    const current = initialState(marker);
    if (current !== "idle") {
      setState(current);
      return;
    }
    try {
      sessionStorage.setItem(marker, "pending");
    } catch {
      setState("blocked");
      return;
    }
    const request = new AbortController();
    active.current = request;
    setState("pending");
    try {
      await publishPrivateBillingHandoff(appointmentNumber, request.signal);
      if (!request.signal.aborted) {
        try { sessionStorage.setItem(marker, "published"); } catch { /* Keep the pending marker. */ }
        setState("published");
      }
    } catch {
      if (!request.signal.aborted) setState("uncertain");
    }
  }

  const notices = {
    idle: "",
    pending: th ? "กำลังส่งข้อมูลให้แคชเชียร์…" : "Publishing handoff…",
    published: th
      ? "ส่งข้อมูลเข้าคิวค่าบริการของบริษัทแล้ว"
      : "Handoff published to the company billing queue.",
    uncertain: th
      ? "ยังยืนยันการส่งไม่ได้ ให้แคชเชียร์ตรวจสอบเลขที่นัดนี้ในคิวค่าบริการของบริษัท หากไม่พบ ให้ติดต่อผู้ดูแลระบบ อย่าส่งข้อมูลหรือบันทึกการตรวจซ้ำ"
      : "Publish could not be confirmed. Ask a cashier to check the company billing queue for this appointment. If unavailable, contact support. Do not publish again or resubmit the encounter.",
    blocked: th
      ? "ไม่สามารถส่งข้อมูลอย่างปลอดภัยได้ในขณะนี้"
      : "Could not start a protected handoff. Nothing was sent from this attempt.",
  };

  return (
    <Card
      title={th ? "ส่งต่อข้อมูลค่าบริการ" : "Billing handoff"}
      hint={th
        ? "การส่งต่อจะแชร์ข้อมูลค่าตรวจ รายการแล็บ รายการยา และคำขอหัตถการที่ส่งแล้วให้แคชเชียร์ที่มีสิทธิ์ในบริษัท โดยไม่ออกใบแจ้งหนี้หรือแก้ไขบันทึกการตรวจ"
        : "Publishing shares the current consultation, lab, medication and submitted procedure orders with authorized cashiers in the company. It does not issue an invoice or change the encounter."}
    >
      <div className="pc-stack">
        <p role="status" className="pc-note">{notices[state]}</p>
        <p><strong>{th ? "เลขที่นัด:" : "Appointment number:"}</strong>{" "}
          <bdi className="ops-mono">{appointmentNumber}</bdi></p>
        {state === "idle" && (
          <div>
            <Button variant="primary" onClick={() => void publish()}>
              {th ? "ส่งเข้าคิวค่าบริการ" : "Publish billing handoff"}
            </Button>
          </div>
        )}
      </div>
    </Card>
  );
}

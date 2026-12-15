import { STAFF_ACTIONS, type SessionDTO } from "../../domain/session";
import { nativeTransportEnabled } from "../../transport/native/flag";

/** Presentation gate only; native Frappe authorizes each operation. */
export function canViewOwnerStaff(session: SessionDTO): boolean {
  return (
    nativeTransportEnabled() &&
    session.mode === "live" &&
    session.user.roles.length === 1 &&
    session.eligibleWorkspaces?.includes(session.user.roles[0]!) === true &&
    Array.isArray(session.staffActions) &&
    STAFF_ACTIONS.some((action) => session.staffActions?.includes(action))
  );
}

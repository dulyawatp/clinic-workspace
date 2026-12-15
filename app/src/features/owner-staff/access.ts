import { STAFF_ACTIONS, STAFF_ROLE_MODES, type SessionDTO, type StaffRoleMode } from "../../domain/session";
import { nativeTransportEnabled } from "../../transport/native/flag";

export function staffRoleModesFor(session: SessionDTO): readonly StaffRoleMode[] {
  const modes = session.staffRoleModes;
  if (!session.staffActions?.includes("roles") || !Array.isArray(modes)) return [];
  const recognized = STAFF_ROLE_MODES.filter((mode) => modes.includes(mode));
  return recognized.length === modes.length ? recognized : [];
}

/** Presentation gate only; native Frappe authorizes each operation. */
export function canViewOwnerStaff(session: SessionDTO): boolean {
  return (
    nativeTransportEnabled() &&
    session.mode === "live" &&
    session.user.roles.length === 1 &&
    session.eligibleWorkspaces?.includes(session.user.roles[0]!) === true &&
    Array.isArray(session.staffActions) &&
    STAFF_ACTIONS.some((action) =>
      session.staffActions?.includes(action) && (action !== "roles" || staffRoleModesFor(session).length > 0)
    )
  );
}

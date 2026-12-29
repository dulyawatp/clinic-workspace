import { QueryClientContext } from "@tanstack/react-query";
import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { ROLE_HOME, surfacePath } from "../design/surfaces";
import { getCapability, type RoleCode } from "../domain/capability";
import { type AppError, fromWire } from "../domain/errors";
import { isRoleList, isSessionDTO, type SessionDTO } from "../domain/session";
import type { LivePatientRegistrationRecovery } from "../features/patients/LivePatientRegistrationFlow";
import type { VerifiedLivePatientRegistration } from "../features/patients/LivePatientRegistrationNotice";
import { postLogout } from "../transport/auth";
import { nativeTransportEnabled } from "../transport/native/flag";
import { setClinicForbiddenHandler, setClinicRequestContext } from "../transport/native/frappe";
import { assertLegacyRoute } from "../transport/native/legacy";
import {
  clearNativeCsrfToken,
  fetchNativeSession,
  inspectNativeSession,
  subscribeNativeAuthInvalidation,
} from "../transport/native/session";

export type SessionStatus = "loading" | "authenticated" | "workspace" | "anonymous" | "error";
type NativeHoursAuth = "confirmed" | "checking" | "unavailable";

export interface SessionRefreshResult {
  status: CheckedSessionState["status"] | "superseded";
  /** Check again immediately before caller side effects; newer checks invalidate it. */
  isCurrent: () => boolean;
}

export interface SessionContextValue {
  status: SessionStatus;
  session: SessionDTO | null;
  /**
   * Monotonic identity generation. It changes on every session identity
   * transition (anonymous/loading, different session/user/roles), so read
   * queries can key their cache per identity and never observe a previous
   * user's rows.
   */
  authGeneration: number;
  /** Calendar discovery was withdrawn in this identity, not initially absent. */
  appointmentCalendarRevoked: boolean;
  patientRegistration: PatientRegistrationScope | null;
  /** Resume verification gates doctor hours without unmounting the workspace. */
  nativeHoursAuth: NativeHoursAuth;
  /** Catalogue discovery does not attest current record, field or price scope. */
  labCatalogueReadGeneration: number;
  staffGenericWritePending: boolean;
  hasPendingStaffGenericWrite: () => boolean;
  beginStaffGenericWrite: () => (() => void) | null;
  refresh: () => Promise<SessionRefreshResult>;
  openWorkspaceChooser: () => Promise<void>;
  chooseWorkspace: (role: RoleCode) => Promise<void>;
  /**
   * Direct negotiated selection for an authenticated live workspace. Carries
   * a prescription target only for a confirmed DOC to PHA switch.
   */
  switchWorkspace?: (
    role: RoleCode,
    prescription?: { request: string; version: string },
  ) => Promise<void>;
  /** One-shot pharmacy destination; never persisted and cleared on context loss. */
  pharmacyTarget?: { request: string; version: string };
  clearPharmacyTarget?: () => void;
  workspaceHomePending: string | null;
  clearWorkspaceHomePending: () => void;
  workspaceSelectionFailed: boolean;
  previousWorkspace: RoleCode | undefined;
  /** Owns successful logout reconciliation independently of initiating page lifetime. */
  logout: () => Promise<SessionRefreshResult>;
  /**
   * Safe failure of the last logout attempt, kept only for the identity that
   * attempted it. Revocation unmounts the initiating page, so the provider
   * retains this until that surface shows it once.
   */
  logoutFailure: AppError | null;
  /** One-shot consumption: feedback never survives into a later view. */
  clearLogoutFailure: () => void;
}

export type PatientRegistrationScope = {
  active: boolean;
  recovery: LivePatientRegistrationRecovery;
  saved: VerifiedLivePatientRegistration | null;
};

interface SessionState {
  status: SessionStatus;
  session: SessionDTO | null;
  workspaceSelectionFailed?: boolean;
  previousWorkspace?: RoleCode;
}

type CheckedSessionState = SessionState & {
  status: Exclude<SessionStatus, "loading">;
};

interface SessionSnapshot {
  state: SessionState;
  authGeneration: number;
  appointmentCalendarRevoked: boolean;
  patientRegistration: PatientRegistrationScope | null;
}

/** A missing or expired session is a normal anonymous state, never an error. */
const ANONYMOUS: CheckedSessionState = { status: "anonymous", session: null };
const LOADING: SessionState = { status: "loading", session: null };
const CHECK_ERROR: CheckedSessionState = { status: "error", session: null };

const SessionContext = createContext<SessionContextValue | null>(null);

const PREFERENCE_KEY = "clinic.workspace";

function readPreference(epoch: string): RoleCode | undefined {
  try {
    const value = sessionStorage.getItem(PREFERENCE_KEY);
    const roles = [value?.startsWith(`${epoch}:`) ? value.slice(epoch.length + 1) : undefined];
    return isRoleList(roles) ? roles[0] : undefined;
  } catch {
    return undefined;
  }
}

function savePreference(epoch: string, workspace: RoleCode): void {
  try {
    sessionStorage.setItem(PREFERENCE_KEY, `${epoch}:${workspace}`);
  } catch {
    // Storage may be disabled; the confirmed workspace still works in memory.
  }
}

function sameNativeSession(first: SessionDTO, next: SessionDTO): boolean {
  return first.sessionEpoch === next.sessionEpoch && first.user.id === next.user.id;
}

/** Only the negotiated native workspace flow shares unresolved write markers. */
export function nativeWriteMarkerOwner(session: SessionDTO | null): string | undefined {
  return session?.mode === "live" && session.eligibleWorkspaces
    ? JSON.stringify([session.sessionEpoch, session.user.id])
    : undefined;
}

function workspaceChooser(
  session: SessionDTO,
  previousWorkspace?: RoleCode,
  workspaceSelectionFailed = false,
): CheckedSessionState {
  return {
    status: "workspace",
    session: {
      mode: "live",
      sessionEpoch: session.sessionEpoch,
      user: { ...session.user, roles: [] },
      capabilities: {},
      eligibleWorkspaces: session.eligibleWorkspaces ?? session.user.roles,
    },
    previousWorkspace,
    workspaceSelectionFailed,
  };
}

function prescriptionTarget(
  value: { request: string; version: string } | undefined,
): { request: string; version: string } | undefined {
  if (!value) return undefined;
  const valid = (text: unknown): text is string =>
    typeof text === "string" && text.trim().length > 0 && text.length <= 256;
  return valid(value.request) && valid(value.version)
    ? { request: value.request, version: value.version }
    : undefined;
}

async function fetchSession(
  preferred: { epoch: string; role: RoleCode } | undefined,
  isCurrent: () => boolean,
): Promise<CheckedSessionState> {
  if (nativeTransportEnabled()) {
    const session = await fetchNativeSession();
    if (!isCurrent()) return CHECK_ERROR;
    if (!session) return ANONYMOUS;
    const role = preferred?.epoch === session.sessionEpoch
      ? preferred.role
      : readPreference(session.sessionEpoch);
    if (role && session.user.roles[0] !== role) {
      const choice = session.eligibleWorkspaces?.find((entry) => entry === role);
      if (!choice) return workspaceChooser(session, undefined, true);
      try {
        const selected = await fetchNativeSession(choice);
        if (!selected) return ANONYMOUS;
        if (!sameNativeSession(session, selected)) return CHECK_ERROR;
        return { status: "authenticated", session: selected };
      } catch {
        // Selection might have been revoked between the two reads. Only use
        // fresh choices, never fall back to a different active workspace.
        if (!isCurrent()) return CHECK_ERROR;
        const latest = await fetchNativeSession();
        if (!latest) return ANONYMOUS;
        if (!sameNativeSession(session, latest)) return CHECK_ERROR;
        return workspaceChooser(latest, undefined, true);
      }
    }
    return session.user.roles.length === 0
      ? workspaceChooser(session)
      : { status: "authenticated", session };
  }

  assertLegacyRoute();
  const response = await fetch("/api/session", {
    cache: "no-store",
    credentials: "same-origin",
    headers: { accept: "application/json" },
  });

  // No retry path for 401: a rejected session is simply anonymous.
  if (response.status === 401) return ANONYMOUS;
  if (!response.ok) return CHECK_ERROR;

  const body: unknown = await response.json();
  return isSessionDTO(body)
    ? { status: "authenticated", session: body }
    : CHECK_ERROR;
}

/**
 * Identity of a session state. Roles are part of it because the same user
 * account could come back with a different role set, which changes the
 * fixture read surface.
 */
function identityOf(state: SessionState): string {
  if (state.status !== "authenticated" || state.session === null) {
    return state.status;
  }
  return JSON.stringify([
    state.status,
    state.session.sessionEpoch,
    state.session.mode ?? "fixture",
    state.session.user.id,
    state.session.user.roles,
  ]);
}

/**
 * Safe client error for a failed logout request: only the machine code leaves
 * the transport, never upstream text.
 */
function safeError(cause: unknown): AppError {
  const code =
    typeof cause === "object" && cause !== null && "code" in cause
      ? fromWire(cause.code)
      : "UNKNOWN";
  const retryable =
    typeof cause === "object" &&
    cause !== null &&
    "retryable" in cause &&
    cause.retryable === true;
  return { code, retryable };
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const queryClient = useContext(QueryClientContext);
  const [snapshot, setSnapshot] = useState<SessionSnapshot>({
    state: LOADING,
    authGeneration: 0,
    appointmentCalendarRevoked: false,
    patientRegistration: null,
  });
  // Monotonic request generation: a stalled earlier response never overwrites a
  // newer one or a state update after unmount.
  const generation = useRef(0);
  const identity = useRef(identityOf(LOADING));
  const authGeneration = useRef(0);
  // Retain affirmative discovery through refresh loading/error, never across
  // a confirmed sign-out or a different authenticated identity.
  const calendarDiscoveredIdentity = useRef<string>();
  const patientRegistration = useRef<PatientRegistrationScope | null>(null);
  const pendingRegistrationRefresh = useRef<{
    actorId: string;
    sessionEpoch: string;
    operationKey: string;
    statusOnly?: boolean;
  }>();
  const [hoursAuth, setHoursAuth] = useState<{
    generation: number;
    status: NativeHoursAuth;
  }>();
  const [labCatalogueReadGeneration, setLabCatalogueReadGeneration] = useState(0);
  const stateRef = useRef<SessionState>(LOADING);
  const preference = useRef<{ epoch: string; role: RoleCode } | undefined>(undefined);
  const [workspaceHomePending, setWorkspaceHomePending] = useState<string | null>(null);
  const [pharmacyTarget, setPharmacyTarget] = useState<{
    request: string;
    version: string;
    generation: number;
    identity: string;
  } | null>(null);
  const visibilityEpoch = useRef(0);
  // Last confirmed server session survives loading/error/anonymous snapshots.
  // Request/cache generations change on every check, not only replacements.
  const confirmedEpoch = useRef<string | null>(null);
  const ambiguousHoursEpoch = useRef<string | null>(null);
  const markerOwner = useRef<string | undefined>(undefined);
  const lifetime = useRef(0);
  const [logoutFailure, setLogoutFailure] = useState<AppError | null>(null);
  // Keep only actor/session keys until the POST settles, even across route remounts.
  const staffGenericWrites = useRef(new Set<string>());
  const [pendingStaffWrites, setPendingStaffWrites] = useState<ReadonlySet<string>>(() => new Set());

  const commit = useCallback(
    (state: SessionState, refreshing = false) => {
      const previous = stateRef.current;
      stateRef.current = state;
      const nextIdentity = identityOf(state);
      if (state.status === "loading") {
        if (!refreshing) {
          pendingRegistrationRefresh.current = undefined;
        } else if (previous.status === "authenticated") {
          const recovery = patientRegistration.current?.recovery;
          const operationKey = recovery?.operationKey;
          pendingRegistrationRefresh.current =
            previous.session && operationKey
              ? {
                  actorId: previous.session.user.id,
                  sessionEpoch: previous.session.sessionEpoch,
                  operationKey,
                  statusOnly: recovery?.statusOnly,
                }
              : undefined;
        }
      }
      if ((state.status === "authenticated" || state.status === "workspace") && state.session) {
        if (ambiguousHoursEpoch.current !== state.session.sessionEpoch)
          ambiguousHoursEpoch.current = null;
        confirmedEpoch.current = state.session.sessionEpoch;
        markerOwner.current = nativeTransportEnabled() ? nativeWriteMarkerOwner(state.session) : undefined;
      }
      if (nativeTransportEnabled() && (state.status !== "authenticated" || nextIdentity !== identity.current)) {
        const role = state.status === "authenticated" && state.session?.user.roles[0];
        setClinicRequestContext(role && state.session ? {
          workspace: role,
          sessionEpoch: state.session.sessionEpoch,
        } : null);
      }
      if (state.status === "anonymous") {
        markerOwner.current = undefined;
        setWorkspaceHomePending(null);
        preference.current = undefined;
        if (nativeTransportEnabled()) {
          try { sessionStorage.removeItem(PREFERENCE_KEY); } catch { /* optional storage */ }
        }
      }
      if (nextIdentity !== identity.current) {
        identity.current = nextIdentity;
        authGeneration.current += 1;
        const previousRegistration = patientRegistration.current;
        if (previousRegistration) {
          previousRegistration.active = false;
          previousRegistration.saved = null;
          previousRegistration.recovery.operationKey = null;
          previousRegistration.recovery.statusOnly = false;
        }
        const selected = state.session;
        const pending = pendingRegistrationRefresh.current;
        const carried =
          pending &&
          selected &&
          pending.actorId === selected.user.id &&
          pending.sessionEpoch === selected.sessionEpoch
            ? pending
            : undefined;
        patientRegistration.current =
          state.status === "authenticated" &&
          selected?.mode === "live" &&
          selected.user.roles.length === 1 &&
          selected.user.roles[0] === "REC"
            ? {
                active: true,
                recovery: {
                  operationKey: carried?.operationKey ?? null,
                  // A withdrawn write stays status-only until this key settles.
                  statusOnly:
                    carried !== undefined &&
                    (carried.statusOnly === true ||
                      selected.capabilities["write.patient.register"] !==
                        "enabled"),
                },
                saved: null,
              }
            : null;
        // Logout feedback belongs to the identity that attempted it, never to
        // a replacement one.
        setLogoutFailure(null);
        setPharmacyTarget(null);
        if (queryClient) {
          void queryClient.cancelQueries();
          const owner = markerOwner.current;
          const keepMarker = (query: { meta?: Record<string, unknown> }) =>
            owner !== undefined && query.meta?.nativeWriteMarker === owner;
          queryClient.removeQueries({ predicate: (query) => !keepMarker(query) });
          for (const query of queryClient.getQueryCache().findAll({ predicate: keepMarker })) {
            const reset = query.meta?.resetNativeWorkspaceState;
            if (typeof reset === "function") reset();
          }
        }
      }
      if (state.status !== "loading") {
        pendingRegistrationRefresh.current = undefined;
      }
      const appointmentCalendarRevoked =
        state.status === "authenticated" &&
        state.session?.appointmentCalendar !== true &&
        calendarDiscoveredIdentity.current === nextIdentity;
      if (
        state.status === "authenticated" &&
        state.session?.appointmentCalendar === true
      ) {
        calendarDiscoveredIdentity.current = nextIdentity;
      } else if (
        state.status === "anonymous" ||
        (state.status === "authenticated" && !appointmentCalendarRevoked)
      ) {
        calendarDiscoveredIdentity.current = undefined;
      }
      setSnapshot({
        state,
        authGeneration: authGeneration.current,
        appointmentCalendarRevoked,
        patientRegistration: patientRegistration.current,
      });
    },
    [queryClient],
  );

  /**
   * Drops the unverified local identity and every cached row immediately, and
   * supersedes any in-flight session check. Used before a logout request is
   * sent, so no protected content outlives the decision to sign out.
   */
  const revoke = useCallback(() => {
    generation.current += 1;
    commit(LOADING);
  }, [commit]);

  const clearLogoutFailure = useCallback(() => {
    setLogoutFailure(null);
  }, []);

  const clearWorkspaceHomePending = useCallback(() => {
    setWorkspaceHomePending(null);
  }, []);

  const clearPharmacyTarget = useCallback(() => {
    setPharmacyTarget(null);
  }, []);

  const refresh = useCallback(async (): Promise<SessionRefreshResult> => {
    const current = generation.current + 1;
    generation.current = current;

    // The status-only key stays private until the same registration binding is verified.
    commit(LOADING, true);
    const isCurrent = () => generation.current === current;

    let next: CheckedSessionState;
    try {
      next = await fetchSession(preference.current, isCurrent);
    } catch {
      next = CHECK_ERROR;
    }

    if (generation.current !== current) {
      return { status: "superseded", isCurrent };
    }

    commit(next);
    return { status: next.status, isCurrent };
  }, [commit]);

  const openWorkspaceChooser = useCallback(async () => {
    const before = stateRef.current;
    const previous = before.session;
    if (before.status !== "authenticated" || !previous || (previous.eligibleWorkspaces?.length ?? 0) < 2) return;
    const current = ++generation.current;
    commit(LOADING);
    let next: CheckedSessionState;
    try {
      const session = await fetchNativeSession();
      next = !session ? ANONYMOUS
        : sameNativeSession(previous, session)
          ? workspaceChooser(session, previous.user.roles[0])
          : CHECK_ERROR;
    } catch {
      next = CHECK_ERROR;
    }
    if (generation.current === current) commit(next);
  }, [commit]);

  const selectWorkspace = useCallback(
    async (
      role: RoleCode,
      before: SessionState,
      previous: SessionDTO,
      onConfirmed?: () => void,
    ) => {
      const current = ++generation.current;
      commit(LOADING);
      let next: CheckedSessionState;
      try {
        const session = await fetchNativeSession(role);
        if (generation.current !== current) return;
        if (!session) {
          next = ANONYMOUS;
        } else if (!sameNativeSession(previous, session) || session.user.roles[0] !== role) {
          next = CHECK_ERROR;
        } else {
          savePreference(session.sessionEpoch, role);
          preference.current = { epoch: session.sessionEpoch, role };
          setWorkspaceHomePending(surfacePath(ROLE_HOME[role]));
          next = { status: "authenticated", session };
        }
      } catch {
        if (generation.current !== current) return;
        try {
          const latest = await fetchNativeSession();
          next = !latest ? ANONYMOUS
            : sameNativeSession(previous, latest)
              ? workspaceChooser(latest, before.previousWorkspace, true)
              : CHECK_ERROR;
        } catch {
          next = CHECK_ERROR;
        }
      }
      if (generation.current !== current) return;
      commit(next);
      if (next.status === "authenticated" && next.session !== null) onConfirmed?.();
    },
    [commit],
  );

  const chooseWorkspace = useCallback(async (role: RoleCode) => {
    const before = stateRef.current;
    const previous = before.session;
    if (before.status !== "workspace" || !previous?.eligibleWorkspaces?.includes(role)) return;
    await selectWorkspace(role, before, previous);
  }, [selectWorkspace]);

  const switchWorkspace = useCallback(async (
    role: RoleCode,
    prescription?: { request: string; version: string },
  ) => {
    const before = stateRef.current;
    const previous = before.session;
    const from = previous?.user.roles[0];
    if (
      before.status !== "authenticated" || !previous || previous.mode !== "live" ||
      from === undefined || from === role || !previous.eligibleWorkspaces?.includes(role)
    ) return;
    const target = from === "DOC" && role === "PHA"
      ? prescriptionTarget(prescription)
      : undefined;
    const visibility = visibilityEpoch.current;
    const visible = document.visibilityState !== "hidden";
    await selectWorkspace(role, before, previous, () => {
      if (target && visible && visibilityEpoch.current === visibility &&
          document.visibilityState !== "hidden") {
        setPharmacyTarget({
          ...target,
          generation: authGeneration.current,
          identity: identity.current,
        });
      }
    });
  }, [selectWorkspace]);

  const logout = useCallback(async (): Promise<SessionRefreshResult> => {
    const originatingEpoch = confirmedEpoch.current;
    const originatingIdentity = identity.current;
    const originatingLifetime = lifetime.current;
    // A new attempt replaces any previous feedback: exactly one is surfaced.
    setLogoutFailure(null);
    // Revoke before the request: protected UI and cache are gone whatever the
    // outcome turns out to be, and only a confirmed server response restores
    // them.
    revoke();

    let failure: AppError | null = null;
    try {
      await postLogout();
    } catch (cause) {
      failure = safeError(cause);
    }

    if (lifetime.current !== originatingLifetime) {
      return { status: "superseded", isCurrent: () => false };
    }
    // A session confirmed after the revoke belongs to a newer login and
    // supersedes this logout. Same-session checks (loading/error included)
    // must still reconcile.
    if (
      confirmedEpoch.current !== null &&
      confirmedEpoch.current !== originatingEpoch
    ) {
      return { status: "superseded", isCurrent: () => false };
    }

    // Reconcile with a GET on success and on failure; the POST is never
    // repeated. A failed reconciliation leaves the error state in place.
    const result = await refresh();
    if (failure !== null && result.status === "authenticated") {
      // The reconciliation GET can itself confirm a replacement identity that
      // landed before it. Feedback must never cross identities, so epoch,
      // full identity and currency are rechecked after the await, not only
      // before it.
      if (
        !result.isCurrent() ||
        confirmedEpoch.current !== originatingEpoch ||
        identity.current !== originatingIdentity
      ) {
        return { status: "superseded", isCurrent: () => false };
      }
      // Revocation unmounted the initiating route (the real router guards the
      // whole shell), so only provider state can still report this failure to
      // the same identity. It is retained here and consumed once by the
      // profile surface, never shown to a replacement identity.
      setLogoutFailure(failure);
      throw failure;
    }
    return result;
  }, [refresh, revoke]);

  useEffect(() => {
    const onVisibilityChange = () => {
      if (document.visibilityState !== "hidden") return;
      visibilityEpoch.current += 1;
      setPharmacyTarget(null);
    };
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => document.removeEventListener("visibilitychange", onVisibilityChange);
  }, []);

  useEffect(() => {
    if (!nativeTransportEnabled()) return;
    let pending: { generation: number; checksHours: boolean; fromForbidden: boolean } | undefined;
    const reportHoursAuth = (status: NativeHoursAuth) => {
      setHoursAuth({ generation: authGeneration.current, status });
    };
    const recheckWorkspace = (onResume: boolean) => {
      const before = stateRef.current;
      const session = before.session;
      const role = session?.user.roles[0];
      if (before.status !== "authenticated" || !session || !role) return;
      // One-role native doctors need the same hours check on resume. Other
      // workspaces keep the existing negotiated-workspace revocation check.
      const resumeHours = onResume && role === "DOC";
      if (!resumeHours && !session.eligibleWorkspaces) return;
      if (onResume && session.labCatalogueRead) {
        // Refresh can confirm discovery without confirming any previous result.
        // Invalidate only catalogue reads, never the session or write forms.
        setLabCatalogueReadGeneration((value) => value + 1);
      }
      const current = generation.current;
      const previous = pending?.generation === current ? pending : undefined;
      if (previous && (onResume ? !resumeHours || previous.checksHours : previous.fromForbidden)) return;
      // A 403 is newer permission evidence than a pending focus check. Replace
      // that check, carrying its doctor-hours obligation if it had one.
      const checksHours = resumeHours || previous?.checksHours === true;
      const check = { generation: current, checksHours, fromForbidden: !onResume };
      pending = check;
      const isCurrent = () => generation.current === current && pending === check;
      const updateDiscovery = (eligible: RoleCode[], fresh?: SessionDTO) => {
        if (!isCurrent()) return;
        const { defaultCompany, staffActions, staffRoleModes, labCatalogueRead, appointmentCalendar } = fresh ?? {};
        const companyUnchanged = defaultCompany === session.defaultCompany;
        if (!session.eligibleWorkspaces) {
          if (!companyUnchanged) commit({ status: "authenticated", session: { ...session, defaultCompany } });
          return;
        }
        const book = "write.appointment.book";
        const previousBooking = getCapability(session.capabilities, book);
        // A chooser or failed recheck is not a selected REC capability read.
        const booking = role === "REC" && fresh?.user.roles[0] === "REC"
          ? getCapability(fresh.capabilities, book)
          : previousBooking;
        if (eligible.join("|") === session.eligibleWorkspaces.join("|") &&
            (staffActions ?? []).join("|") === (session.staffActions ?? []).join("|") &&
            (staffRoleModes ?? []).join("|") === (session.staffRoleModes ?? []).join("|") &&
            labCatalogueRead === session.labCatalogueRead &&
            booking === previousBooking &&
            appointmentCalendar === session.appointmentCalendar && companyUnchanged) return;
        // Keep auth generation, request context, and other capabilities stable.
        const capabilities = booking === previousBooking
          ? session.capabilities
          : { ...session.capabilities, [book]: booking };
        commit({ status: "authenticated", session: { ...session, capabilities, eligibleWorkspaces: eligible, defaultCompany, staffActions, staffRoleModes, labCatalogueRead, appointmentCalendar } });
      };
      if (checksHours) reportHoursAuth("checking");
      void inspectNativeSession().then(
        async (latest) => {
          if (!isCurrent()) return;
          if (!latest || !sameNativeSession(session, latest)) {
            generation.current += 1;
            commit(latest ? CHECK_ERROR : ANONYMOUS);
            return;
          }
          const eligible = latest.eligibleWorkspaces ?? latest.user.roles;
          if (!eligible.includes(role)) {
            if (!session.eligibleWorkspaces) {
              generation.current += 1;
              commit(CHECK_ERROR);
              return;
            }
            // Keep the old preference until the user makes a fresh choice.
            preference.current = { epoch: session.sessionEpoch, role };
            savePreference(session.sessionEpoch, role);
            generation.current += 1;
            commit(workspaceChooser(latest, role, true));
            return;
          }
          if (!session.eligibleWorkspaces || latest.user.roles[0] === role) {
            if (checksHours) reportHoursAuth("confirmed");
            updateDiscovery(eligible, latest);
            return;
          }
          // The unselected bootstrap confirms identity and eligibility but
          // carries no action discovery when multiple workspaces are assigned.
          // Read the current choice without accepting a new CSRF credential.
          let scoped: SessionDTO | null;
          try {
            scoped = await inspectNativeSession(role);
          } catch (cause) {
            if (!isCurrent()) return;
            if (safeError(cause).code === "FORBIDDEN") {
              generation.current += 1;
              commit(CHECK_ERROR);
            } else {
              if (checksHours) reportHoursAuth("unavailable");
              updateDiscovery(eligible);
            }
            return;
          }
          if (!isCurrent()) return;
          if (!scoped || !sameNativeSession(session, scoped)) {
            generation.current += 1;
            commit(scoped ? CHECK_ERROR : ANONYMOUS);
            return;
          }
          if (checksHours) reportHoursAuth("confirmed");
          updateDiscovery(scoped.eligibleWorkspaces ?? eligible, scoped);
        },
        (cause: unknown) => {
          if (!isCurrent()) return;
          if (checksHours) reportHoursAuth("unavailable");
          if (session.eligibleWorkspaces && safeError(cause).code === "FORBIDDEN") {
            generation.current += 1;
            commit(CHECK_ERROR);
          } else {
            updateDiscovery(session.eligibleWorkspaces ?? session.user.roles);
          }
        },
      ).finally(() => {
        if (pending === check) pending = undefined;
      });
    };
    const onFocus = () => {
      if (document.visibilityState === "visible") recheckWorkspace(true);
    };
    const onVisibilityChange = () => {
      const session = stateRef.current.session;
      if (document.visibilityState === "visible") {
        if (session?.user.roles[0] === "DOC" || session?.labCatalogueRead || session?.appointmentCalendar) recheckWorkspace(true);
      } else if (session?.user.roles[0] === "DOC") {
        // A check that started before hiding cannot confirm the next resume.
        if (pending?.checksHours) pending = undefined;
        reportHoursAuth("checking");
      }
    };
    const unsubscribe = subscribeNativeAuthInvalidation((ambiguous) => {
      if (ambiguous) ambiguousHoursEpoch.current = confirmedEpoch.current;
      clearNativeCsrfToken();
      void refresh();
    });
    setClinicForbiddenHandler(() => recheckWorkspace(false));
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      unsubscribe();
      pending = undefined;
      setClinicForbiddenHandler(undefined);
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [commit, refresh]);

  useEffect(() => {
    void refresh();
    return () => {
      generation.current += 1;
      lifetime.current += 1;
      pendingRegistrationRefresh.current = undefined;
      if (nativeTransportEnabled()) setClinicRequestContext(undefined);
    };
  }, [refresh]);

  const staffWriteOwner = nativeWriteMarkerOwner(snapshot.state.session);
  const exposedPharmacyTarget =
    pharmacyTarget !== null &&
    pharmacyTarget.generation === snapshot.authGeneration &&
    pharmacyTarget.identity === identityOf(snapshot.state)
      ? { request: pharmacyTarget.request, version: pharmacyTarget.version }
      : undefined;
  const value = useMemo<SessionContextValue>(
    () => ({
      status: snapshot.state.status,
      session: snapshot.state.session,
      authGeneration: snapshot.authGeneration,
      appointmentCalendarRevoked: snapshot.appointmentCalendarRevoked,
      patientRegistration: snapshot.patientRegistration,
      nativeHoursAuth: snapshot.state.session?.sessionEpoch === ambiguousHoursEpoch.current && ambiguousHoursEpoch.current !== null
        ? "unavailable"
        : hoursAuth?.generation === snapshot.authGeneration ? hoursAuth.status : "confirmed",
      labCatalogueReadGeneration,
      staffGenericWritePending: staffWriteOwner !== undefined && pendingStaffWrites.has(staffWriteOwner),
      hasPendingStaffGenericWrite: () => staffWriteOwner !== undefined && staffGenericWrites.current.has(staffWriteOwner),
      beginStaffGenericWrite: () => {
        const current = stateRef.current;
        if (staffWriteOwner === undefined || staffGenericWrites.current.has(staffWriteOwner) ||
          current.status !== "authenticated" || current.session !== snapshot.state.session ||
          !current.session?.staffActions?.includes("roles") || !current.session.staffRoleModes?.includes("generic")) return null;
        staffGenericWrites.current.add(staffWriteOwner);
        setPendingStaffWrites(new Set(staffGenericWrites.current));
        return () => {
          staffGenericWrites.current.delete(staffWriteOwner);
          setPendingStaffWrites(new Set(staffGenericWrites.current));
        };
      },
      refresh,
      openWorkspaceChooser,
      chooseWorkspace,
      switchWorkspace,
      pharmacyTarget: exposedPharmacyTarget,
      clearPharmacyTarget,
      workspaceHomePending,
      clearWorkspaceHomePending,
      workspaceSelectionFailed: snapshot.state.workspaceSelectionFailed ?? false,
      previousWorkspace: snapshot.state.previousWorkspace,
      logout,
      logoutFailure,
      clearLogoutFailure,
    }),
    [snapshot, hoursAuth, labCatalogueReadGeneration, staffWriteOwner, pendingStaffWrites, refresh, openWorkspaceChooser, chooseWorkspace, switchWorkspace, exposedPharmacyTarget, clearPharmacyTarget, workspaceHomePending,
      clearWorkspaceHomePending, logout, logoutFailure, clearLogoutFailure],
  );

  return (
    <SessionContext.Provider value={value}>{children}</SessionContext.Provider>
  );
}

export function useSession(): SessionContextValue {
  const value = useContext(SessionContext);
  if (!value) {
    throw new Error("useSession must be used within a SessionProvider");
  }
  return value;
}

import { useQuery } from "@tanstack/react-query";
import { useSession } from "../../app/SessionProvider";
import type { AppError } from "../../domain/errors";
import { mapHttpError } from "../../transport/error-map";
import {
  fetchNativeAppointmentsBody,
  type NativeAppointmentItem,
  type NativeAppointmentProjection,
  type NativeLimitedAppointmentItem,
  readNativeAppointmentItem,
  readNativeAppointmentListItem,
} from "../../transport/native/appointment";
import { nativeTransportEnabled } from "../../transport/native/flag";
import { assertLegacyRoute } from "../../transport/native/legacy";

type LiveAppointment = NativeAppointmentItem | NativeLimitedAppointmentItem;

const unavailable = (): AppError => ({
  code: "UPSTREAM_UNAVAILABLE",
  retryable: true,
});

async function fetchProxyAppointmentsBody(
  signal: AbortSignal,
): Promise<unknown> {
  assertLegacyRoute();
  let response: Response;
  try {
    response = await fetch("/api/live/synthetic-appointments", {
      credentials: "same-origin",
      cache: "no-store",
      signal,
    });
  } catch {
    throw unavailable();
  }
  const body: unknown = await response.json().catch(() => null);
  if (response.status === 401)
    throw { code: "AUTH_EXPIRED", retryable: false } satisfies AppError;
  if (response.status === 403)
    throw { code: "FORBIDDEN", retryable: false } satisfies AppError;
  if (response.status === 404)
    throw { code: "UNSUPPORTED", retryable: false } satisfies AppError;
  if (!response.ok) throw mapHttpError(response.status, body);
  return body;
}

/**
 * Only native messages may mark the limited projection, with exactly the
 * projection and items fields. Legacy envelopes retain metadata tolerance.
 */
function parseLiveAppointments(
  body: unknown,
  native: boolean,
  projection?: NativeAppointmentProjection,
): LiveAppointment[] {
  if (
    !body ||
    typeof body !== "object" ||
    !("items" in body) ||
    !Array.isArray(body.items) ||
    body.items.length > 1000
  )
    throw unavailable();
  const marked = Object.hasOwn(body, "projection");
  if (projection) {
    if (
      !native ||
      !marked ||
      !("projection" in body) ||
      body.projection !== projection ||
      Object.keys(body).length !== 2 ||
      !Object.hasOwn(body, "items")
    )
      throw unavailable();
  } else if (
    marked &&
    (!native ||
      !("projection" in body) ||
      body.projection !== "reception_read_only" ||
      Object.keys(body).length !== 2 ||
      !Object.hasOwn(body, "items"))
  )
    throw unavailable();
  const seen = new Set<string>();
  const readItem =
    native && !projection
      ? readNativeAppointmentListItem
      : readNativeAppointmentItem;
  const rows = body.items.map((item: unknown) => {
    const row = readItem(item);
    const isLimited = "patient_number" in row;
    if (!projection && marked !== isLimited) throw unavailable();
    if (seen.has(row.appointment_id)) throw unavailable();
    seen.add(row.appointment_id);
    return row;
  });
  return rows;
}

async function fetchLiveAppointments(
  signal: AbortSignal,
  projection?: NativeAppointmentProjection,
): Promise<LiveAppointment[]> {
  const native = nativeTransportEnabled();
  if (projection && !native)
    throw { code: "UNSUPPORTED", retryable: false } satisfies AppError;
  const body = native
    ? await fetchNativeAppointmentsBody(signal, projection)
    : await fetchProxyAppointmentsBody(signal);
  return parseLiveAppointments(body, native, projection);
}

export function useLiveAppointments(projection?: NativeAppointmentProjection) {
  const { status, session, authGeneration } = useSession();
  return useQuery<LiveAppointment[], AppError>({
    queryKey: [
      "live-appointments",
      session?.mode,
      authGeneration,
      projection ?? "default",
    ],
    enabled:
      status === "authenticated" &&
      session?.mode === "live" &&
      (projection
        ? nativeTransportEnabled() &&
          session.user.roles.length === 1 &&
          session.user.roles[0] === "DOC"
        : session.user.roles.some((role) => role === "REC" || role === "DOC")),
    queryFn: ({ signal }) => fetchLiveAppointments(signal, projection),
    retry: false,
  });
}

import { useSyncExternalStore } from "react";
import type {
  AppointmentChangeIdentity,
  AppointmentChangeResult,
  AppointmentRescheduleInput,
} from "../../transport/native/reception-appointment-changes";

export type ChangeIntent =
  | { action: "cancel"; input: AppointmentChangeIdentity }
  | { action: "move"; input: AppointmentRescheduleInput };
type CheckInWrite = {
  kind: "checkIn";
  state: "sending" | "uncertain" | "confirmed";
  baseModified: string;
};
export type ChangeWrite = { kind: "change"; intent: ChangeIntent } & (
  | { state: "sending" | "uncertain" }
  | { state: "confirmed"; result: AppointmentChangeResult }
);
type Write = CheckInWrite | ChangeWrite;

// Shared only within the live browser session. Never store confirmation tokens.
const writes = new Map<string, Write>();
const listeners = new Set<() => void>();

export function receptionWriteKey(owner: string, appointmentId: string) {
  return JSON.stringify([owner, appointmentId]);
}

export function useReceptionWrite(key: string) {
  return useSyncExternalStore(subscribe, () => writes.get(key));
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function updateReceptionWrite(key: string, write?: Write) {
  if (write) writes.set(key, write);
  else writes.delete(key);
  for (const listener of listeners) listener();
}

export function beginReceptionWrite(key: string, write: Write) {
  if (writes.has(key)) return false;
  updateReceptionWrite(key, write);
  return true;
}

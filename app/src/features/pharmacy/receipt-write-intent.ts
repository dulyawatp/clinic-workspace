import type { SessionDTO } from "../../domain/session";

type ReceiptActor = readonly [origin: string, user: string, workspace: "PHA"];

export function receiptActor(session: SessionDTO | null): ReceiptActor | undefined {
  if (session?.mode !== "live" || !session.eligibleWorkspaces?.includes("PHA") ||
      !session.user.roles.includes("PHA")) return undefined;
  return [window.location.origin, session.user.id, "PHA"];
}

export async function receiptIntentHash(value: unknown) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(JSON.stringify(value)));
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export type { ReceiptActor };

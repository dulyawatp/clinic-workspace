import type { SessionDTO } from "../../domain/session";

type ReceiptActor = readonly [origin: string, user: string, workspace: "PHA"];
type DraftIdentity = { company: string; supplier: string; supplier_delivery_note: string };

function draftKey(parts: string[]) {
  return `clinic.receipt.draft.${guardHash(parts)}`;
}

function guardHash(parts: string[]) {
  let hash = 0xcbf29ce484222325n;
  for (const char of JSON.stringify(parts)) {
    hash = BigInt.asUintN(64, (hash ^ BigInt(char.codePointAt(0)!)) * 0x100000001b3n);
  }
  return hash.toString(16);
}

export function receiptPostGuardKey(name: string) {
  return `clinic.receipt.post.${guardHash([name.toUpperCase()])}`;
}

export function receiptDraftGuardKeys(delivery: DraftIdentity): [string, ...string[]] {
  const parts = [delivery.company, delivery.supplier, delivery.supplier_delivery_note];
  const canonical = draftKey(parts.map((part) => part.normalize("NFC").toUpperCase().normalize("NFC")));
  // Former algorithm uppercased each literal. Each component may have been
  // entered in a different Unicode form. Read at most 27 deployed aliases.
  const variants = (value: string) => [...new Set([value, value.normalize("NFC"), value.normalize("NFD")]
    .map((part) => part.toUpperCase()))];
  const aliases = new Set(variants(delivery.company).flatMap((company) =>
    variants(delivery.supplier).flatMap((supplier) => variants(delivery.supplier_delivery_note)
      .map((reference) => draftKey([company, supplier, reference])))));
  aliases.delete(canonical);
  return [canonical, ...aliases];
}

export function existingReceiptDraftGuard(keys: readonly string[]) {
  return keys.find((key) => localStorage.getItem(key) !== null);
}

export function ownsReceiptDraftGuard(keys: readonly string[], key: string, marker: string) {
  return localStorage.getItem(key) === marker && !existingReceiptDraftGuard(keys.filter((alias) => alias !== key));
}

export function clearOwnedReceiptDraftGuard(keys: readonly string[], key: string, marker: string) {
  if (!ownsReceiptDraftGuard(keys, key, marker)) return false;
  localStorage.removeItem(key);
  return existingReceiptDraftGuard(keys) === undefined;
}

export async function withReceiptDraftLock(canonical: string, allowAbsent: boolean,
  work: (locked: boolean) => Promise<void>): Promise<boolean> {
  const locks = navigator.locks;
  if (locks === undefined && allowAbsent) {
    await work(false);
    return true;
  }
  return locks.request(canonical, { mode: "exclusive", ifAvailable: true }, async (lock) => {
    if (!lock) return false;
    await work(true);
    return true;
  });
}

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

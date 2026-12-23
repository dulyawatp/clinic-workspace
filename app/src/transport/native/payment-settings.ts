import { z } from "zod";
import { FRAPPE_CSRF_HEADER, frappeRequest } from "./frappe";
import { nativeCsrfToken } from "./session";

const text = z.string().min(1);
const mode = z.enum(["Cash", "Credit Card"]);
const method = z.object({
  mode,
  type: z.enum(["Cash", "Bank"]),
  enabled: z.boolean(),
  modified: text,
  account: text.nullable(),
  accounts: z.array(text),
  parents: z.array(text),
  can_create: z.boolean(),
  can_write: z.boolean(),
}).refine(({ mode, type }) => type === (mode === "Cash" ? "Cash" : "Bank"));
const options = z.object({
  company: text,
  currency: text,
  methods: z.array(method).refine((rows) => new Set(rows.map((row) => row.mode)).size === rows.length),
});
const receipt = z.object({ company: text, mode, account: text, modified: text, created: z.boolean() });
const staleVersion = z.object({ code: z.literal("STALE_VERSION") });
const transferSetup = z.object({
  company: text,
  currency: z.literal("THB"),
  revision: text,
  default_destination: text.nullable(),
  groups: z.array(text),
  banks: z.array(text),
  ledgers: z.array(z.object({ name: text, parent: text })),
  destinations: z.array(z.object({ name: text, label: text, account: text, enabled: z.boolean() })),
  can_write: z.boolean(),
  can_create_bank: z.boolean(),
  can_create_ledger: z.boolean(),
  can_create_destination: z.boolean(),
  can_toggle_destination: z.boolean(),
});

export type TransferSetup = z.infer<typeof transferSetup>;
export type TransferSetupAction =
  | { action: "set_default"; destination: string }
  | { action: "create_bank"; bank_name: string }
  | { action: "create_ledger" | "create_group"; parent: string; account_name: string }
  | { action: "create_destination"; account: string; bank: string; account_name: string }
  | { action: "set_destination_enabled"; destination: string; enabled: boolean };
export type TransferSetupChange = { company: string; revision: string } & TransferSetupAction;
export type PaymentSettings = z.infer<typeof options>;
export type PaymentMethod = z.infer<typeof method>;
export type PaymentSettingsChange = {
  company: string;
  mode: PaymentMethod["mode"];
  modified: string;
} & ({ account: string } | { parent: string; account_name: string });

type Failure = "auth" | "forbidden" | "conflict" | "validation" | "unavailable";
type Result<T> = { ok: true; value: T } | { ok: false; reason: Failure };

async function request<T>(
  action: "options" | "save" | "transfer_setup" | "save_transfer_setup",
  body: object,
  schema: z.ZodType<T>,
): Promise<Result<T>> {
  const csrf = nativeCsrfToken();
  if (!csrf) return { ok: false, reason: "auth" };
  try {
    const response = await frappeRequest(`clinic_ui.api.payment_settings.${action}`, {
      method: "POST",
      headers: { "content-type": "application/json", [FRAPPE_CSRF_HEADER]: csrf },
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      if (response.status === 409) {
        const result: unknown = await response.json();
        return {
          ok: false,
          reason: staleVersion.safeParse(result).success ||
            z.object({ message: staleVersion }).safeParse(result).success ? "conflict" : "unavailable",
        };
      }
      const reason = response.status === 401 ? "auth"
        : response.status === 403 ? "forbidden"
        : response.status === 400 || response.status === 417 || response.status === 422 ? "validation"
        : "unavailable";
      return { ok: false, reason };
    }
    const parsed = z.object({ message: schema }).safeParse(await response.json());
    if (parsed.success) return { ok: true, value: parsed.data.message };
  } catch {
    // A failed or unreadable response must not replay a write.
  }
  return { ok: false, reason: "unavailable" };
}

export function loadPaymentSettings() {
  return request("options", {}, options);
}

export function savePaymentSettings(change: PaymentSettingsChange) {
  return request("save", change, receipt.refine((saved) =>
    saved.company === change.company && saved.mode === change.mode &&
    ("account" in change ? !saved.created && saved.account === change.account : saved.created)));
}

export function loadTransferSetup() {
  return request("transfer_setup", {}, transferSetup);
}

export function saveTransferSetup(change: TransferSetupChange) {
  return request("save_transfer_setup", change, transferSetup.refine((fresh) => {
    if (fresh.company !== change.company) return false;
    if (change.action === "set_default") return fresh.default_destination === change.destination;
    if (change.action === "set_destination_enabled") {
      return fresh.destinations.some((row) => row.name === change.destination && row.enabled === change.enabled);
    }
    return true;
  }));
}

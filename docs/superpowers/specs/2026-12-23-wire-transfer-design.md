# Manual bank-transfer receipts for clinic visits

Cashiers verify a deposit in the clinic's bank before confirming one full payment against one submitted customer invoice. The transfer goes directly to the selected clinic bank ledger, not a clearing ledger. No external bank API, automatic verification, money movement, new DocType, Core patch, custom lock, SQL or permission bypass.

## Approaches

Use ERPNext `Wire Transfer` (UI: เงินโอน / Bank Transfer). The native mode permits one default per company, not one row per bank. Keep that default and resolve the actual destination through a company Bank Account. A single clearing account loses the actual destination and adds reconciliation. Creating a different payment method per bank fragments reporting. Neither is wanted.

## Roles and configuration

- `Clinic Accounting Setup` is an optional, separately assignable supplement. It does not grant a workspace and is not bundled with ADM. Provision the role definition and verified permission mappings on each deployment, never copy site users or user grants. See [site role portability](2026-12-23-site-role-portability-design.md).
- Only the ADM workspace may administer transfer destinations, subject to native rights. Do not remove existing Cash/Card capabilities or grant new roles implicitly. Manager gets aggregate transfer reports only.
- Provide Clinic UI setup for native Bank, Account, Bank Account and the default mode binding. Use a dedicated receiving group of THB Asset/Bank ledgers; the default's parent anchors eligible sibling ledgers. Never infer eligibility from Bank type alone. Exclude the card ledger, group, disabled, frozen, cross-company, non-THB, personal and ambiguous mappings. One active company Bank Account per destination ledger. Do not silently use another destination.
- Cashier sees only permitted destination choices for the authorized visit/company, using non-sensitive distinct display labels. Do not expose account numbers or list all ledgers. If setup or rights are missing, show transfer unavailable independently of Cash/Card. No automatic UAT account creation or grants.

## Collection and reporting

- Require destination, transaction reference (trimmed, 1–140 characters) and valid transfer date no later than site today. Posting date remains site today. Show the destination, reference, transfer date and full amount before explicit confirmation. A change of invoice or mode clears transfer data. A slip is not proof of cleared funds.
- Extend only the native visit settlement path. Recheck eligibility and destination revision in the posting transaction, not just the read-only review connection. Derive `paid_to` and `bank_account` on the server. Use native insert/submit and verify payment, invoice, destination, reference and dates before commit. Reject stale choices. No retry on uncertain results; reconcile first. Check the bank reference manually across invoices; same-invoice protection is not global reference uniqueness.
- After verified receipt, print and optionally attach a private slip or photo using existing actions. Attachment failure must never trigger another payment.
- Publish account totals/counts by day, using the posted destination, not today's default. Reconcile against the transfer channel. Manager sees only totals and non-sensitive bank labels, never individual receipts, customer identifiers, references or bank numbers. Preserve old summaries; distinguish unavailable detail from zero.
- Preserve Thai/English desktop and mobile workflows. No physical printer testing.

## UAT boundary

Only clinic-18093-uat.local, synthetic accounts and visits, not the reserved 25 December race visits. No real bank information. Read-only preflight found no Bank or company Bank Account and no open submitted customer invoice. Current ADM lacks Account, Bank Account and mode rights; Owner lacks Bank Account rights; CAS lacks bank master access. Verify the narrowest native configuration and obtain separate approval for any rights change. No shared-SIT, supplier or legacy payment expansion.

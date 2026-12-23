# Manual bank transfer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Collect one manually verified transfer into an authorized clinic bank account and reconcile the resulting account-level aggregates.

**Architecture:** Preserve one native Wire Transfer default per company. Use native Bank Account links to select an eligible receiving ledger, and the existing visit settlement, receipt, evidence and append-only publication paths.

**Tech Stack:** Frappe 16, ERPNext, Python, React, TypeScript, pytest and Vitest.

**Spec:** [Approved workflow and proposed implementation boundaries](../specs/2026-12-23-wire-transfer-design.md)

## Global Constraints

No bank integration, clearing fallback, automatic grants, custom locks, SQL, Core changes, or new DocTypes. Existing Cash/Card, supplier and shared-SIT behavior must remain intact. Thai/English at 390×844 and 1440×1000. Use Impeccable for UI. Parent owns integration checks and all UAT operations.

Paths below use `P=frappe-apps/clinic_ui/clinic_ui`, `T=frappe-apps/clinic_ui/tests/unit`, `A=app/src`. Run backend tests from root with `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q`; run frontend tests from `app` with `npm test --`. Commit only named task files after passing focused tests and independent review.

## Review Focus

- Missing bank setup or permissions never disables Cash/Card (1, 3).
- Default changed or destination disabled after selection must not redirect money (1, 2).
- Missing, whitespace or future-dated references must not post (2, 3).
- Lost responses or failed evidence must not cause repeat collection (2, 3).
- Changed defaults and pre-transfer summaries must not misattribute historical amounts (4).

---

### Task 0: Cross-site role prerequisites

**Files:** `deploy/clinic-site-template/{manifest.json,validate_manifest.py,test_validate_manifest.py,README.md}`, new `deploy/clinic-site-template/{provision_clinic_roles,test_provision_clinic_roles}.py`, `P/core/owner_clinic_role_assignment.py`, `T/test_owner_clinic_role_assignment.py`, `A/features/owner-staff/{GenericStaffRoleEditor,StaffRoleEditor.test}.tsx`, `A/transport/native/owner-staff.ts`, `A/i18n/catalog/{th,en}.json`.

**Interfaces:** [Role portability design](../specs/2026-12-23-site-role-portability-design.md); `ACCOUNTING_SETUP` is a selectable supplement, never a workspace. Expose a site-targeted check and explicit apply step for fresh installs and upgrades.

- [ ] Test missing roles, excess rights, classification mismatch, owner-only and level-2 rows, stale catalog pins, preservation of standard grants, second-run idempotence, and no staff membership changes.
- [ ] Run site-template, owner-assignment and staff-editor focused tests. Verify new tests fail before implementation.
- [ ] Reuse reviewed native provisioners, verify app-managed roles after migration, and reconcile explicit workspace and permission mappings. Resolve the legacy-role policy before enabling deployment. Add optional, audited accounting supplement assignment/removal without bundling other privileges.
- [ ] Repeat focused tests and inspect the read-only UAT comparison. Verify no new permissions applied during checks. Commit `feat(deploy): reconcile clinic role definitions across sites`.

### Task 1: Native destination configuration

**Files:** `P/{api,endpoints,runtime}/payment_settings.py`, new `P/runtime/transfer_destinations.py`, `T/test_payment_settings_{runtime,endpoints}.py`, `T/test_whitelist_surface.py`, `A/features/admin/{AdminSettingsPage,PaymentAccountSettings,PaymentAccountSettings.test}.tsx`, `A/transport/native/payment-settings.ts`, `A/i18n/catalog/{th,en}.json`.

**Interfaces:** ADM-only `payment_settings.transfer_setup` and `save_transfer_setup` for permission-scoped configuration; separate CAS `payment_settings.transfer_options({invoice}) → {today, destinations:[{name,label,revision}]}`. Server resolver `resolve_destination(gateway, company, name, revision)` returns a verified native Bank Account and linked ledger for posting.

- [ ] Add failing settings tests for two eligible destinations and one default, insufficient rights, missing default, duplicate links, card clearing, foreign/frozen accounts and stale saves. Ensure MGR cannot invoke transfer setup. Test no account numbers in CAS responses.
- [ ] Run `test_payment_settings_runtime.py`, `test_payment_settings_endpoints.py`, `test_whitelist_surface.py` and `PaymentAccountSettings.test.tsx`; confirm new cases fail.
- [ ] Add native permission-checked setup, explicit selection and readback. Separate setup from existing Cash/Card loading. Use existing scoped POST, epoch and CSRF checks. Recheck invoice access on the options endpoint.
- [ ] Repeat focused suites; expect green. Verify keyboard selection and permission messages. Commit `feat(adm): configure native transfer destinations`.

### Task 2: Visit settlement and receipt

**Files:** `P/core/finance_contract.py`, `P/endpoints/{finance_write,payment_receipt}.py`, `P/runtime/{visit_settlement,frappe_gateway}.py`, `T/test_{finance_contract,endpoints_finance_write,visit_settlement,payment_receipt,payment_evidence}.py`.

**Interfaces:** Visit-only `receive_payment` accepts existing full allocation plus `mode_of_payment:"Wire Transfer"`, `destination`, `destination_revision`, `reference_no`, `reference_date` (YYYY-MM-DD). Success retains `{status:"received", payment, invoice, outstanding:0}`. No client ledger, posting date or party.

- [ ] Write tests for the chosen non-default ledger, mode restriction, missing/invalid dates and references, tampered inputs, stale bank, repeated invoice, mismatched readback and rollback. Verify legacy paths still refuse transfer.
- [ ] Run the five named backend suites; confirm new transfer tests fail.
- [ ] Implement `validate_visit_payment(body)` and use Task 1 resolver in `_receive_visit_payment` after native invoice locking, outside the separate review connection. Recheck native documents in the write transaction. Pass verified bank link and ledger to `create_native_payment_entry`; verify submitted values, amount and zero due before commit. Extend the narrow receipt only.
- [ ] Repeat focused suites; expect green including uncertain-result and private evidence regression tests. Commit `feat(cashier): post verified visit transfers directly to bank`.

### Task 3: Cashier interface

**Files:** `A/features/finance/{NativeCashierPaymentPage,NativeCashierPaymentPage.test}.tsx`, `A/transport/native/{finance-write,finance-write.test,payment-receipt,payment-receipt.test}.ts`, `A/i18n/catalog/{th,en}.json`.

**Interfaces:** Task 1 choices and Task 2 exact payload. Existing `PaymentEvidence` remains post-receipt only.

- [ ] Add failing tests for explicit account choice, date and reference, field reset, stale response, no silent Cash fallback, double submit and receipt/evidence failure.
- [ ] Run the three named frontend suites plus `ScopedPaymentReceipt.test.tsx` and `PaymentEvidence.test.tsx`; confirm transfer cases fail.
- [ ] Add the bilingual Bank Transfer option, manual verification instructions, accessible account selector, date and reference. Serialize only the selected mode's fields; verify returned payment against the reviewed bank and reference before showing receipt actions.
- [ ] Repeat suites; expect green. Check both languages and viewport sizes. Commit `feat(cashier): confirm manual transfers and retain optional evidence`.

### Task 4: Manager aggregates

**Files:** `P/runtime/{manager_finance,finance_publication}.py`, `T/test_{manager_finance,finance_publication}.py`, `A/transport/native/manager-finance.ts`, `A/features/management/{NativeManagerFinance,NativeManagerFinance.test}.tsx`, `A/i18n/catalog/{th,en}.json`.

**Interfaces:** Extend daily and total projections with `transfer_accounts: [{label,count,amount}] | null`. Null means no reliable breakdown, not zero. Preserve existing `channels`.

- [ ] Add tests for two accounts, changed default, duplicate labels, missing detail, invalid sums, old publications, and no transaction identifiers or sensitive fields.
- [ ] Run both backend suites and `NativeManagerFinance.test.tsx`; confirm new cases fail.
- [ ] Aggregate submitted customer receipts by verified posted destination; use safe distinct labels, reject unreconciled projections, support historic buckets without rewriting them. Translate Wire Transfer and show account drill-down.
- [ ] Repeat tests; expect green. Commit `feat(manager): report aggregate receipts by transfer destination`.

### Task 5: Release and integration

- [ ] Review final diff and run all backend unit/provisioning tests, frontend tests, typecheck and native build. Push only the feature branch after passing.
- [ ] Verify approved native grants and synthetic provisioning first. Back up accepted init-enabled UAT using fresh receipts before deployment or business writes. Preserve init, private HTTPS, CA, renderer and favicon.
- [ ] Through staff UI, verify two synthetic receiving destinations with separate new invoices, one with optional evidence and one without. Compare submitted Payment Entries, GL, Payment Ledger, invoice balance, private File scope and Manager totals. Check no duplicate collection or extra stock movement. Stop on uncertainty; no replay or real transfers.

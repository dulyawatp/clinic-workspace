# Clinic Pharmacy Procure-to-Pay Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans for the implementation stages. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Enable Clinic React PO and receiving for the agreed roles, then let Pharmacy record supplier invoices and payments against those invoices without sending money.

**Architecture:** Reuse the Clinic purchase/stock surfaces and native ERPNext documents. Use Frappe's standard document permissions as authoritative, and add the linked supplier accounting path in React without a new permission layer.

**Tech stack:** Existing Clinic React/TypeScript and Frappe/ERPNext Python; verify against the pinned ERPNext 16.52.1 candidate.

**Spec:** [`2026-12-07-clinic-pharmacy-procure-to-pay-design.md`](../specs/2026-12-07-clinic-pharmacy-procure-to-pay-design.md)

## Global constraints

- Manager and Pharmacy operate through Clinic React, not Desk. Draft editing in Clinic follows native authority; do not add a post-submit editor. Manager's existing native authority stays unchanged; accept standard ERPNext post-submit field rules.
- No bank initiation, general Accounts role, Customer collection in the Pharmacy UI, standalone payment, advance, override of native permissions, or direct SQL writes for business effects. Payment Entry native permissions are DocType-level; do not claim that the Pharmacy UI restricts other native routes.
- Ship standard native permissions in Clinic Pharmacy provisioning by default. Do not change the generic ERPNext Stock Manager role. Runtime changes are allowed only on the isolated test site and the already named synthetic Pharmacy, not on live production. No real payment, repeated write, Git staging, or intermediate UAT. Preserve U1, the Desk PO, the pending Reception operation, and the separate repeat-delivery flow.

## Review focus

- Clinic does not offer editing a submitted PO; Frappe retains its standard field behavior. Manager's permissions remain unchanged.
- A child row from a different receipt, duplicate billed quantity, wrong warehouse or ambiguous lot must not become a valid native purchase effect.
- The React supplier action always targets the selected eligible Purchase Invoice and references; a native permission refusal must never become a successful Clinic result. Keep the Cashier path separate.
- Concurrent invoice allocations must be decided against the current native outstanding inside the write transaction.
- Uncertain submission cannot create or post a second document; a refreshed amount comes from native readback, not from UI subtraction.

## Task 1: Configure and verify native authority

**Native configuration:** Ship the dedicated native `Clinic Pharmacy Purchasing` role and the standard `Clinic Pharmacy` Role Profile in the site template. Select that profile when onboarding new Clinic Pharmacy accounts. Add only `Read`, `Create`, `Write`, `Submit` for `Purchase Order`, `Purchase Invoice`, `Payment Entry`; preserve existing Batch/receipt/stock permissions. No new cancel/delete/amend. The manifest documents the default; `provision_pharmacy_purchasing.py --site EXACT_SITE --apply` installs it. Neither changes existing User records.

- [ ] Exercise the default template from empty and preexisting native permission overlays. Assert exact role actions, preserve all unrelated rows, and refuse incompatible rows. Verify the default is consumed by a documented executable provisioning command rather than existing only in JSON.
- [ ] Verify the role is exclusive to the named user, take an isolated backup, and use the standard Frappe DocPerm configuration. Compare effective actions for named actors after applying; preserve all other native rows, compare protected counts and stop on unexpected privilege changes.
- [ ] Independently read back native grants and existing records. Do not test access by creating or changing a PO, accounting document or bank record outside the consolidated React run.

## Task 2: Add a native permission read to the React transport

**Files:** `app/src/transport/native/purchase-permission.ts` and `purchase-permission.test.ts`.

**Interface:** `readPurchasePermission(doctype: PurchasePermissionDocType, action: PurchasePermissionAction, docname?: string, signal?: AbortSignal): Promise<boolean>`. Doctypes are Purchase Order, Purchase Receipt, Stock Entry, Purchase Invoice, and Payment Entry. Actions are `read`, `create`, `write`, and `submit`.

- [ ] Write RED tests for canonical `frappe.client.has_permission` parameters (empty name for a DocType check), native allow and deny, invalid payload, and stale Clinic request context. Prove the requests do not mutate or supply role names.
- [ ] Implement using existing `frappeRequest` and `captureClinicRequestContext`. Use native `message.has_permission === true`; no local role inference or repeated calls. Keep the first slice free of UI/router and backend edits.
- [ ] Run only `pnpm --dir app exec vitest run src/transport/native/purchase-permission.test.ts`. Reconcile receipt and diff; UI will call the helper only for actions it offers.

## Task 3: Wire the React PO, partial receipt and transfer stages

**Files:** `frappe-apps/clinic_ui/clinic_ui/{api,endpoints}/purchase_write.py`, `endpoints/session.py`, and the existing stock write path. Frontend: `app/src/transport/native/purchase-write.ts`, `app/src/features/pharmacy/{PharmacyPurchasingPage,PharmacyReceivePage,purchase-write,stock-write}.tsx`; reuse the existing stock transport. Tests: `test_endpoints_purchase_write.py`, `test_endpoints_stock_write.py`, `test_endpoints_session.py`, existing purchase/stock transport and form tests.

- [ ] Pin RED coverage for enrolled Manager/Pharmacy actions authorized natively, native denial, saving an exact readable/writable draft by document/version, no submit during draft save, and no submitted editor in Clinic. In the browser component tests confirm the submit/edit affordances follow native responses.
- [ ] Add the explicit draft edit to the existing create/submit forms; preserve the create contract, CSRF/session handling, and native purchase write fence. Reuse PO receipt and stock transfer paths for exact PO line / quantity / warehouse / batch / expiry. Test no product change to repeat-delivery, no closure/reorder write, and native PO remaining quantity.
- [ ] Verify the enrolled backend route before advertising a capability. The legacy purchase/stock write configuration accepts only the exact SIT site. Publish the enrolled draft/PO actions and transfer separately behind their native readiness checks; receipt and supplier posting stay off until proven. Do not switch the old site flag, skip a legacy fence, or point at Desk to make a production workflow appear available.
- [ ] Keep the SIT fence, acknowledgement, and one-per-kind synthetic budget on their original routes. For enrolled editing/submitting, use a separate action on the **same named native draft**: read a permission-filtered snapshot, lock and compare its native version at mutation, patch only explicitly identified child rows, and save or submit through its controller. Existing named-document state protects against a second submission; an ambiguous write still requires read-only reconciliation.
- [ ] Enrolled receipt stays Pharmacy-only. Use the native mapper restricted to one exact PO child name (never first match by SKU). The preview displays the mapped quantity, UOM and warehouse; it does not calculate remaining stock or write a document. Before offering draft save, verify the native `frappe.client.save` contract with a synthetic partial receipt: preserve the PO and child links and send only the reviewed quantity, warehouse and Batch changes. Read back the named draft and verify no stock posting. For later submit, preserve the reviewed draft/version and let the native controller validate the remaining PO quantity and Batch, create its bundle, and post stock. Do not turn on the shared receive capability or enable the Repeat Delivery lot-PO flag. Validate competing native receipt writers before advertising receipt posting.
- [ ] Bench draft proof: use a submitted synthetic PO with two rows for the same SKU. Map the second row and save only 4 of its 10 units. Verify the exact PO child, Batch, warehouse, quantity and native totals with a fresh GET; verify unchanged PO progress, Bin/Batch balances and no new bundle, Stock Ledger, GL or Payment Ledger. Leave the proof draft unsubmitted. Before mounting save in Clinic, also prove that an uncertain result cannot be blindly resent by returning to the same PO line and creating a fresh mapper handle.
- [ ] Run focused Python purchase/stock/session tests and only changed React purchase/stock tests. Reconcile exact diff and receipts before connecting supplier accounting.

## Task 4: Add the linked supplier invoice and payment recording path

**Interfaces to freeze after Task 2 review:** separate linked supplier document facts, record invoice from a submitted receipt, and record payment against one submitted invoice; keep the new React transport separate from `finance_write.py` and the Cashier UI. Take identifiers/amount/date/method/reference in the React flow, not caller-selected payment direction, generic party type or arbitrary ledger account.

**Direct native transport first:** `app/src/transport/native/native-procurement-mapping.ts` maps an exact PO item, submitted receipt, or submitted supplier invoice through the corresponding whitelisted ERPNext mapper. These calls return unsaved drafts, not posted documents. Once verified, use native Frappe draft save and submit for those specific documents: the Clinic client sends the reviewed fields and renders native results, without recreating calculation, stock, ledger, or payment validation. Keep unsupported or unverified posting paths disabled.

**Source-review gate:** Native mapping plus one standard submit per new document is the smallest candidate. The pinned source shows a reread of outstanding but not serialized payment validation, and the invoice controller does not pair the receipt-line ID with its parent receipt in that check. The Clinic must preserve that pair from the mapper. Before exposing writes, prove the required conflicting-write cases against the exact release, and validate the configured funding account and staff's linked native permissions. Do not substitute a blind retry, add a permissions framework, or certify race safety from source review alone.

- [ ] Pin RED coverage for partial and full payments, invalid document links and parent/child mismatches, wrong company/Supplier/currency, already billed receipts as reported by native ERPNext, drafts, zero/excess payment and a balance changed concurrently. Do not add a Clinic-only billed-quantity rule. Verify uncertain-success handling holds the dispatch and never repeats it.
- [ ] Use the installed ERPNext receipt-to-invoice mapper for remaining line quantities (Purchase Receipt controller `make_purchase_invoice`, around line 1551). Assemble a native supplier `Pay` entry with one distinct Purchase Invoice, approved funding account, and native submit. Scope the first pass to invoices without mandatory per-payment-term allocation; explicitly refuse the others rather than clearing their terms to make a post succeed.
- [ ] Reread balance before posting and check native allocation and the resulting outstanding. Evaluate conflicting attempts using the native transaction semantics; do not add separate accounting/locking logic if the native controller already provides it. If race behavior cannot be verified, report that limitation and do not certify it. This records an external payment; it never creates a bank request.
- [ ] Add targeted transport and Pharmacy UI tests for normal partial/full payment, field validation, server refusal/uncertainty, and refreshed outstanding. Reuse existing Cashier regressions only where the same code or policy was touched.

## Task 5: Verify and prepare the isolated acceptance run

- [ ] Establish the valid sequential cases before spending a concurrency pass. With test allowances and overrides off, verify native receipt quantity against the exact PO item, supplier allocation against current invoice outstanding, and native billed amount against the exact receipt item. In the pinned ERPNext source, normal Purchase Invoice validation checks **amount** against the receipt detail (`purchase_invoice.py:303–304`, `accounts_controller.py:2409–2448`). Verify mapped quantities and exact links as readback facts, not as a separate Clinic accounting rule or claim about native quantity limits. Do not use `update_stock` on the linked invoice control.
- [ ] Before enabling quantity or balance mutations, use a disposable exact-version bench with fresh synthetic data and no published ingress. Confirm the effective session settings on both native writer connections. Run each conflict with two authenticated transactions and verify overlap at native validation; a test rollback cannot prove the commit behavior. Cover existing-draft vs existing-draft and new vs existing-draft in both arrival orders for each of receipt, invoice and payment (12 cases). Use Clinic/native when that Clinic route exists, otherwise native/native; do not add a route solely for the test. Use distinct valid external references so unrelated uniqueness and new-document naming locks do not mask the conflict.
- [ ] Verify one accepted and one rejected in each oversubscription case at the configured native limits: receipt quantity, receipt-linked billed amount, and invoice outstanding. Design the billed-amount fixture so the supporting PO does not mask the receipt check. The rejection must be the relevant native invariant or a rolled-back transaction conflict, not a permission, naming or unrelated validation failure. Read back native links, totals and ledger effects from a fresh transaction after both writers finish; verify absence of loser effects and normal sequential partial/full cases. Lack of proven overlap is inconclusive. If the native mixed-writer path does not pass, keep that posting capability off; seek a native fix, not a Clinic-only lock or a change to the existing site's isolation.
- [ ] Reconcile all changed source and test receipts; run affected checks at the settled state. Verify pinned native policy tests separately from UI tests so a hidden button cannot make a failing authorization check pass.
- [ ] When the exact isolated release is approved, verify positive and negative native actions for the named roles and open only `127.0.0.1:18093`. Exercise one attributable React chain with fresh synthetic records: Manager PO action sample, Pharmacy PO and partial receipt/batch transfer, supplier invoice, recorded partial then full settlement, and native links/outstanding/readback. Keep the previous Desk PO out of acceptance. Report the independent Reception blocker instead of replaying it.

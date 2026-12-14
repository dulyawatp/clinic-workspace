# Cashier: invoice from appointment

**Status:** design approved. No rollout or site data changes authorized by this document.

## 2026-12-13 — issue confirmation and current reads

The server must resolve the prior review from private evidence, not browser-supplied clinical identifiers, amounts or accounts. Only the company-shared `authorized_reprojection` event currently binds to the exact submitted Encounter. Match its fingerprint under the active Cashier and verify the initial review responds to that visit before taking any lock. A rejected confirmation never falls back to generic invoice entry.

Take current locking reads in deterministic order before performing a fresh review or preparing the document. A lock timeout, missing record, changed revision, partial billing or changed total ends the attempt. The caller must propagate failure and roll back the entire transaction; the adapter never commits and does not own lock release. On success, the named invoice must pass both the insert and submit checks on the same object in that transaction. The transient draft is not a user-selectable stopping point.

**Release limits:** A lock on each known key does not exclude newly added records. The fresh native review must check complete membership and competing invoices using current reads, not the initial consistent-read snapshot. Both normal controller actions and other supported writers need compatible exclusion. A transaction token supplied by a test double does not establish that the native session stayed in one transaction. Prove these properties and safe recovery on the installed system before enabling grants or posting.

## 2026-12-12 amendment — shared queue and Cashier attribution

The approved entry point is now the company handoff queue. The original direct clinical lookup below is not an authorization path. Both Cashiers may see the four-row snapshot, but neither may browse the underlying clinical documents. The snapshot is provenance, not a price, a debt or proof of current eligibility.

The user selected the **actual signed-in Cashier**, not a delegated service account, as the native author. After ERPNext confirms a submitted invoice, open its exact payment review directly. Do not open a general results list or select a similar number. Re-read the submitted, non-return invoice and current positive balance under the active session. Require separate confirmation for one full Customer Receive. An uncertain outcome must lead to reconciliation, not replay. A stale, inaccessible or already paid invoice must never trigger a substitute selection or automatic payment.

The user approved narrowly constrained financial rights and server-side guards, superseding the earlier no-ACL-change constraint only for this flow. Granting an unrestricted accounting role, adding clinical access, broad ledger access, or changing the Pharmacy supplier flow is out of scope. Keep existing role assignments intact. Do not activate a write permission before demonstrating containment on the installed stack.

Release checks:

1. Require current native rights and a server-only, request- and transaction-bound authorization for the reviewed document and actor. A client flag, browser navigation state or existing share is not authorization. Enforce at document lifecycle boundaries, not just in the Clinic route. Verify direct native writes, imports, stale sessions and supplier payments cannot use the new grant. Reconcile Owner role qualification and finance hook pins with the reviewed policy.
2. Bind pricing to the same company, customer and source references. Recheck source revisions and eligibility, using only purpose-limited billing data. No patient-wide picker or broad clinical read. Reject unsupported, ambiguous or unpriced rows. Prove the preview cannot write prices or create drafts; do not calculate the total in Clinic.
3. Prevent concurrent billing across entry points for the exact consultation and each linked Service Request. Verify current state after locking, rollback on failure and safe lost-response recovery. Handoff publication idempotency is not an invoice lock.
4. Test on `18093` only. Reconcile one synthetic invoice and separately confirmed receipt against native allocations, outstanding, ledgers and original clinical records. No real transfers or production rollout.

## Decision and scope

Add **ออกบิลจากนัด** to the live **รอเรียกเก็บ** Cashier queue. Clinic selects one visit, shows a server-built review and confirms issue; Frappe and ERPNext own document permissions, healthcare service mapping, pricing, invoice validation, posting, and outstanding balance. Doctor remains read-only for charges. Payment is a separate, explicit action on the issued invoice through the existing Cashier payment surface.

The queue was chosen over starting from Reception Checkout because Cashier owns this work. The generic invoice form remains unchanged: entering a customer and item manually does not prove that a visit or Lab order was billed. Do not mount the old patient-wide picker or move invoice authority to Doctor Visit Charges.

First scope: the approved synthetic outpatient chain on `18093`, with a B2C patient/customer and company already linked natively. No cross-visit bundle, arbitrary price/discount/quantity entry, automatic payment, new role or ACL, accounting formula, or change to Owner User Management, Pharmacy, Reception Checkout, or the separate registration switch. Unsupported billing branches stay unavailable, not coerced into the simple case.

## Cashier flow

```text
รอเรียกเก็บ → [นัดเดียว] → ออกบิลจากนัด
  ตรวจทานยอดจากระบบ: ค่าตรวจแพทย์ | ค่าตรวจ Lab | ยอดรวมและสกุลเงิน
  ยืนยันออกใบแจ้งหนี้ → เปิดใบแจ้งหนี้ → รับชำระเงิน (แยกขั้น)
```

- Add a compact appointment card in live `CAS-01` below the current Billing card; show the review inline for one selected appointment. Keep the links to outstanding invoices and payments and leave the generic invoice form unchanged. Show only the minimum identifying visit information available to the signed-in Cashier. Do not show notes, diagnoses, or attachments. Use the existing review and shared control patterns, with Thai and English copy.
- Only offer review for a readable visit ready for billing with at least one eligible source line. A status such as `Closed` alone is insufficient: the current site can enter that status on draft Encounter creation. Show what will be billed, separating consultation and Lab when both exist, from one native invoice review. Do not allow editing the server-derived lines or totals. Missing or ambiguous data leads to an unavailable state, not a best guess. Move keyboard focus to the review heading, and back to the initiating row when dismissed; keep patient names and lab details out of URLs.
- Confirm is explicit and single-flight. If eligibility, links, or prices changed, require a fresh review. If the result is uncertain, do not submit again; offer **ตรวจสอบสถานะ**, a permission-checked read of the exact attempt/document. Reloading the page must not turn an unresolved attempt into a fresh write. On confirmed issue, reuse the existing posted-invoice detail for that exact invoice. The existing payment search can help locate it, but Cashier still selects the invoice and confirms payment separately.

## Native boundary

- Resolve the exact appointment, completed Encounter, Patient, linked Customer, and Company server-side. Require the existing Cashier workspace/session/capability and the necessary native permissions on both review and confirmation. Do not ask the browser to supply the Customer, billing items, taxes, totals, price, or native line references.
- Treat Marley's native billable-service list as a **patient-wide candidate set**, not as proof of visit ownership. Intersect its consultation row with the exact `Patient Appointment`. For Lab, require a unique submitted Encounter linked by `Patient Encounter.appointment`, the exact Lab Prescription `service_request`, and the submitted request's matching `source_doc = "Patient Encounter"` and `order_group = Encounter.name`. Verify Patient/Company and template consistency. Never infer ownership from patient, item code, or date alone. Preserve native `reference_dt` and `reference_dn` on each Sales Invoice Item; exclude nonbillable, unissued, cancelled, fully billed, or other-visit rows. Do not silently omit ambiguous in-scope candidates.
- Build an unposted review using existing native healthcare invoice mapping and ERPNext accounting validation under the acting Cashier's authority. The existing generic Clinic endpoint named `save_invoice_draft` is a preview, not a persisted native draft. At confirmation, re-resolve scope, eligibility and the reviewed document using the same native rules. Let Frappe insert/submit the invoice through the standard lifecycle; do not write ledgers, appointment invoicing flags, or Service Request billing counters from Clinic. Never write as Administrator, set `ignore_permissions`, or bypass native validation. The invoice is not posted just by opening review.
- Do not enable the operation if submitting the invoice would auto-create an internal `Lab Test`, or if supported deployment cannot prove safe handling of repeated and concurrent submissions. One click control, an initial native remaining-quantity filter, or an isolated Clinic lock does not prove protection against a competing native writer. Do not add an accounting hook or claim native guarantees absent from the pinned release. Leave submit unavailable and report the blocker if the native lifecycle cannot support the guarantee. No external Lab dispatch is part of this flow.

**Open posting gate:** the pinned Marley source checks whether the Service Request is already `Invoiced`, then updates `qty_invoiced` via read–modify–write. This is evidence of the sequential checks, not proof that two writers cannot both pass. The native path for both the appointment and Lab sources must meet the competing-writer test before any posting capability is exposed. If only the read and review path is ready, it can be tested with submit visibly unavailable; there is no manual posting workaround for UAT acceptance.

## Verification and rollout

1. **Eligibility and permissions:** wrong workspace, unreadable visit, mismatched Patient/Company, unfinished Encounter, broken provenance, sibling appointment for the same patient, unissued/nonbillable/cancelled/fully billed order, forged review, and stale price. The browser neither exposes other-visit sources nor accepts finance fields. Check no writes on review, denial, or stale confirmation.
2. **Native integrity:** check the draft review and submitted invoice agree on native references, prices, quantities, currency, taxes and totals; check invoice status and outstanding, native billing status or remaining quantity, and native ledger effects. Test an already-billed order, two competing confirmations, a competing native writer, and a lost response. No duplicate invoice, charge, ledger effect, or payment. Prove a reliable readback before enabling posting; document a `blocked` result if it cannot be proved.
3. **`18093` Clinic UAT:** ordinary Doctor and Cashier in the same browser session; use realistic synthetic billable Lab services with different native prices, the unbilled comparison item, and a sibling visit for the same Patient. Test visit-scoped issue from the queue, consult and Lab as separate lines, then separate payment and native outstanding readback. Confirm no internal Lab Test, outbound dispatch, or unrelated changes. A manual invoice, Desk, direct API, or fixture test does not count as a Clinic UI pass. Preserve the existing draft until fixtures and execution are approved; do not touch production or pilot.

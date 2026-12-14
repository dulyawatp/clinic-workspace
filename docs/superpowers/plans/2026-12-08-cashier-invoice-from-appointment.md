# Cashier Invoice from Appointment Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let ordinary Cashiers select a billing-ready appointment and review its exact native charges in Clinic, with invoice submission unavailable until native duplicate-billing safety is proven.

**Architecture:** A narrowly scoped Clinic server adapter on Frappe binds native healthcare candidates to one appointment; ERPNext prices an in-memory Sales Invoice. The live Cashier queue shows that projection. Posting is a separate gated follow-up, not an implicit side effect of opening or reviewing a visit.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley 16.6.1 (`dda107b…`), Clinic Python endpoints and React/TypeScript, pytest and Vitest.

**Spec:** [Cashier: invoice from appointment](../specs/2026-12-08-cashier-invoice-from-appointment-design.md)

## Global Constraints

- Live `CAS-01` only. Keep generic invoice, payment, Doctor, Reception Checkout, Pharmacy, Owner, and fixture workflows unchanged.
- Native permission and exact site/workspace/session/epoch authority; no role/ACL changes, permission bypass, accounting hooks, or client pricing logic.
- No persisted accounting draft, invoice, payment, or outbound side effect during queue/review. No external Lab dispatch or internal `Lab Test`. No fallbacks to Desk, patient-wide billing, or generic item invoices.
- No posted invoice capability in Tasks 1–3. The existing generic invoice capability does not enable appointment posting.
- UAT only on the approved isolated release at `18093`, after separate authorization for any deployment and native fixture/write batch. Do not change the separate registration switch; do not touch production/pilot; do not stage, commit, push, or merge.

## Review Focus

| Failure mode | Required proof |
| --- | --- |
| Same patient, same service and date, different visits | Task 2: only the exact appointment/Encounter/child/SR chain appears on review. |
| A draft Encounter already made the appointment `Closed` | Task 2: it does not qualify; ambiguity or malformed links fail closed. |
| Cashier can see invoice totals but lacks source or field permission | Tasks 1–2: check ordinary role; deny without exposing native names or granting access. |
| Route changes, workspace changes, or late response show a different visit's review | Task 3: cancel/discard stale results; confirm stays disabled. |
| Both Cashiers or another native writer post at the same time; response lost | Task 4: native race and durable reconciliation evidence is mandatory before implementing posting. |

## File Map and Order

| Owner | Paths |
| --- | --- |
| Readiness and acceptance | Existing `docs/superpowers/plans/2026-12-06-clinic-18093-one-session-uat.md` and `.superpowers/sdd/2026-12-06-add-patient-ordinary-reception/18093-acceptance-matrix.md`; record results, never rewrite historical outcomes. |
| Server queue/review | New `frappe-apps/clinic_ui/clinic_ui/{api,endpoints,runtime}/cashier_appointment_billing.py` and `frappe-apps/clinic_ui/tests/unit/test_cashier_appointment_billing.py`. Reuse existing enrolled auth and native finance helpers; do not widen their generic API. |
| Clinic queue card | New `app/src/transport/native/cashier-appointment-billing.ts`, `app/src/features/finance/CashierAppointmentBilling.tsx`; modify `CashierPage.tsx` (native render only), `CashierPage.test.tsx`, and `app/src/i18n/catalog/{en,th}.json`. |

Task 1 resolves real environment blockers. Tasks 2 and 3 use the frozen interface below and have disjoint write scopes. Reconcile both before Task 4 and the held-release decision. Run focused checks only; record exact commands, exit statuses and artifact paths.

## Queue/Review Contract (Tasks 2–3)

- **GET** `clinic_ui.api.cashier_appointment_billing.queue(offset=0)` under strict enrolled Cashier authority: `{ rows: [{ appointment_ref, appointment_date, appointment_time, patient_label }], next_offset: integer | null }`. Advance a deterministic, bounded page of native-readable appointment candidates (25 at a time, with deterministic date/time/ref ordering); an empty filtered page may still have `next_offset`. Use the established appointment ref contract; no new Patient identifier, clinical text, price, or raw order/Encounter identifier. `patient_label` is nullable and requires native field permission.
- **POST** `clinic_ui.api.cashier_appointment_billing.review` accepts exactly `{ appointment_ref }` plus the existing session/CSRF headers. It does not mutate any document. Result: `{ appointment_ref, state: "ready", currency, lines: [{ kind: "consultation" | "lab", label, qty, rate, amount }], net_total, taxes_and_charges, grand_total }`, or `{ appointment_ref, state: "unavailable" }` for an authorized readable appointment no longer billable. An unreadable/unknown reference or invalid session must not reveal whether a visit exists. Money and quantities are finite native values, never recomputed by Clinic. Existing Frappe `message` envelope applies.
- No submit, draft-save, or payment route, config bit, or client action is introduced in this tranche.

### Task 1: Pin the Native Readiness Evidence

- [ ] With the existing exact-site `18093` pin and a read-only transaction, check the ordinary Cashier's effective Appointment, Encounter/Lab child, Service Request/necessary field, Customer, and Sales Invoice permissions for this design. Verify the applicable enrolled workspace and native Invoice capability; do not treat generic form visibility as evidence of clinical-source read. If the approved chain cannot be read natively, record `blocked`; do not compensate with broad queries or new grants.
- [ ] On the pinned source, confirm `Patient Encounter.appointment`, Lab child `service_request`, and `Service Request.source_doc/order_group`; confirm native `reference_dt/reference_dn` mapping and the price/validation call sequence used by the standard healthcare invoice. Read back the no-internal-Lab-auto-create setting and note the synthetic Practitioner's missing consultation fields. Put any proposed test master changes in an explicit UAT fixture sheet, not in product code.
- [ ] Record the site/image/actor role, evidence hashes, permission result and native source anchors in the acceptance matrix. Exit with either an evidence-supported path to preview or a named blocker. No site writes.

### Task 2: Permission-Checked Queue and Native Review

**Produces:** `queue(gateway, offset=0)` and `review(gateway, body, csrf_token)` in the endpoint module; `resolve_visit(gateway, appointment_ref)` and `preview_visit(gateway, visit)` in the runtime module; projected values defined above. The API module only parses input/CSRF and delegates.

- [ ] Add failing tests in `test_cashier_appointment_billing.py`: `test_queue_requires_exact_enrolled_cashier` (guest, wrong site/workspace/epoch, no invoice authority return no rows and make no clinical reads); `test_queue_bounded_and_permission_filtered` (stable paging, no unreadable visit or sensitive fields); `test_review_binds_same_patient_orders_to_one_appointment` (only exact visit consultation + linked billable Lab, native references exact); `test_review_rejects_ambiguous_or_unreadable_sources` (draft `Closed`, duplicate Encounters, broken or crossed source/child/template/company link, in-scope missing values, missing field permission, denied author, malformed body and CSRF); `test_review_excludes_unbillable_and_never_writes` (draft or unissued, nonbillable, cancelled and fully billed orders absent, zero insert/save/submit; projected THB values equal native response).
- [ ] Run the focused Python command below before implementation; require the new tests to fail for missing behavior.
- [ ] Implement strict enrolled `CAS` resolution using `endpoints/production_read.py::authorize_if_selected` with `strict_selection=True`, and native read/field checks on the candidate and linked sources, with bounded paging and minimum projection. Use the existing same-session CSRF check for POST. Reject unapproved or ambiguous lookups without revealing identifiers; do not reuse the Doctor-only route or patient-wide picker. Source of billability is native Marley after intersecting exact appointment and exact submitted Encounter child identities. Don't use framework current-user lock mode for reads or change authorization helpers to grant access to other paths.
- [ ] Implement the no-write preview using Marley's `get_healthcare_services_to_invoice` (filter to proven identities before mapping), `set_healthcare_services`, and ERPNext's in-memory pricing and validation primitives; require documented native Sales Invoice authority. `Gateway.preview_native_invoice` is a reference/reuse candidate, but an item-code-only generic invoice payload is not acceptable. Validate resulting document type, patient/customer/company, exact line reference set and output fields before projection. Native review errors become unavailable; a surprising mutation path blocks the feature.
- [ ] Re-run `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_cashier_appointment_billing.py frappe-apps/clinic_ui/tests/unit/test_endpoints_finance_write.py`. Require exit 0 with no failures; record the new test count and proof of no mutation.

### Task 3: Native Cashier Queue Card

**Consumes:** the queue/review contract. **Produces:** `readCashierAppointmentQueue(offset, signal)`, `reviewCashierAppointment(appointmentRef, signal)`, and `CashierAppointmentBilling()` mounted below the live `CAS-01` Billing card. No new route.

- [ ] Add failing tests in `CashierPage.test.tsx`: `reviews native charges for the selected visit without submitting` (exact `appointment_ref` is the sole POST input; separates consult/Lab, renders the supplied THB totals even when rows alone would imply a different total; issue disabled); `discards old visit or session review responses` (select B or switch scope before A resolves); `shows empty, unavailable and denied states without fallback` (next page works even if current candidates filter to zero; old invoice/payment links remain); `keeps the reviewed appointment out of the URL and restores focus` (after closing, original row has focus; no Patient or order identifiers in URL or storage).
- [ ] Run the focused frontend tests before implementation and confirm the new expectations fail for absent behavior.
- [ ] Implement strict response parsing via existing native transport, Clinic context headers and CSRF, using the established locale/amount display helpers. Do not display another appointment's payload or accept raw totals/line fields from the browser. No generic form fallback; fixture queue stays intact.
- [ ] Mount the inline selectable queue and review using shared `Card`/`Button` and session/capability patterns. Add Thai **ออกบิลจากนัด**, **ตรวจทานยอดจากระบบ**, **ค่าตรวจแพทย์**, **ค่าตรวจ Lab**, **ยืนยันออกใบแจ้งหนี้** and English equivalents. Show the issue action as unavailable in this tranche, with explanation, and no handler. Support focus transfer/restore, accessible status and loading, and abandon stale requests across selection or auth generation.
- [ ] Re-run `pnpm --dir app exec vitest run src/features/finance/CashierPage.test.tsx src/features/finance/NativeCashierInvoicesPage.test.tsx src/features/finance/NativeCashierPaymentPage.test.tsx` and `pnpm --dir app typecheck`. Require both exit 0; report focused test count/status.

### Task 4: Verify the Boundary, Then Make a Posting Decision

- [ ] At the settled read-only release, reconcile reviewed scopes, run the focused Python/frontend checks once, and run `git diff --check` (also check untracked files). Verify no new submit endpoint, no generic path change, and no touched registration, unrelated roles/workspaces or site data. The read/review lane is the independently testable deliverable.
- [ ] With separate approval for a pinned `18093` deployment and fixtures, use existing UAT procedures: same browser session, ordinary Doctor and Cashier, exact appointment and same-patient sibling, explicitly priced non-stock synthetic Lab services and nonbillable control, native readback of submitted Lab requests only and no external output/internal Lab Test. Then open the Cashier review, verify server totals/source selection and no financial writes. Review result is not invoice/payment acceptance.
- [ ] Before proposing posting code, establish the native protection both for consultation and Lab sources: sequential duplicate, two overlapping submissions of the same source, competing supported native writer, and committed-but-response-lost. Use authorized isolated synthetic cases with coordinated ordering and compare exact invoices, item references, billing status/remaining qty and accounting effects. Re-read the pinned native posting path and retain evidence; concurrency tests must actually overlap the validation window, not be merely two browser clicks. If no compatible native guard and exact read-only reconciliation exist, **keep posting blocked** and report which condition failed; no custom accounting enforcement, Role change, Desk workaround, or retry.
- [ ] If the native gate passes, write and review a separate posting patch plan with the exact native insert/submit route, re-review on stale totals, durable uncertainty recovery without redispatch, existing posted invoice details and separate Payment Entry flow. Repeat `18093` UI/native integrity checks for that release. Until then label invoicing and payment `not run` and do not claim an end-to-end pass.

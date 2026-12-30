# A10 Non-stock Procedure Billing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let Cashier explicitly invoice a Doctor-submitted non-consuming procedure through the existing private handoff before treatment.

**Architecture:** Keep the native Encounter → Service Request → Sales Invoice chain. Extend the existing clinical master forms, linked visit and private billing handoff; do not add another billing channel. Review the posting boundary first and release all dependent changes together.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley Health 16.6.1, Python/pytest, React/TypeScript, Vitest, Node 24 and pnpm 10.17.1.

**Spec:** [Approved A10 design](../specs/2026-12-30-nonstock-procedure-billing-design.md)

## Global Constraints

- Native permissions, ORM, pricing, document lifecycle and transactions. No new SQL, locks, privilege bypasses, core changes, site pins or role grants.
- No automatic invoice, payment, consumption, completion or refund. No silent omission, free-price inference or replay of uncertain writes.
- Use the existing worktree. Python paths below are relative to `frappe-apps/clinic_ui/clinic_ui/`; `tests/` means `frappe-apps/clinic_ui/tests/unit/`. Frontend paths are relative to `app/src/`.
- Run from the repository root. Set `export PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template` and `T=frappe-apps/clinic_ui/tests/unit`. Each commit is path-scoped, independently reviewed and pushed to the current feature branch; never merge or release an incomplete workflow.

## Review Focus

1. A selectable Item may still deny document write: no template or indirect Item change.
2. A template can switch to stock consumption after draft save: no submission or lost draft.
3. Distinct requests for the same Item must retain their own labels, prices and quantities.
4. Price, outstanding quantity or access can change after review: no stale issue.
5. A lost response after submission must resolve to the original invoice, not another receipt or invoice.

---

### Task 1: Qualify native billing and permission boundaries

**Files:** `runtime/cashier_visit_review.py`, `runtime/cashier_visit_issue.py`, `runtime/cashier_source_locks.py`, `runtime/cashier_posting_guard.py`, `runtime/cashier_posted_charges.py`, `tests/test_cashier_visit_issue.py`.

**Interfaces:** Trace `prepare_review(gateway, handoff)` → `(evidence, invoice, digest)` or `None`; `issue_visit(gateway, handoff, issue_review)` → submitted invoice identifier and total. Preserve these contracts.

- [ ] Add `test_procedure_reference_survives_issue`: use a submitted billable Service Request, template type `Clinical Procedure Template`, remaining quantity 1, and assert the invoice child retains `reference_dt == "Service Request"` and the exact `reference_dn`, `update_stock == 0`, no persisted preview writes.
- [ ] Run `python3 -m pytest -q "$T/test_cashier_visit_issue.py" -k procedure` and locate the first actual rejection. Check deployed vs branch source and installed native mapper, pricing side effects, invoice hooks and readback. Do not force a failure in an already generic layer.
- [ ] Identify which existing checks cover request identity, posting, deduplication and price freshness. **Stop before enabling issue** if protection would require new locks, SQL, bypasses, added rights or write-capable preview. Document the precise gap in `docs/assessments/2026-12-30-procedure-native-preflight.md`.
- [ ] Preserve generic behavior where already supported; exercise unsupported source construction through Tasks 3–4, not a mocked successful issue. Rerun the focused test and existing issue tests. Commit passing characterization only: `test(billing): pin native procedure invoice references`.

### Task 2: Clinic Admin template creation

**Files:** `api/clinical_master_forms.py`, `endpoints/clinical_master_forms.py`, `runtime/frappe_gateway.py`, `tests/test_clinical_master_forms.py`; `transport/native/clinical-master-forms.ts`, `features/admin/ClinicalMasterForms{,.test}.tsx`, `i18n/catalog/{en,th}.json`.

**Interfaces:** `search_procedure_items(**form)` returns authorized Item choices with Item Group display; `create_procedure_template(**form)` consumes selected Item, group, template name and description via the existing ADM request envelope, returns native template identity. Use existing authorized group lookup or add `search_procedure_groups(**form)` in the same module if absent.

- [ ] Add `test_denied_item_write_does_not_insert_template`, `test_linked_template_preserves_item_and_prices` and UI tests for named selection, invalidated choice on edit, double submit and uncertain readback. Assert no call to insert on wrong workspace, stale permissions, disabled, stock or non-sales Item.
- [ ] Run `python3 -m pytest -q "$T/test_clinical_master_forms.py"` and `pnpm --filter @clinic/app test src/features/admin/ClinicalMasterForms.test.tsx`; expect new behavior missing.
- [ ] Reuse clinical master authorization, CSRF and operation handling. Check template create and specific Item write before ORM insert. Require an existing authorized Item and group, `link_existing_item=1`, `is_billable=1`, `consume_stock=0`. Verify returned link, group, flags, unchanged business fields and prices in the transaction; roll back unexpected effects. Never write prices to make a test pass.
- [ ] Add bilingual authorized autocomplete and explicit create/review, not an ID input. Recheck both suites green and commit `feat(admin): create linked non-stock procedure templates`.

### Task 3: Doctor ordering and private handoff

**Files:** `runtime/frappe_gateway.py`, `runtime/production_linked_issue.py`, `runtime/doctor_billing_handoff_source.py`, `core/cashier_billing_handoff.py`, `runtime/cashier_billing_handoff_store.py`, `tests/test_{production_linked_save,production_linked_issue,doctor_billing_handoff_source,cashier_billing_handoff,cashier_billing_handoff_store}.py`; `features/clinical/LinkedProcedures.tsx`, `features/finance/DoctorBillingHandoff.tsx`.

**Interfaces:** `Gateway.validate_procedure_template(name)` → authorized native template and Item. Procedure rows retain `kind="procedure"`, source request reference, service label, quantity and existing revision evidence. Keep internal references out of the display projection.

- [ ] Add `test_draft_is_not_billable`, `test_consumption_enabled_after_save_preserves_draft`, `test_mixed_visit_keeps_request_labels` and `test_unlinked_or_cancelled_request_blocks_publication`. Assert one session per new row, no draft invoice, and no overwritten labels for two requests sharing an Item.
- [ ] Run `python3 -m pytest -q "$T"/test_{production_linked_save,production_linked_issue,doctor_billing_handoff_source,cashier_billing_handoff,cashier_billing_handoff_store}.py`; expect missing procedure support.
- [ ] Check template and Item eligibility in picker, draft save and fresh submit. Use native Encounter submit and verify exact linked requests before success. Preserve unrelated drafts and deny invalid links without discarding rows.
- [ ] Bind labels to source identity, not just Item. Preserve existing handoff readability and clinical privacy. If the stored format cannot represent the distinction safely, stop before publication. Rerun suites green and commit `feat(doctor): publish submitted procedure requests by source`.

### Task 4: Cashier review, issue and recovery

**Files:** Task 1 billing modules; `runtime/cashier_estimate_sources.py`, `runtime/cashier_estimate.py`, `endpoints/cashier_billing_handoff.py`, `tests/test_{cashier_estimate_sources,cashier_billing_handoff_endpoints,cashier_visit_issue,cashier_source_locks}.py`; `transport/native/private-billing-handoff.ts`, `features/finance/{DoctorBillingHandoff,CashierPrivateBillingHandoff,PrivateBillingHandoff.test}.tsx`, `i18n/catalog/{en,th}.json`.

**Interfaces:** Extend the existing service row union with `procedure`; preserve the `issue_review` contract and `issue_status` lookup. No new payment endpoint.

- [ ] Test `test_same_item_distinct_requests_keep_two_references`, `test_stale_review_never_posts` (changed price, quantity, authorization), `test_missing_price_is_not_free`, `test_issue_status_after_lost_response_returns_original`. Assert no duplicate submit, no stock movement, no extra invoice, and no partial invoice for unsupported sources.
- [ ] Run `python3 -m pytest -q "$T"/test_{cashier_estimate_sources,cashier_billing_handoff_endpoints,cashier_visit_issue,cashier_source_locks}.py` and `pnpm --filter @clinic/app test src/features/finance/PrivateBillingHandoff.test.tsx`; confirm new cases fail at the expected boundary.
- [ ] Resolve exact child → request → template → Item using authorized sources. Preserve full visit checks, native remaining quantity, price and posted evidence. Revalidate immediately before insert/submit; retain rollback and readback on uncertainty. Never activate unavailable appointment preview.
- [ ] Render bilingual Doctor/Cashier rows and totals with no clinical notes. Test wrong workspace, mixed consultation/lab/medication/procedure visits, lab-only regression and explicit issue only. Rerun both suites green and commit `feat(cashier): invoice reviewed non-stock procedure requests`.

### Task 5: Integrated release and private UAT

**Files:** `docs/assessments/2026-12-30-procedure-native-preflight.md` and new `docs/assessments/2026-12-30-procedure-billing-uat.md`.

- [ ] Reconcile all changes against the spec. Run `pnpm lint`, `pnpm typecheck`, `pnpm test`, `pnpm --filter @clinic/app build:native` and both Python suites from `AGENTS.md`. Record results and isolate any pre-existing failures. Require independent review and a verified candidate based on the live A8–A9 release; exclude unrelated branch changes.
- [ ] Verify current services, configuration, owner marker, private TLS, role access and fresh backup checksums before any UAT changes. Use only the approved same-site manual deployment procedure. Stop on drift or uncertain outcomes.
- [ ] Through Clinic UI, use synthetic ADM/DOC/CAS accounts to check authorized and denied paths, draft vs submitted, explicit handoff, estimate and one invoice. Test Thai mobile and English desktop. Read back Service Requests, invoice references, exact amounts, GL, unchanged Item/prices, stock, payments and permissions. Confirm reopening does not issue again. Do not use API writes, restore, retry or collect real funds.
- [ ] Document actual results separately from automated coverage and blockers, review and commit `docs(uat): record non-stock procedure billing acceptance`.

# Outpatient Dispensing Implementation Plan

> Superseded for billing and handover by [payment before handover](../specs/2026-12-21-payment-first-dispensing-design.md).
> Do not execute the delivery-first posting steps below.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Establish one full outpatient handover before one visit invoice, with one stock issue and a separate patient payment.

**Architecture:** Doctor releases the visit to the company's Pharmacy queue. Pharmacy records physical handover through a submitted Delivery Note; Cashier uses its exact children alongside existing services and Lab in `CAS_SHARED`. Native documents own permissions, amounts, stock and accounting; Clinic UI presents their results.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley 16.6.1, Python, React/TypeScript, pytest, Vitest.

**Spec:** [Approved delivery-first design](../specs/2026-12-20-outpatient-dispensing-design.md)

**Access refinement:** [Retained Pharmacy DocShare](../specs/2026-12-20-dispensing-docshare-design.md) supersedes any Pharmacy cleanup on completion. See [native evidence](2026-12-20-dispensing-native-evidence.md).

## Global Constraints

- Only `http://127.0.0.1:18093/clinic`, a separate synthetic visit and approved stock. Never reuse either December 25 race visit.
- No Core edits, new permission engine, broad history grants, impersonation, automatic retries, cancellation or restore. No change to isolation.
- No grant, field creation or live posting authorized by this plan. Present concrete changes separately. Reuse existing native API patterns.
- Independent specialists may investigate in parallel; serialize backup, site changes and writes. Review each milestone before pushing the feature branch only.

## Review Focus

1. Two identical items on different orders must not be matched by item alone.
2. Direct Desk/API access must not reveal unrelated records.
3. Logout after an uncertain handover must not invite repeat delivery.
4. A pending order must not disappear into a service-only invoice.
5. A return or cancellation after review must not produce a stale charge.

---

Paths below use `C=frappe-apps/clinic_ui/clinic_ui`, `T=frappe-apps/clinic_ui/tests/unit`, `A=app/src`, `D=docs/superpowers/plans`. Run Python tests from root with `PYTHONPATH=frappe-apps/clinic_ui`; run frontend checks in `app/`. Each commit stages only the named task files.

### Task 1: Prove native feasibility before implementation

**Files:** Create `$D/2026-12-20-dispensing-native-evidence.md`; private read-only probes under `.superpowers/sdd/2026-12-16-native-guard-remediation/dispense-*` only.

**Interfaces:** Inputs: installed metadata, native controller source and authenticated employee access. Output: per-capability `supported`, `blocked` or `unverified`, with source locations and sanitized evidence. No runtime switches.

- [ ] Trace submitted Encounter → Medication Request, exact quantity/UOM, linked item, customer, recipient and instruction fields. Check if a native row reference can distinguish two orders for the same stock item. Do not repurpose `reason_reference`.
- [ ] Independently trace Delivery Note → `make_sales_invoice` → Marley billing counters, including `update_stock=0`, `dn_detail`, `reference_dt/dn` and missing `Medication.is_billable`. Verify whether combining services and medications re-adds orders. Source inspection is not transaction proof.
- [ ] Establish how native assignment and durable unresolved handovers survive logout. Compare Pharmacy and Cashier permissions via UI and direct native reads on isolated synthetic targets only. Record `assert unrelated_records_visible == 0`; if no safe fixture exists, mark unverified.
- [ ] Verify the unchanged site with `bash "$d/rx-site.sh" 8ab67bb product` and `bash "$d/rx-readback.sh"` where `d` is the private directory above. Expect unchanged memberships, medication, prices and ledgers. Record exact commands and exit statuses without identifiers.
- [ ] Review and commit `docs(pharmacy): record native dispensing feasibility`. If no safe native link exists, request approval for `Delivery Note Item.custom_medication_request` (Link → Medication Request) with exact access implications. Resolve access, durable recovery and mapper blockers before dependent implementation; do not silently substitute a custom ledger.

### Task 2a: Named recipients before release

**Files:** Create `$C/runtime/dispensing_recipients.py` and `$T/test_dispensing_recipients.py`.

**Interfaces:** `pharmacy_recipients(gateway, company: str) -> tuple[str, ...]`
returns the exact ordered members of an explicitly enrolled company Pharmacy
User Group, using native reads by the acting Doctor. No role-wide fallback.
User Group has no company field: bind an exact group to the exact company
in site configuration, never by substring or by assuming the only company.
Use `clinic_ui_dispensing_pharmacy_groups` for the company-to-group mapping.
Creation of the UAT roster is complete; linking it to a company is separate.
On this site Doctor can read the group and member names but has only Select
on the recipient User. Pharmacy has Select on the company. Do not require
profile disclosure or broaden those rights for discovery.

- [ ] Write `test_named_members_only`: `assert pharmacy_recipients(gateway, "A") == ("pha@example.test",)` even with another Stock Manager. Test missing binding, unreadable or empty group, disabled member, wrong workspace/company, duplicate and partial membership as unavailable, not granted.
- [ ] Run `python3 -m pytest -q "$T/test_dispensing_recipients.py"`; expect missing module.
- [ ] Implement native group and staff reads without a new permission engine. Keep the function private. Do not create a group, change site settings or populate membership without separate approval.
- [ ] Repeat the focused command; expect green. Independently review and commit `feat(pharmacy): resolve named dispensing recipients`.

### Task 2b: Doctor release and Pharmacy read-only queue

**Files:** Use `$C/runtime/dispensing.py`, `$C/endpoints/dispensing.py`, `$C/api/dispensing.py`, `$T/test_dispensing.py` and `$T/test_whitelist_surface.py`. Doctor confirmation is separate from billing publication and Encounter submission.

**Decision B:** Follow [native sharing with manual reconciliation](../specs/2026-12-20-dispensing-docshare-design.md). No database or Core change.

- [ ] Extend `$T/test_dispensing_history.py::test_duplicate_actor_share_is_unavailable` to cover identical read-only rows and stronger rows in either order. Assert no row is changed. Run `python3 -m pytest -q "$T/test_dispensing_history.py"`; expect all green with the existing exact-one rule.
- [ ] In `$T/test_dispensing.py`, exercise prior grants visible only in the snapshot, only in current reads, and in both. Assert zero native adds for each conflict, including a conflict on the last recipient. Check all recipients before the first write.
- [ ] Verify native confirmation once, then fresh readback independently of the writer. Exercise later competing inserts and lost responses; report manual review without automatic replay or cleanup. Verify no duplicate dispensing action is derived from multiple grants.

**Interfaces:** `dispensing.queue(gateway) -> list[dict]` returns authorized released orders only. `dispensing.review(gateway, request: str) -> dict` resolves current order version, recipient verification details, instructions, item, quantity, unit and company. Actual native actor only.

- [ ] Write `test_exact_request` with `assert review(gateway, "MR-B")["request"] == "MR-B"` for same-item A/B. Test draft, wrong company, unreleased and inaccessible cases with `assert queue(gateway) == []`; verify no history or contact fields in responses.
- [ ] Run `python3 -m pytest -q "$T/test_dispensing.py"`; expect missing implementation.
- [ ] Implement the approved native release/read path. Use the live employee's native field and document access, not privilege escalation. No stock or billing writes.
- [ ] Test explicit review of the named recipients and full-document disclosure. Re-read the submitted order and roster at confirmation; changed membership invalidates review. Assert no existing share is overwritten, no everyone/write/submit/share/notification flags, no retry on uncertainty and no new share for Patient, Encounter or User. Use native DocShare only after actual document share permission is established.
- [ ] Confirm the exact submitted prescription child and `active-Medication Request Status` Code Value; submitted orders can also be on hold or unknown. Verify simultaneous release with an independent native share writer: `share.add` can update an existing share, and `(share_doctype, share_name)` is not unique. A stale pre-read alone is insufficient.
- [ ] Test that completed orders leave pending work, remain readable after sign-in and cannot be dispensed again. Never infer pending status from DocShare alone. Removing a roster member stops future releases, not historical access; separately review departed staff. Never revoke Pharmacy on delivery or billing.
- [ ] Repeat with `"$T/test_whitelist_surface.py"` included; expect both suites green. Commit `feat(pharmacy): show released medication orders`.

### Task 3: Handover and recovery

**Files:** Extend Task 2 dispensing modules and whitelist tests; create `$T/test_dispensing_delivery.py`, `$A/transport/native/dispensing.ts`, `$A/features/pharmacy/Dispensing.tsx` and adjacent `Dispensing.test.tsx`; modify `$A/features/pharmacy/PharmacyPage.tsx`, `$A/i18n/catalog/{th,en}.json`.

**Interfaces:** `deliver(gateway, request: str, version: str, warehouse: str, batch: str | None) -> dict` and `delivery_status(gateway, request: str) -> dict` return `state` and confirmed native delivery/child references when known. Read status never submits.

- [ ] Test `assert (result["state"], note.docstatus) == ("delivered", 1)` only for exact full handover. For stale, wrong recipient, expired batch, insufficient stock and partial quantities assert no false success. In UI tests remount after response loss: `expect(deliver).toHaveBeenCalledTimes(1)` and show reconciliation, not another handover action.
- [ ] Run `python3 -m pytest -q "$T/test_dispensing_delivery.py"` and `npx vitest run src/features/pharmacy/Dispensing.test.tsx`; expect missing behavior.
- [ ] Implement explicit physical confirmation, native Delivery Note submission and exact readback using Task 1's approved durable recovery mechanism. Expose unresolved cases to the original pharmacist and authorized stock supervisor without granting new authority. Use impeccable for TH/EN UI.
- [ ] Repeat both tests plus whitelist checks and `npm run typecheck`; expect exit 0. Review and commit `feat(pharmacy): reconcile outpatient handover`.

### Task 4: One visit, one invoice

**Files:** Modify `$C/runtime/cashier_estimate_sources.py`, `$C/runtime/cashier_estimate.py`, `$C/runtime/cashier_source_locks.py`, `$A/features/finance/CashierPrivateBillingHandoff.tsx`; create adjacent `CashierPrivateBillingHandoff.test.tsx` and `$T/test_cashier_delivered_medication.py`.

**Interfaces:** `cashier_estimate_sources.delivered_lines(gateway, appointment: str) -> tuple[dict, ...]` supplies exact native delivery child and order references, not browser prices. Empty means confirmed no medications, not missing access.

- [ ] Test `assert (line.delivery_note, line.dn_detail, line.reference_dt, line.reference_dn) == ("DN-1", "ROW-1", "Medication Request", "MR-B")` and `assert invoice.update_stock == 0`. Assert one drug line with unchanged consult/Lab lines. Test pending, inaccessible, unknown, explicitly nonbillable, cancelled and returned separately; pending or stale must not yield an issuable partial visit. No-order visits retain existing behavior.
- [ ] Run `python3 -m pytest -q "$T/test_cashier_delivered_medication.py"`; expect failure. Add failing UI assertions for each disposition.
- [ ] Integrate the approved native mapper once, preserving live rereview and existing Cashier issue boundaries. No second drug mapper or UI totals. Do not enable posting based on unit tests.
- [ ] Separately verify named Cashier recipients for Delivery Note only. No Medication Request sharing to Cashier. Test preserving independent shares and never automate removal without durable attribution; do not reuse Pharmacy's retention policy for Cashier.
- [ ] Repeat pytest and run `npx vitest run src/features/finance/CashierPrivateBillingHandoff.test.tsx`; expect green. Review and commit `feat(cashier): review delivered medication once`.

### Task 5: Separate UAT acceptance

**Files:** Update `$D/2026-12-10-18093-functional-integration-matrix.md`. Consume Task 3 receipt and Task 4 references; record sanitized outcomes only.

- [ ] Require approved fixture, fresh verified backup, passing Cashier posting prerequisites and explicit approval of the exact native race scope. Capture stock, batch, GL, payment ledger, invoice and order counters before writes.
- [ ] Run authenticated Doctor → Pharmacy → Cashier through Clinic UI. Confirm one full delivery, one stock decrement, one combined invoice, no invoice/payment stock movement, one patient payment and receipt, balanced accounting and zero outstanding.
- [ ] Separately prove overlapping native writers, response loss, session recovery, stale cancellation and cross-company denial. Inspect committed records before any further action. Stop on duplicate or ambiguous effects. Never count simulation or early rejection as concurrency proof.
- [ ] Record each result and limitation, review and commit `docs(uat): record outpatient delivery evidence`. Partial issues, substitutions, returns and split deliveries remain outside first-proof acceptance.

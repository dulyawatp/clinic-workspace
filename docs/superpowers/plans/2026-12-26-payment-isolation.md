# Payment isolation implementation plan — superseded

**Do not execute the hook plan below.** The operator chose existing ERPNext
native permissions for Payment Entry, File and DocShare. No new permission
hooks or Finance Publisher grants. Follow the [current receipt permission
boundary](../specs/2026-12-26-cashier-receipt-history-design.md#permission-boundary)
and verify actual native access separately from Clinic UI workflow tests.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Isolate patient collections and supplier payments without breaking dispensing, cashier coverage or complete financial summaries.

**Architecture:** Limit custom permission hooks to the verified Payment Entry gap. Use native private File and DocShare behavior without new hooks. Verify list, document, sharing and download paths separately.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley Health 16.6.1, Python, pytest.

**Spec:** `docs/superpowers/specs/2026-12-26-cashier-receipt-history-design.md` and `docs/superpowers/specs/2026-12-22-manager-finance-design.md`.

## Global Constraints

- Paths below are relative to `frappe-apps/clinic_ui/`. Use `PYTHONPATH=. python3 -m pytest -q tests/unit/<file>` for focused tests.
- No Core edits, raw SQL, permission bypasses, custom locks, new roles, DocTypes or global sharing restrictions. Render native Query Builder conditions for Frappe's string hook contract.
- No UAT transactions during refactoring. Integrate related hooks together; independent review and settled suites before commit/push. No merge or production release.

## Review Focus

- Supplied hook user differs from session; workspace selection must not grant access.
- A forbidden persisted payment is edited to look permitted.
- File owner, duplicate URL or everyone-share reveals a denied attachment.
- Pharmacy verifies settlement but cannot print or upload patient evidence.
- A filtered refund, advance or other unsupported payment silently reduces a summary.

---

### Task 1: Payment scope and native paths

**Files:** Create `clinic_ui/runtime/payment_access.py`, `tests/unit/test_payment_access.py`. Check `clinic_ui/runtime/dispensing_settlement.py`.

- [ ] Write `test_actor_matrix`, `test_changed_scope`, `test_dispensing_read_only` and list/document parity cases. Run `test_payment_access.py` red.
- [ ] Implement `payment_has_permission(doc, ptype, user, **kwargs) -> bool` and `payment_query(user, **kwargs) -> str`. Use the supplied actor, configured role mapping and actual posting supplements. True means no veto, never a grant. Preserve unrelated actors and verify orphan/revoked supplements.
- [ ] Match patient Customer Receive to company, party, Sales Invoice, patient and appointment; supplier Pay to supplier, company and Purchase Invoice. Validate proposed references at creation without requiring pre-existing payment or paid invoice. Compare persisted and proposed scope on subsequent writes. Reject mixed or ambiguous links.
- [ ] Require exact authorized dispensing linkage for Pharmacy's existing settlement read, not a workspace header or generic patient-payment grant. Check direct native print behavior because Read can authorize Print. Block release if unnecessary details are exposed.
- [ ] Run focused access, `test_visit_settlement.py` and `test_dispensing_settlement.py` green, covering both roles, partial supplier settlement, cash, card, wire and denial.

### Task 2: Verify native evidence and sharing

**Files:** Review `clinic_ui/endpoints/payment_evidence.py` and `tests/unit/test_payment_evidence.py`. Leave existing photo and certificate protections unchanged.

- [ ] Run `test_payment_evidence.py` covering private attachment, native parent Write, File Create and uploader ownership. Do not change native sharing or add File hooks.
- [ ] During Task 4 compare unshared access, owner access and intentional individual/everyone shares where available. Check list metadata separately from direct downloads and aliases. Record missing fixtures as unverified.
- [ ] If unintended access is demonstrated, stop release, document the affected path and assess native configuration before requesting any custom restriction. Never auto-revoke shares.

### Task 3: Publication completeness and registration

**Files:** Modify `clinic_ui/runtime/manager_finance.py`, `clinic_ui/hooks.py`, `tests/unit/test_manager_finance.py`, `tests/unit/test_hooks_routes.py`.

- [ ] Write failing `test_filtered_customer_effect_blocks_publication` and `test_exact_payment_hooks`. Cover unknown hooks, partial visibility, empty versus hidden results and prior publication preservation.
- [ ] Before changing `_prove_scope`, establish an independent native completeness witness for the same company, dates and transaction snapshot. Compare against all submitted Customer effects, not just authorized receipt matches. If no permission-preserving witness exists, keep publication closed and report the gap before enabling hooks. Do not exempt the publisher.
- [ ] Register only reviewed hooks together. Permit only their exact identities under the verified scope; retain all other hook, company, field and User Permission checks. Run both test files green and reconcile Manager totals against the approved cohorts.
- [ ] Run independent integration review, Clinic UI and photo pytest suites, and `git diff --check`. Commit the isolated verified change and push the feature branch only.

### Task 4: Native acceptance after refactoring

- [ ] On approved private UAT only, verify current topology, backup and checksum. Check pre-existing shares and file aliases without writes. Stop on conflicts.
- [ ] With synthetic actors verify native list/direct/file denials read-only. Exercise business writes solely via Clinic UI: supplier payment, paid dispensing, collection, disable collector, peer search/reprint/private attachment. Verify session invalidation, persisted audit actor, File owner, unchanged payment owner and zero reprint/attachment ledger delta.
- [ ] Reconcile complete aggregate totals and denied publication for incomplete visibility. Record remaining risks; do not release on a partial pass.

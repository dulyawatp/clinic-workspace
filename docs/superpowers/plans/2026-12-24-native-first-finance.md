# Native First finance scope implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Permit an otherwise qualified publisher with Bank Account-only selections.

**Architecture:** Change only the shared publisher scope proof. Keep preview status-only and collect fresh on POST using the same proof.

**Tech Stack:** Frappe 16, ERPNext 16, Python, pytest.

**Spec:** `docs/superpowers/specs/2026-12-24-native-first-design.md` (first release; remaining passes separately scoped).

## Global Constraints

No permission changes, raw SQL, extra locks, bypass, retries or core edits.
Only private 18093 UAT, verified backup, staff UI, synthetic data, no production.

## Review Focus

Mixed scopes must deny even if the first row is valid.
Unknown and malformed rules must not authorize or raise an unhandled error.
Effective native source restrictions must deny.
Permission changes after preview must prevent unauthorized publication.
Stale generations must not append; optional missing detail stays null.

### Task 1: Prove publisher scope

Files under `frappe-apps/clinic_ui`: `clinic_ui/runtime/manager_finance.py`,
`tests/unit/test_manager_finance.py`, `tests/unit/test_finance_publication.py`.
Interface: `_prove_scope(gateway, actor, company)` returns Sales Invoice metadata or raises `FinanceSummaryUnavailable`; no transport change.

- [x] Add `test_bank_only_publisher` with `native.user_rules["Bank Account"] = [{"doc": name, "applicable_for": "Bank Account"} for name in ("East", "West")]`. Assert successful status-only preview, one aggregate append, no account IDs in output.
- [x] Add `test_unsafe_bank_scope` for mixed, global, Company, SI, PE, both child doctypes, summary, Customer, unknown, malformed and native-effective source filters. Assert rejection and no insert. Change scope between preview and POST in `test_bank_scope_changed_after_preview` and assert no insert.
- [x] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_{manager_finance,finance_publication}.py` and verify positive case fails on scope.
- [x] In `_prove_scope`, retain Company checks and admit only well-formed Bank Account selections explicitly targeting Bank Account with no effective source or summary restriction per `get_allowed_docs_for_doctype`.
- [x] Reject malformed Company targets even alongside valid Bank Account selections. Verify both preview and changed permissions before POST.
- [x] Repeat focused command; require green including stale generation, unavailable detail and reader isolation.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template python3 -m pytest -q frappe-apps/clinic_ui/tests deploy/clinic-site-template` once after reconciliation. Require independent review, inspect skips and diff, commit by path and push branch.

### Task 2: Verify authorized release

- [ ] Verify backup checksums and exact candidate before switching UAT; confirm roles and freshness against current state.
- [ ] Check preview and reconcile 24 December 2026 independently. Stop on prior coverage, pending intent, unexpected baseline or uncertain result.
- [ ] Publish once when authorized. Verify generation 2 West THB 500, outstanding 0, unchanged 22 December, no 23 December publication; check Manager TH/EN desktop/mobile and no extra ledger entries.

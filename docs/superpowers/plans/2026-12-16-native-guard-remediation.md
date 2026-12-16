# Native guard remediation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let staff complete approved workflows without accidental name-based denials or lifetime test quotas.

**Architecture:** Frappe remains the authorization and transaction authority. Workspace selection is not an assignment; preserve exact assignable mappings and dedicated flows.

**Tech Stack:** Frappe 16, ERPNext, Marley, Clinic UI, Python, React.

**Spec:** `docs/superpowers/specs/2026-12-14-frappe-staff-access-design.md`, amended by the owner's decision to keep the existing REC mapping, including Healthcare Administrator.

## Global Constraints

Only existing UAT 18093, synthetic data, no Core edits, no production changes. No automatic grants, System Manager assignment, reuse of prior clinical writes, external dispatch, or uncertainty replay. User actions via real Clinic UI only.

## Review Focus

1. Test stale membership and unauthorized changes even when a name matches.
2. Verify explicit selection never adds sibling roles or discards unrelated grants.
3. Separate actual live paths from dormant pilot and fixture logic.
4. Verify duplicate protection still works after repeated valid operations.
5. Do not confuse a visible control with a committed result.

---

### Task 1: Staff

- [ ] Reproduce REC denial in `endpoints/owner_staff.py` and `runtime/frappe_gateway.py`; test exact assignment, unrelated mappings, field rights, changes in authority, and checked membership in `tests/unit/test_staff_access.py`.
- [ ] Align `runtime/staff_access.py`, creation freshness, directory, and target checks. Keep reviewed grants separate; verify native permissions and exact readback. Review legacy Admin separately.
- [ ] Exercise Owner create, sign-in, workspace, role edits and negative access on 18093. Check role profile, practitioner, multi-company and invitation rules separately.

### Task 2: Master and repeat operations

- [ ] Trace `core/write_budgets.py` consumers to installed endpoints. Test more than the previous limit and duplicate operation keys. Remove arbitrary ceilings, not durable receipts, locks, financial checks or reconciliation.
- [ ] Verify `endpoints/admin_write.py` and the actual clinical, stock and purchase routes with new distinct synthetic operations. Do not enable obsolete pilots.

### Task 3: Clinical, pharmacy and finance

- [ ] Inspect `endpoints/session.py`, `production_read.py`, booking and linked encounter gates against the native path. Test repeated allowed operations and denied cross-workspace access.
- [ ] Qualify purchase and transfer capabilities with ordinary staff. Confirm exact source and destination, quantities and native ledger effects.
- [ ] Replace unavailable billing only with native, side-effect-safe pricing and complete source membership. Verify one invoice, balance, payment and manager readback. Never infer a charge from UI or retry an uncertain posting.

For each change run focused regression checks, independent review, deploy reviewed artifacts to 18093, verify in Clinic UI and compare restricted native readback. Record unresolved blockers separately; commit and push reviewed milestones only.

# Native staff activation implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let authorized staff disable and re-enable an eligible account without losing history or repeating an uncertain write.

**Architecture:** Reuse exact User review and projection checks around native `User.save`. A separate authenticated read reports current state, never inferred from logout.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley 16.6.1, Python, React, TypeScript, pytest and Vitest.

**Spec:** [Native staff activation](../specs/2027-01-01-native-staff-activation-design.md)

## Global Constraints

Use the signed-in actor's native permissions, not a workspace or named role as authority.
No core edits, permission bypass, custom locks, direct SQL, role changes or automatic retries.
Only the original private UAT, synthetic staff, verified backups and Clinic UI business writes.

## Review Focus

1. Session deletion commits early: the User may remain enabled.
2. Concurrent target edits after logout must not be overwritten.
3. Lost actor authority or Company context must stop the write.
4. Response loss must lead to an independent read, not another save.
5. Re-enabling does not restore cleared notification preferences or transfer receipt ownership.

---

### Task 1: Native transition and review

**Files:** `frappe-apps/clinic_ui/clinic_ui/{api/owner_staff.py,endpoints/owner_staff.py,endpoints/staff_activation.py,runtime/staff_access.py}`, `frappe-apps/clinic_ui/tests/unit/test_staff_activation.py`.

**Interfaces:** GET `activation_options(user_id, enabled)` → `{userId,version,enabled}` (current state); POST `update_activation(userId,version,enabled)` requests the desired boolean. Independent GET `activation_status(user_id)` reports the current state after fresh authorization.

- [ ] Add `test_activation_after_logout` covering unchanged, stale and revoked targets, lost Company, and failed save after logout. Assert zero stale writes, one authorized save, no generic role/reset privileges.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_staff_activation.py` and confirm missing operation failures.
- [ ] Verify installed validation order and native freshness mechanism before enabling POST. Qualify an isolated User controller calling `super().validate()` once, with no global hook, override or monkeypatch. After validation, compare a fresh native ORM read with the original persisted snapshot and reauthorize actor, SID, CSRF, Company, permissions and protected links. Reuse `_activation_options`, `_propose` and `_require_readback`. Stop if freshness cannot be proven; never roll back to a savepoint invalidated by logout.
- [ ] Test unexpected commit, actor default loss, notification failure and asynchronous Contact effects. Hold live activation if the admin's defaults or unrelated records could change.
- [ ] Reproduce proxy identity and pending native Activity Log callbacks separately. Both must permit normal disable. Use the native validation boundary instead of inspecting frames or requiring empty callback queues. Preserve native callback execution, reject stale post-logout authority, and classify unexpected persistence as uncertain.
- [ ] Run the same tests plus `test_staff_access.py`; require all pass and independent review before committing.
- [ ] Activation follow-up: in `frappe-apps/clinic_ui/tests/unit/test_staff_access.py`, reproduce rejection of benign `Stock Manager` and admin-labelled roles for both directions. Keep protected identity, native User administration effects, share-only and profile-edit denials covered.
- [ ] In `frappe-apps/clinic_ui/clinic_ui/runtime/frappe_gateway.py`, remove substring classification only for activation; retain exact protections and native authorization. Run the staff suites and independent review before inclusion with the lazy-connection correction.
- [ ] On UAT, review eligibility separately from a write. Do not reuse a spent request or assume that Frappe clears every session. Require complete session reconciliation for acceptance.

### Task 2: Confirmation and recovery

**Files:** `app/src/transport/native/owner-staff{,.test}.ts`, `app/src/features/owner-staff/{OwnerStaffPage.tsx,StaffActivation.tsx,StaffActivation.test.tsx}`, `app/src/i18n/catalog/{th,en}.json`.

**Interfaces:** Consume Task 1 responses; bind actions to current actor, target and revision.

- [ ] Test `expect(updateActivation).toHaveBeenCalledTimes(1)` after double click, lost response and status recheck. Cover denied review, account switch, disabled account, failed read and notification warning in both languages.
- [ ] Run `pnpm --filter @clinic/app test src/features/owner-staff/StaffActivation.test.tsx src/transport/native/owner-staff.test.ts` and confirm failures.
- [ ] Add authorized review and explicit confirmation. Show logout and notification effects. Recheck independently on success or uncertainty; keep unresolved actions read-only. Never show another account's result.
- [ ] Repeat focused tests and app typecheck. Review and commit only verified changes.

### Task 3: Private UAT acceptance

**Files:** `docs/assessments/2027-01-01-native-receiving-and-cashier.md`.

- [ ] Verify candidate tests and native build, reconcile with the deployed tree and obtain independent release review. Verify backup and service health before cutover.
- [ ] Use separate confirmed actions and backups. Check synthetic collector status, sessions, User audit, roles, preferences and Company before and after disable. Check peer access to historical receipts and unchanged ledgers. Re-enable only after reconciliation, then verify again.
- [ ] Stop on unknown state; never repeat the original action. Record observed limits and push reviewed evidence without secrets.

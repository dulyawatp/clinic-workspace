# Ordinary Reception Native ACL Parity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Define the supported native Patient permission profile for a later ordinary Reception Tx B fence, without making any request call it.

**Architecture:** Add a separate ordinary ACL predicate beside the historical U1 predicate. Compare the current locked custom overlay against the applicable effective cached and uncached native grants, refuse unproved restriction shapes, and check the evaluated actor permissions. Keep it inert until a later caller can prove lock order, connection, and exact operation.

**Tech Stack:** Existing Clinic UI Python/Frappe v16 adapter and MariaDB native ACLs.

**Spec:** `docs/superpowers/specs/2026-12-06-add-patient-ordinary-reception-design.md`

## Global constraints

- No connection to an HTTP handler, port, capability or gate. No contract change to U1, status, or the just-added candidate binder.
- Supported profile only: exactly one level-0 non-owner Create-only applicable row for the bound native REC role, one level-0 non-owner Read-only applicable row for `Clinic Reception Patient Reader`, zero other applicable grants. Nonempty custom overlay only, no standard DocPerm fallback.
- No permission bypass, global cache flush, generic administrative profile, `set_user`, native grant or live site change.
- These are code/test-double checks, not proof of native transaction, empty-range locks, site changes or concurrent revocation. No activation here.

## Review focus

- Stale positives from framework roles, cached metadata or request-local role cache must not grant authority.
- Automatic native roles are not assignable approval; their applicable ACLs still must count in the grant comparison.
- A lock failure, overflow, malformed native data, owner restriction, User Permission or direct/everyone Patient share is a refusal, not an opportunity to relax scope.

### Task 1: Inactive current ACL predicate

**Modify:** `frappe-apps/clinic_ui/clinic_ui/runtime/patient_registration_authority.py`.

**Test:** `frappe-apps/clinic_ui/tests/unit/test_patient_registration_authority.py`.

**Interface:** `ordinary_patient_acl_current(gateway, *, actor, locked_roles, create_role) -> bool`. Caller will prove the exact current browser actor and lock User/Has Role in Tx B. Refuse bad actor or role shape, mismatch with current native session, owner-only role shape or privileged actor; require bound REC Create role and Reader in direct roles, with no use of automatic framework roles as matched REC. Compare direct nonstandard roles to `frappe.get_roles(actor)` after removing automatic roles; include the full effective role set in the grant predicates so automatic grants cannot disappear.

Reuse the pinned existing locking-read primitive. Order: actor User Permission, direct Patient DocShare, everyone Patient DocShare, then exact Patient Custom DocPerm. Refuse relevant restriction rows and nonempty native User Permission cache. Maintain the existing bounded ACL limit and reject malformed or overflowing results. Compare the exact expected applicable grant multiset with the locked custom rows and both `frappe.get_meta("Patient", cached=False)` and cached metadata. Refresh only `(Patient, actor, bool(is_owner))` entries in `frappe.local.role_permissions`; require both recomputations to be stored at their exact keys, uncomplicated native Read/Create and no owner-derived permissions or additional authoring. Native `has_permission(..., ptype="create", user=actor)` remains only a precheck; exact native `doc.insert` belongs to later wiring. Exit `False` on any failure.

- [ ] Red: successful exact overlay with standard roles but no extra standard-role grant, exact lock order/limits and actor-local cache refresh. Refuse stale framework role after direct Has Role loss, conflicting fresh/cached ACL, permission/share results, custom-overlay omission, duplicate/extra or malformed grant, owner-only/elevated permission, nowait failure, and native Create denial. Verify U1 existing tests still pass.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_patient_registration_authority.py` before code. Inspect failure against missing ordinary behavior.
- [ ] Implement the predicate without altering the U1 predicate, site gate, or any loading or dispatch path.
- [ ] Run the authority file and `test_patient_registration_gate.py`, `test_patient_registration_port.py`, `test_patient_registration_transaction.py`, `test_patient_registration_dispatch.py` from the same unit directory. Record exact future-native blockers and verify there is no caller in active runtime.

**Follow-up prerequisite:** Verify installed metadata shape, actual connection and empty-range locks, operator drain rules and native session-revocation limits on a pinned synthetic no-DML profile before enabling ordinary writes. Write activation also depends on exact effect and callback profile, duplicate generation acknowledgement and status-only recovery.

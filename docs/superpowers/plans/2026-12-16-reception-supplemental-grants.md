# Reception supplemental grants Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let authorized staff explicitly grant Patient Read and/or Create to an existing Reception user.

**Architecture:** Keep the existing reviewed additive workflow and full release evidence. Derive exact permitted keys from the target at every trust boundary, not from client choices.

**Tech Stack:** Frappe 16.54.0, Python, React, TypeScript.

**Spec:** `docs/superpowers/specs/2026-12-16-reception-supplemental-grants-design.md`

## Global Constraints

Existing UAT 18093 only. No auto-grants, Core edits, patient list, direct API writes, worker startup or replay. All backend paths relative to `frappe-apps/clinic_ui/clinic_ui`.

## Review Focus

Old catalog compatibility; alias and extra-role rejection; tampered receipt; drift after review; selection never implies another grant.

---

### Task 1: Catalog and target policy

- [ ] Reproduce missing Creator in `tests/unit/test_owner_clinic_role_assignment.py`. Test both exact releases, extras, malformed flags, aliases and unrelated roles.
- [ ] `core/owner_clinic_role_assignment.py`: preserve default `release_catalog_definition()`, add keyword `include_creator=True` and `REC_PATIENT_CREATOR` from `core/patient_registration_roles.py`. `release_catalog_matches` accepts either exact definition only.
- [ ] `assignment_allowed_keys(roles, catalog)` returns a frozenset: HA plus zero to two supplements in new release → Reader/Creator only; ordinary roles → old keys intersect catalog; invalid HA → empty. Independently require unique exact REC binding at target gates. Preserve default protected target behavior.
- [ ] Verify `python3 -m pytest -q tests/unit/test_owner_clinic_role_assignment.py` from backend root and commit scoped paths.

### Task 2: Evidence and dispatch

- [ ] Test marker/catalog mismatch and post-lock changes in `test_owner_assignment_site_policy.py` and `test_owner_assignment_freshness.py`. Check stale membership and injected allowed keys in `test_owner_assignment_gateway.py` and `test_owner_clinic_role_grant_confirmation.py`.
- [ ] Bind exact opted-in definitions in `runtime/{owner_assignment_site_policy,frappe_gateway,owner_assignment_freshness}.py`. Check HA only as an existing target, not as a new grant. Exclude supplemental names from primary and generic mappings.
- [ ] In `endpoints/owner_staff.py` and `runtime/owner_assignment_gateway.py` use the Task 1 helper at offer, issue, receipt check and locked confirmation. Preserve full catalog, exact allowed set, single-use and uncertain outcomes.
- [ ] Run `python3 -m pytest -q tests/unit -k 'owner_assignment or owner_clinic_role'`, inspect failures and commit scoped paths.

### Task 3: Reviewed editor

- [ ] Reproduce missing independent Creator checkbox using the existing reviewed editor tests in `app/src/features/owner-staff/`.
- [ ] Recognize the stable key in `StaffRoleEditor.tsx`. Verify both start unchecked, each can be selected alone or together, and no request precedes explicit confirmation.
- [ ] Run `npm test -- src/features/owner-staff/` and commit scoped paths.

### Task 4: Integration

- [ ] Independently review changes, run backend unit suite, typecheck and `npm test -- --maxWorkers=1`. Check UAT receipt lifecycle, installed effects, hooks and private release evidence before activation.
- [ ] Verify Owner grants both once via Clinic UI, exact three memberships and fresh REC login. Verify registration form and one synthetic registration with scoped readback. Stop on any uncertain result.

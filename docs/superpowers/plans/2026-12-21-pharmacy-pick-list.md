# Pharmacy Pick List Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the prescription link on Pick List Item available only through an explicit native role choice.

**Architecture:** Use the existing checked supplemental assignment catalog and native Custom DocPerm. The field is optional, no synthetic user restrictions or application permission engine.

**Tech Stack:** Native Frappe 16, ERPNext 16, Python and React/TypeScript.

**Spec:** [Pick List design](../specs/2026-12-21-pharmacy-pick-list-design.md)

## Global Constraints

Exact `PHA_PICK_LIST_LINK` → `Clinic Pharmacy Pick List Link`, desk_access 0.
Pick List L0 if_owner Read and L2 Read/Write only. New trailing
`include_pick_list_link=False` follows `include_own_medication_submitter`.
Keep every historical release and default unchanged. No Patient Reader,
automatic enrollment, workspace grant, test guard or Core change.

## Review Focus

- Old catalogs must not implicitly authorize the new option.
- Unrelated level-two fields must not gain access.
- Preserve all four standard Pick List permission rows and reject malformed flags.
- Reject assignment without existing Stock Manager.
- Explain that the field is visible on all accessible Pick Lists.

---

### Task 1: Native assignment

- [ ] Extend `frappe-apps/clinic_ui/tests/unit/test_owner_clinic_role_assignment.py`
  and `test_owner_assignment_gateway.py`: `assert len(catalog) == 26`, missing
  dependencies, workspace denial, exact rights, and prior catalog tests.
- [ ] Run focused pytest before and after extending `clinic_ui/core/policy.py`,
  `core/owner_clinic_role_assignment.py` and `runtime/frappe_gateway.py`.
  Require a separate Pharmacy choice; retain other roles.

### Task 2: Checked site configuration

- [ ] Test `deploy/clinic-site-template/test_validate_manifest.py` and
  `test_provision_pharmacy_pick_list_link.py` before adding the key to
  `manifest.json` and `validate_manifest.py`.
- [ ] Implement `reconcile_pick_list_link(frappe, *, apply=False)` beside
  `reconcile_dispensing_link` in `provision_pharmacy_payment_selector.py`.
  Require exact field metadata and level surface, prior ACLs, checked inserts,
  binary flags before/after, no enrollments, rollback on drift. Run focused
  pytest and document installation in `README.md`.

### Task 3: Owner disclosure

- [ ] In `app/src/features/owner-staff/StaffRoleEditor.test.tsx` assert
  `expect(option).not.toBeChecked()` and verify bilingual disclosure.
- [ ] Extend `StaffRoleEditor.tsx` and `app/src/i18n/catalog/{th,en}.json`.
  Run `npm test -- StaffRoleEditor` from app before and after.
- [ ] Review, run backend/deployment and frontend suites, typecheck/build,
  then commit and push only reviewed paths.
- [ ] Separately back up UAT before field installation and role changes.
  Verify exact ACLs, role membership via Owner UI, field visibility and
  no stock/ledger change before implementing the preparation writer.

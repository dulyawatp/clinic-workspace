# Pharmacy medication catalog implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let Pharmacy create an orderable synthetic medication with one linked stock Item and a selling price, then prove the Doctor can find the pair.

**Architecture:** Pharmacy was selected over Clinic Admin. Use the existing native product transaction and Clinic UI; do not repurpose the purchase receipt or treat catalog setup as dispensing. Owner selects independent native role supplements, never a permission bundle implicit in workspace membership.

**Tech Stack:** Frappe 16.54.0, ERPNext 16.52.1, Marley 16.6.1, React/TypeScript.

**Spec:** [Marley prescribing](../specs/2026-11-29-doctor-marley-prescribing-design.md) and the approved Pharmacy option for 18093.

## Global Constraints

- Only original UAT 18093, after backup. No production changes, no direct transaction writes or impersonation. Use exact synthetic staff only.
- Retain native ACLs, CSRF, session and site scope. No shared role expansion, new access layer, patient-history rights for Pharmacy, or automatic retry.
- Reuse `clinic_ui.api.inventory.product_setup_options` and `create_product` and the existing `ProductInput` and `ProductReceipt` wire contracts.

## Review Focus

- Old reviewed-assignment receipts remain valid; no supplement selected implicitly.
- Doctor has an existing practitioner link and may have User Permissions; neither may change.
- A duplicate code must not create a second price or medication.
- Stale session or lost response cannot publish success or trigger automatic resubmission.
- Successful catalog creation changes neither stock nor clinical or accounting records.

### Task 1: Pharmacy medication setup

- [ ] In `app/src/features/pharmacy/NativeInventoryPage.test.tsx` or adjacent inventory integration tests, demonstrate that an authorized Pharmacy user cannot currently open medication setup. Test unavailable options, stale session, duplicate code and uncertain outcomes.
- [ ] In `NativeInventoryPage.tsx` and `ProductSetup.tsx`, expose medication setup beside the stock action, without placing it in the receive flow. Use the existing product transport and Thai/English copy. Preserve purchase-only setup. Show success only for the matching medication receipt.
- [ ] Run the targeted inventory and product tests from `app`, typecheck, then verify browser states and focus order independently. Commit only reviewed paths.

### Task 2: Native optional grants

Use `include_medication_catalog=True` only on top of `include_cashier_posting=True`. Keep every historical release; add this exact 23-key release. Keys below have non-Desk, level-zero rights, one per role. Roles start with `Clinic Pharmacy ` for `PHA` or `Clinic Doctor ` for `DOC`, followed by the exact suffix.

| Key | Suffix | DocType | Only right |
|---|---|---|---|
| PHA_ITEM_CREATOR | Item Creator | Item | create |
| PHA_ITEM_PRICE_CREATOR | Item Price Creator | Item Price | create |
| PHA_PRICE_LIST_READER | Price List Reader | Price List | read |
| PHA_MEDICATION_READER | Medication Reader | Medication | read |
| PHA_MEDICATION_CREATOR | Medication Creator | Medication | create |
| PHA_MEDICATION_WRITER | Medication Writer | Medication | write |
| PHA_MEDICATION_CLASS_READER | Medication Class Reader | Medication Class | read |
| PHA_DOSAGE_FORM_READER | Dosage Form Reader | Dosage Form | read |
| DOC_MEDICATION_READER | Medication Reader | Medication | read |
| DOC_ITEM_READER | Item Reader | Item | read |

Doctor is the existing Physician in the production map, not a new generic assignable workspace. Preserve the existing practitioner and scoped User Permission. No change to the default release.

- [ ] Add failing coverage to `frappe-apps/clinic_ui/tests/unit/test_owner_clinic_role_assignment.py` for exact Doctor/Pharmacy targets, unrelated members, historical catalog releases and independent optional selection.
- [ ] Extend `clinic_ui/core/owner_clinic_role_assignment.py`, `policy.py` and corresponding `deploy/clinic-site-template` provisioning and manifest checks. Pharmacy: Item Create, Item Price Create, Price List Read, Medication Read/Create/Write, Medication Class Read, Dosage Form Read. Doctor: Medication Read and Item Read. Keep every right independent; no shared grants or prescription history for Pharmacy.
- [ ] Test `app/src/features/owner-staff/StaffRoleEditor.tsx` for separate choices, exact permissions, no implicit additions. Run focused tests before combined backend/deployment and frontend checks, independent review and commit.

### Task 3: UAT evidence

- [ ] Before changing UAT, verify revision and current appointments, backup and check hashes, capture native role membership, Item and Medication counts and ledger baseline.
- [ ] Apply reviewed optional roles via authenticated Owner UI only to the approved synthetic users. Reconcile every prior permission, user role, practitioner link and User Permission.
- [ ] Pharmacy submits one synthetic product via Clinic UI. Check exactly one Item, one orderable Medication, one linked row and one selling Item Price. Confirm zero stock and ledger changes. On unclear response reconcile first, never resubmit automatically.
- [ ] Verify the linked pair from an authorized Doctor encounter without saving an order. Neither this nor invoiced quantity proves physical dispensing.

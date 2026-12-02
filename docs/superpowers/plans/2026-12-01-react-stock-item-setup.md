# React Stock Item and Batch Setup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let enrolled Pharmacy users set up purchase stock items and batches in React, then continue receiving without Desk or a manual API call.

**Architecture:** Keep stock Item creation separate from the selling-product and receipt endpoints. Reuse the native Batch create and exact readback flow behind a create-only capability; provision a distinct supplemental native role without changing workspace matching. The existing receipt draft stays mounted during setup.

**Tech Stack:** React, TypeScript, Zod, Vitest, Frappe/ERPNext native documents and permissions, Python unittest, Playwright.

**Spec:** `docs/superpowers/specs/2026-12-01-react-stock-item-setup-design.md` (approved React flow and default create-only Pharmacy permission).

## Global Constraints

- No opening stock, selling price, serial tracking or automatic batch creation. Never silently convert an existing Item or alter a posted receipt.
- Added permission is **Create on Batch only** for enrolled Pharmacy. No Write, Delete, role management, newly inferred workspace, or changes to shared ERPNext roles.
- Use strict selected PHA, authenticated current session, CSRF, native document and field authority, and plain native persistence. No privileged bypass, raw API step for staff, or business write at read time.
- Keep broader `clinic_ui_receipt_batch_master_write_enabled` off on UAT. No new site or warehouse. Live grants, site flags, and rollout require a reviewed exact-target preflight.

## Review Focus

- A lone supplemental role must not qualify someone for Pharmacy; adding a native permission row must not remove existing Batch grants (Task 1).
- Create enabled with master write disabled must not expose expiry correction or delete (Task 2).
- An uncertain Item/Batch create must recover by exact read, not send a second create (Tasks 2–3).
- Posted/working receipt data and quantities must not change while creating an Item or Batch (Tasks 3–4).
- Existing stock and ordinary React product setup must still behave as before (Task 4).

### Task 1: Provision a create-only Pharmacy default

**Files:** `deploy/clinic-site-template/{manifest.json,validate_manifest.py,test_validate_manifest.py,README.md}`, new `deploy/clinic-site-template/provision_pharmacy_batch_create.py` and sibling test, `frappe-apps/clinic_ui/clinic_ui/{core/admin_contract.py,endpoints/admin_write.py}`, and their existing tests. The current `runtime/frappe_gateway.py:10238` Owner role editor is intentionally limited to REC/CAS; do not broaden it as part of this task.

- [ ] Write tests that the supplemental `Clinic Pharmacy Batch Creator` role is included only in the vetted PHA staff-provisioning payload, never in `clinic_ui_production_role_map` or `core/policy.py` workspace matching. Reject that role as a mapping for any workspace. Test idempotent permission provisioning, preservation of all prior effective permissions, and refusal if an identically named role already carries unexpected permissions. Create a live reconciliation report with no mutation as its default.
- [ ] Run the template and app admin/enrollment focused suites to see the new cases fail. Inspect the pinned Frappe `DocPerm` versus `Custom DocPerm` replacement behavior before implementing; use the supported native overlay path and validate equivalent effective access before/after except for precisely Batch Create.
- [ ] Keep the primary role map unchanged. Extend the reviewed default template with the supplemental PHA role and create-enabled setting; require successful native role validation before applying it to newly provisioned PHA staff. For existing UAT, use an explicit exact enrolled PHA target proposal with before/after effective permission checks, not a global synchronization or new admin access surface. Do not run this against any site in implementation.
- [ ] Run `python3 -m unittest discover -s deploy/clinic-site-template -p 'test_*.py' -q`; from `frappe-apps/clinic_ui` run `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.unit.test_admin_contract tests.unit.test_production_enrollment -q` plus any touched admin write module. Review and checkpoint before handing off.

### Task 2: Split Batch create from broader master writes

**Files:** `frappe-apps/clinic_ui/clinic_ui/endpoints/receipt_batch_master.py`, `frappe-apps/clinic_ui/tests/unit/test_receipt_batch_master.py`.

- [ ] Test `clinic_ui_receipt_batch_create_enabled: true` with broader flag absent/false: ordinary enrolled PHA with native read/create can list and create a manually named compatible Batch, cannot delete or edit expiry. Test native create denied, field denial, other workspace, stale session/CSRF, nonliteral config, restricted Batch mode, and lost-response exact recovery. Preserve old broader-flag compatibility independently.
- [ ] Run `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.unit.test_receipt_batch_master -q` from `frappe-apps/clinic_ui`; confirm RED, then implement action-specific capability checks using existing `_can_create`/native insert/readback. Do not add a new RPC, change delete authorization, or make existing Receipt Save create a Batch.
- [ ] Rerun the focused suite plus `tests.unit.test_native_purchase_receipt_lots` and `tests.unit.test_whitelist_surface`; verify GREEN and checkpoint.

### Task 3: Add explicit purchase stock Item creation

**Files:** `frappe-apps/clinic_ui/clinic_ui/{api/inventory.py,endpoints/inventory.py,runtime/frappe_gateway.py}`, sibling unit `frappe-apps/clinic_ui/tests/unit/test_inventory_stock_item_setup.py`, existing whitelist test, new typed `app/src/transport/native/stock-item-setup.ts` and colocated test.

- [ ] Add POST-only `stock_item_setup_options({})`, `create_stock_item({code,name,group,uom,tracking,track_expiry})` and `stock_item_setup_status({code})` within `clinic_ui.api.inventory`. `tracking` is `ordinary` or `batch`; `track_expiry` is an explicit boolean, false for ordinary. Return only exact visible `{code,name,group,uom,tracking,track_expiry}` for a supported record, null for an authoritative exact miss. Options return native authorized groups and UOMs with create capability. Pin tests for native field/link perms, zero stock/price/side writes, duplicate/uncertain states, strict input and opt-in `clinic_ui_purchase_stock_item_create_enabled`.
- [ ] Confirm RED; implement the strict Item create with native defaults/validation and exact readback after insert. Review native Item naming and create-only role behavior on the pinned ERPNext release rather than reusing the existing selling-product persistence. Do not require a selling price, create a Batch implicitly, or offer retroactive tracking conversion. Validate all transport snapshots and treat mismatch as uncertain, never retry automatically.
- [ ] From `frappe-apps/clinic_ui`, run `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.unit.test_inventory_stock_item_setup tests.unit.test_inventory_product_setup tests.unit.test_whitelist_surface -q`; run `pnpm --filter @clinic/app test src/transport/native/stock-item-setup.test.ts` and checkpoint the reviewed GREEN.

### Task 4: Connect Stock items and Receive, then verify

**Files:** `app/src/features/pharmacy/{NativeInventoryPage.tsx,NativeDeliveryWorkspace.tsx,NativeStockItemSetup.tsx,NativeStockItemSetup.test.tsx,NativeInventoryPage.test.tsx,NativeDeliveryWorkspace.test.tsx}`, scoped CSS and `app/src/i18n/catalog/{en,th}.json`, `app/e2e/native-delivery-receipts.spec.ts`.

- [ ] Mounted RED: **New stock item** goes through the same setup component from both views; hidden without native capability. **Ordinary** and **Batch-tracked** select exact verified outcomes. **Add batch** starts the existing native Batch UI only after a verified tracked Item exists and create is granted. Denials or uncertain outcomes preserve entered values and receipt rows; no implicit create, receipt write or post.
- [ ] Implement a contained React setup dialog using the existing stock list and receipt design. Return focus and refresh the authorized exact item/lot after verified create; do not replace unrelated draft rows or activate posting. Keep translations and keyboard/touch behavior.
- [ ] Run focused React/Vitest and mocked Chromium proof of stock Item → explicit batches → mixed receipt → reopen → revise → review → one post. Reconcile lanes and run settled Python, TS, native build and diff checks. Capture the new source, candidate build and rollback. Separately verify actual native permissions, signed-in behavior, zero setup ledger effects, and the one previously approved synthetic UAT post with exact SLE/GL/Bin readback. No Desk or manual API step for the person doing setup.

# Medication lot setup implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Pharmacy can create a new medication with ordinary, lot-only or expiring stock.

**Architecture:** Extend the current authorized product options and creation transaction. Persist tracking on Item before Marley links it; leave physical lot creation to receipt.

**Tech Stack:** ERPNext 16.52.1, Frappe 16.54.0, Marley 16.6.1, React, Zod, pytest and Vitest.

**Spec:** `docs/superpowers/specs/2026-12-24-medication-lot-setup-design.md`

## Global Constraints

No automatic Batch creation, stock movement, new privileges, SQL, locks, settings changes, or replay.
Preserve ordinary creation, native validation, existing medicine links and private UAT boundaries.

## Review Focus

- Missing capability must leave ordinary creation usable.
- Disabling expiry must omit shelf life, not send stale data.
- Revocation or changed Stock Settings must block tracked writes.
- Duplicate code and late failure must not leave partial catalog records.
- Lost responses must never lead to automatic resubmission.

### Task 1: Native creation

**Files:** `frappe-apps/clinic_ui/clinic_ui/endpoints/inventory.py`, `frappe-apps/clinic_ui/clinic_ui/runtime/frappe_gateway.py`, `frappe-apps/clinic_ui/tests/unit/test_inventory_product_setup.py`.

- [ ] Test ordinary inputs, lot only, expiry with integer shelf life, unauthorized fields, changed settings, duplicate code, and failed readback. Assert `item.has_batch_no == 1`, `item.has_expiry_date == 1`, `item.shelf_life_in_days == 365` for the expiring fixture only.
- [ ] Run `PYTHONPATH=frappe-apps/clinic_ui python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_inventory_product_setup.py` and confirm missing behavior fails.
- [ ] Extend `_options(gateway, include_medication)` with `batch_tracking_available` and `expiry_tracking_available` from native settings and field rights. `create_product(gateway, payload, csrf_token)` accepts ordinary payload unchanged, medication-only `has_batch_no: true`, or additionally `has_expiry_date: true` and `shelf_life_in_days: int`. Recheck before insert.
- [ ] In `create_inventory_product(self, payload, currency)` persist enabled fields at insert, verify native Item and linked Medication after save, allow failures to roll back. Keep existing receipt shape.
- [ ] Repeat pytest expecting green; review native transaction and permission boundaries before commit.

### Task 2: Form and acceptance

**Files:** `app/src/transport/native/product-setup.ts`, `app/src/features/pharmacy/{ProductSetup.tsx,NativeInventoryPage.test.tsx,product-setup.css}`, `app/src/i18n/catalog/{th,en}.json`.

- [ ] Test the three payloads, unavailable controls, clearing dependent values and uncertain results. After unchecking expiry assert `expect(body).not.toHaveProperty("shelf_life_in_days")`.
- [ ] Run `pnpm --filter @clinic/app test src/features/pharmacy/NativeInventoryPage.test.tsx` expecting missing controls to fail.
- [ ] Extend `ProductSetupOptions` and `ProductInput` per Task 1. Default missing capabilities to unavailable. Show native dependencies and explain that actual lot details belong at receipt. Reuse the existing write latch.
- [ ] Repeat focused tests, run app typecheck, full app tests and native build plus backend suite. Independently review, commit by path, push the feature branch only.
- [ ] After verified backup on approved private UAT, check TH/EN desktop/mobile and use new synthetic staff-created data. Verify one linked Item/Medication/price, no Batch or stock posting at setup, then test receipt and dispensing separately. Never reuse the original race drafts.

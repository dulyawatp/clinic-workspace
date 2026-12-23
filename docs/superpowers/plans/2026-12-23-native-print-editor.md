# Native print editor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let Clinic Admin create, rearrange, save and reopen a native Clinical Note layout in Clinic UI.

**Architecture:** React edits Frappe's section/column/field tree. A narrow ADM adapter uses native Print Format permissions and draft/apply methods. No replacement PDF engine.

**Tech Stack:** React 18, TypeScript, dnd-kit, Frappe 16, Vitest, pytest.

**Spec:** [Approved Option B and editor boundaries](../specs/2026-12-23-native-print-editor-design.md)

## Global Constraints

Existing worktree and UAT only. No Desk dependency, patient lookup for preview, new grants, SQL, permission bypass, core edits, or business write replay. Do not modify legacy formats or issued documents.

## Review Focus

1. Moving into an empty column must not duplicate or lose a field.
2. Repeated identical text blocks must remain independently selectable.
3. An unsupported native layout must not be silently rewritten.
4. Stale revisions and lost responses must not overwrite drafts.
5. Preview must not use real clinical data or imply PDF success.

---

### Task 1: Native contract and layout operations

**Files:** `app/src/features/admin/print-layout.ts`, `app/src/features/admin/print-layout.test.ts`, `frappe-apps/clinic_ui/clinic_ui/core/print_layout.py`, `frappe-apps/clinic_ui/tests/unit/test_print_layout.py`.

- [x] Pin the proven Thai heading and two Link columns as a shared synthetic fixture. Test `moveField(layout, from, to)` for reorder, empty target, cancellation and duplicate text; reject destructive column removal.
- [x] Run `cd app && npm test -- print-layout` and `python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_print_layout.py` with project PYTHONPATH; confirm missing implementations.
- [x] Implement native layout parsing and serialization. Keep drag IDs outside persisted JSON. Reject unsupported syntax without changing it. Live metadata checks belong to Task 2, not the pure parser.
- [x] Verify both suites and round-trip through the installed Frappe serializer; review and commit.

### Task 2: Native storage and preview

**Files:** `frappe-apps/clinic_ui/clinic_ui/{api,endpoints,runtime}/print_layouts.py`, `frappe-apps/clinic_ui/tests/unit/{test_print_layouts,test_whitelist_surface}.py`, `app/src/transport/native/print-layouts{,.test}.ts`.

- [x] Verify installed Clinical Note Link types, targets, field read permissions and masking before returning or changing a layout. Do not fetch linked records.
- [x] Test permission denial, unknown fields, stale draft, foreign format type, ambiguous write and no persisted preview lookup. Run `python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_print_layouts.py` and `cd app && npm test -- print-layouts` red.
- [x] Implement search, load, create, save draft and apply using native permissions, revision and `format_data`. Return `{name, modified, format_data}` with explicit draft state. Use synthetic-only preview and no direct raw HTML injection.
- [x] Scope `hooks.py` and `runtime/print_layout_preview.py` to suppress native sample thumbnail creation for editor create/apply only. Verify with `test_print_layout_preview.py`.
- [x] Re-run focused tests plus whitelist and certificate regressions. Verify only explicit apply changes the published layout; review and commit.

### Task 3: ADM-03 editor and acceptance

**Files:** `app/package.json`, `pnpm-lock.yaml`, `app/src/features/admin/{AdminClinicalPage.tsx,PrintLayoutEditor.tsx,PrintLayoutEditor.test.tsx,print-layout-editor.css}`.

- [x] Test add/edit/move, Thai and English labels, keyboard and touch alternatives, preview, conflict, reload, and workspace change. Run `cd app && npm test -- PrintLayoutEditor` red.
- [x] Add compatible dnd-kit React packages in the app workspace. Mount lazily from ADM-03; wire explicit save/apply actions and native field search.
- [x] Run focused tests, typecheck, native build and full suites once after integration. Review UI at phone and desktop sizes. Commit and push reviewed changes on the feature branch.
- [ ] After verified UAT backup, use synthetic staff UI to save and reload a new layout. Compare native serialized fields/order without loading any real sample record. Qualify Chromium and Thai PDF separately before enabling clinical issuance.

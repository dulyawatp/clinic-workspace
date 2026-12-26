# Duplicate Applied Layout Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Start an independent copy of the applied version from the template list only.

**Architecture:** Read the authorized source on demand, not through the draft-first editor. Reuse the new-format preview and explicit create path.

**Tech Stack:** Frappe 16.54.0, Python, React, TypeScript, Zod, pytest, Vitest.

**Spec:** [Duplicate applied layout](../specs/2026-12-26-duplicate-applied-layout-design.md)

## Global Constraints

Clinic Admin, native permissions and CSRF, TH/EN desktop and mobile. No site changes, automatic writes, activation, new permissions or custom template engine.

## Review Focus

- Shared draft differs from applied data: copy only the applied fields.
- Missing or invalid applied data: no draft fallback.
- Read-only source: allow with Read and Create, refuse revoked access.
- Late or mismatched response: never populate the wrong form.
- Unconfirmed creation: no duplicate dispatch or recovery bypass.

### Task 1: Authorized applied read

Files: `frappe-apps/clinic_ui/clinic_ui/{api,endpoints,runtime}/print_layouts.py`,
`frappe-apps/clinic_ui/tests/unit/test_{print_layouts,whitelist_surface}.py`.

- [x] Add failing tests for the first three cases, exact payload, no writes and unchanged normal load. Run `PYTHONPATH=frappe-apps/clinic_ui:deploy/clinic-site-template python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/test_print_layouts.py` and confirm RED.
- [x] Implement POST `load_applied_layout({name}) → {name, format_data}`. Reuse `_authorize`, write availability, `can_create`, `_doc`, field checks and `_published`. Return no settings or draft. Re-run to GREEN.

### Task 2: List action and independent creation

Files: `app/src/transport/native/print-layouts{,.test}.ts`,
`app/src/features/admin/PrintLayoutEditor{,.test}.tsx`, `print-layout-editor.css`.

- [x] Test the five cases above, TH/EN list-only action, no edit action, blank title, source-free preview, one explicit create and unchanged source. Confirm RED with `pnpm --filter @clinic/app test src/transport/native/print-layouts.test.ts src/features/admin/PrintLayoutEditor.test.tsx`.
- [x] Add `loadAppliedPrintLayout(name: string, signal: AbortSignal)` with strict source/format checks. Reuse the new-form initializer without carrying source identity. Prevent stale requests from replacing a newer view. Re-run to GREEN.
- [x] Check narrow/wide views, run Clinic pytest, app tests, typecheck and native build. Review the combined diff independently, commit by path and push the branch only.

## Native acceptance after refactoring

Use an authorized Clinic Admin and a synthetic disabled template. Apply
text A, save a shared draft with text B, return to the list and duplicate.
Verify the new form and PDF show A, not B. Leave without creating and
confirm no new record. Repeat and create once under a new name. Verify
one disabled copy, unchanged source revision and draft B, no change to
the Clinical Note default, recipients or issued files. Check a user with
no Create permission cannot start a duplicate. This is separate from the
local presentation checks and unit tests.

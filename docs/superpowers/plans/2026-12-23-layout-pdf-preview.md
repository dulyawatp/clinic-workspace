# Layout PDF Preview Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Preview, download and open the current editor layout for printing without saving it.

**Architecture:** ADM-03 posts the validated layout to a read-only application operation. Native Frappe renders an unsaved fictional Clinical Note; the client owns one ephemeral PDF per preview.

**Tech Stack:** Frappe v16, Chromium, React, TypeScript, pytest, Vitest.

**Spec:** [Preview design](../specs/2026-12-23-layout-pdf-preview-design.md)

## Global Constraints

- No real samples, database staging, File, core patch, permission bypass, external font fetch, auto-save, auto-apply or issuance.
- Keep the canvas and existing draft semantics. Thai and English; 390×844 and 1440×1000.

## Review Focus

1. Unnamed layout: no stored format required or selected as fallback.
2. Static text alone: PDF unmistakably marked sample.
3. Changed revision or lost permission: no PDF returned.
4. Slow render followed by navigation: no stale preview or leaked object URL.
5. Unsupported inline viewer: user can still open or download the same bytes.

### Task 1: Native capability and endpoint

**Files:** `frappe-apps/clinic_ui/clinic_ui/{api,endpoints,runtime}/print_layouts.py`, `frappe-apps/clinic_ui/tests/unit/{test_print_layouts,test_whitelist_surface}.py`.

**Interface:** `clinic_ui.api.print_layouts.preview_pdf` POST `{format_data, name?, modified?}` using existing session epoch and CSRF handling. Return `application/pdf`, no-store; errors use existing safe envelopes.

- [ ] Prove named dirty and unnamed format rendering with synthetic values and bounded execution in the existing isolated UAT diagnostic setup. Verify extracted sample marker, two columns and no writes. Stop if native lookup requires a persisted substitute.
- [ ] Add failing tests for an incomplete revision pair, stale revision, revoked rights, unsafe fields, static-only sample marker and untouched original input. Run `python3 -m pytest -q frappe-apps/clinic_ui/tests/unit/{test_print_layouts,test_whitelist_surface}.py` with the project PYTHONPATH.
- [ ] Implement `preview_pdf(gateway, payload, csrf_token)` and its POST wrapper. Reuse `_parse`, scoped access, native metadata and permission checks. Render an in-memory copy with synthetic links, explicit sample marker and no letterhead. Verify safe text handling before passing content to Chromium.
- [ ] Rerun focused tests; verify no storage or sample fallback; independently review and commit the backend by path.

### Task 2: Transport and editor

**Files:** `app/src/transport/native/print-layouts{,.test}.ts`, `app/src/features/admin/PrintLayoutEditor{,.test}.tsx`, `app/src/features/admin/print-layout-editor.css`.

**Interface:** `previewPrintLayout(format_data: string, source: Pick<LayoutRecord, "name" | "modified"> | undefined, signal: AbortSignal): Promise<Outcome<Blob>>`.

- [ ] Write failing tests for explicit click only, current unsaved values, rejected HTML/error body, stale response, URL cleanup, failure preserving edits, viewer fallback and print/download without another request.
- [ ] From `app`, run `npm test -- src/transport/native/print-layouts.test.ts src/features/admin/PrintLayoutEditor.test.tsx` and verify the missing behavior fails.
- [ ] Follow `certificate-queue.ts` binary checks and existing layout session lifecycle. Implement the approved viewer states, labels and focus behavior using Impeccable and existing components.
- [ ] Repeat focused tests, typecheck and inspect both viewport sizes in Thai/English. Review and commit scoped changes.

### Task 3: Acceptance

- [ ] Run full backend/frontend checks and native build to a fresh output directory. Review independently and push only the feature branch.
- [ ] Back up the current renderer-enabled UAT stack before cutover. Preserve the existing icon, mounts, route and legacy PDF proof. Use new operational receipts.
- [ ] Verify with Clinic Admin over HTTPS: edit without saving, preview, open for printing, download, return and confirm edits. Compare PDF bytes and saved revision, draft, File and clinical document state. Report browser viewing separately from physical printing.

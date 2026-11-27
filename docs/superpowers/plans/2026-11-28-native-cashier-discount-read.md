# Native Cashier Discount Read Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a Cashier review the Doctor's posted discount from the native invoices page before collecting the balance.

**Architecture:** Add the existing posted-invoice detail view to the native outstanding invoice list, using the existing permission-checked `getNativePostedInvoiceDetail` reader. Keep it independent of invoice-submit authority; do not change the legacy lookup, payment endpoint, or permissions.

**Tech Stack:** React, native Frappe resource reads, Vitest/MSW.

**Spec:** Approved conversation design: display the posted discount read-only using native invoice read instead of a development-site-only lookup. Live verification is limited to the isolated `18092` candidate.

## Global Constraints

- No broadened grants, actor changes, new endpoint, proxy fallback, or writes during invoice review.
- Leave other sites, existing payment semantics, and unrelated worktree edits untouched.
- Live settlement is one synthetic THB 90 cash payment, only after the candidate and browser guard pass review.

## Review Focus

- CAS without invoice-submit capability still sees the posted discount; lookup must not call the legacy read method.
- A denied, mismatched, or obsolete response must not expose invoice details.
- The amount remains display-only, with no finance write.

## Task 1: Native posted details

- [ ] Add a regression in `app/src/features/finance/NativeCashierInvoicesPage.test.tsx`: native CAS selects a posted THB 100 invoice with THB 10 discount and THB 90 outstanding, receives native details using the selected ID, and sees display-only totals with submit capability disabled. Cover permission denial and stale/mismatched detail.
- [ ] Run `pnpm --filter @clinic/app test src/features/finance/NativeCashierInvoicesPage.test.tsx` and establish that the regression fails before implementation.
- [ ] Add the list-row action and cancellable detail loading in `app/src/features/finance/NativeCashierInvoicesPage.tsx`; reuse `getNativePostedInvoiceDetail(id, signal)` and the existing posted detail presentation from `finance-write.tsx`.
- [ ] Run the native Cashier and finance regressions, app typecheck, and native build. Commit only this verified change and the plan locally.

## Task 2: Disposable verification

- [ ] Publish only the verified Clinic UI build to the isolated `18092` deployment, preserving backend authorization, site, and volumes. Re-attest served bundle and relay.
- [ ] Run the guarded browser review without arming payment. Independently verify posted discount, exact THB 90 amount, and cleared review session.
- [ ] If every gate passes, allow one native Cash payment and reconcile receipt, exact Payment Entry, GL and payment ledger, zero outstanding, and no stock or email. Do not retry an uncertain write.

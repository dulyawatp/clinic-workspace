# Optional payment images Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a Cashier explicitly attach a private transfer slip or payment photo after receipt verification, without making either file a condition of receiving payment.

**Architecture:** Use a separate authenticated POST after the existing settlement transaction. Attach only to the caller's exact authorized submitted Customer Receive. Never treat images as settlement, change modes or references, or use them for dispensing.

**Tech Stack:** Frappe native File, Python, React, TypeScript, pytest, Vitest.

**Spec:** Both attachments are optional. Preserve existing single login and role boundaries. No public files, new grants, production activation, or test-specific rules.

## Global Constraints

Endpoint `clinic_ui.api.payment_evidence.attach` POST multipart, only `payment`, `invoice`, `kind` (`slip` or `photo`), `file`. JPEG/PNG only up to 5 MiB and site limit. Return only `{"message":{"state":"attached","kind":kind}}` upon success. File readers can include authorized Payment Entry readers; no new sharing. No automatic retries, raw errors, receipt numbers in URLs for upload, client filenames persisted, or logging evidence. No site, commits or delegation by writers. Report exact focused RED/GREEN commands and exits, paths and assumptions. Parent handles review, broad checks and push.

## Review Focus

Changed account, wrong payment or invoice, partial/uncertain writes, untrusted image content, accidental second payment.

### Task 1: Checked native attachment

**Files:** `frappe-apps/clinic_ui/clinic_ui/{api,endpoints}/payment_evidence.py`, `runtime/frappe_gateway.py` minimal dedicated native insert seam, `frappe-apps/clinic_ui/tests/unit/test_payment_evidence.py`, `test_whitelist_surface.py` exact new method and verb only.

- [ ] Test failures before File insert for wrong session/role/CSRF, impersonation, malformed multipart or duplicate keys, malformed content or excessive image dimensions, non-owner, permissions, stale status, wrong party, currency, company, allocation and invoice. Test native private insert and failures after insert.
- [ ] Run targeted pytest and verify RED. Implement strict production CAS selection with browser epoch and header CSRF, no-store and native permissions including readable unmasked fields. Check locked exact PE owned by actor with read/write; Customer Receive submitted, paid and received equal positive in same currency, single exact full allocation to submitted non-return same-company same-customer settled SI with read. No forced saves on PE. No payment mutations.
- [ ] Validate image by bounded decode (Pillow available in Frappe; cap 16M pixels, single frame). Verify persisted bytes against the original except for the site's native JPEG EXIF removal and orientation correction. Require the exact server-generated private path, including kind, opaque filename and real extension. Reject reuse of another path through native deduplication. Private native File on Payment Entry via ordinary checked insert, no bypass. Verify exact attachment, persisted privacy and read permission. Throw on all failures for framework rollback, no commit. No raw image response.
- [ ] Re-run focused tests plus whitelist; require GREEN. Parent reviews and commits.

### Task 2: Optional attachment UI

**Files:** `app/src/features/finance/NativeCashierPaymentPage.tsx`, new `PaymentEvidence.tsx` and focused tests there, `app/src/transport/native/payment-evidence.ts` and test, `app/src/i18n/catalog/{th,en}.json`, scoped CSS if needed.

- [ ] Test only approved receipt-ready state shows optional actions, no upload on selection, no mandatory input, explicit attach for each kind, invalid image size/type blocked, failed upload separate from payment, stale completion ignored.
- [ ] Run focused Vitest RED. Add small localized optional block outside settlement form, matching current design. Show privacy notice, accepted formats/size and independent per-kind state. No preview or persistent file details. One explicit POST per kind, disable after dispatch including uncertain responses. Cancel/clear selected files on hide/unmount/context or invoice change. Never replace receipt, enable payment again or block navigation.
- [ ] Use existing `frappeRequest`, CSRF, abort, scoped context, exact response validation. No direct generic upload, no new payment methods. Re-run focused tests GREEN. Parent reviews and commits.

### Task 3: Preserve receipt access for multi-role accounts

**Files:** `frappe-apps/clinic_ui/clinic_ui/endpoints/payment_receipt.py`, `frappe-apps/clinic_ui/tests/unit/test_payment_receipt.py`, `app/src/features/finance/{ScopedPaymentReceipt,NativeCashierPaymentPage}.tsx`, `app/src/transport/native/payment-receipt.ts`, adjacent tests and `app/e2e/native-payment-evidence.spec.ts`.

- [ ] Reproduce the missing scoped receipt request and verify mismatched Customer or company cannot expose the receipt or attachments.
- [ ] Recheck billing customer before receiving money. Validate the exact submitted Customer Payment Entry, invoice link and amount before showing optional actions. Preserve the original direct link for single-role sessions. Multiple workspaces require a fresh scoped CAS read in the active tab with native read, print and audit checks. No session identifier in the URL or fallback request.
- [ ] Show only validated receipt text in an isolated new tab after explicit click. A failed viewer never changes settlement. Verify synthetic narrow Thai and desktop English flows including no attachment at payment time, explicit upload and uncertain outcome.

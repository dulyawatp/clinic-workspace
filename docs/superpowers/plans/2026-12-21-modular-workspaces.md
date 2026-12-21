# Modular clinic workspaces Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One module per workspace, with direct navigation for existing multi-role accounts and an exact authorized prescription shortcut.

**Architecture:** Use negotiated native workspace selection, never combine frontend permissions. No SO dependency: the current workflow is Marley billing, payment before physical delivery. Earlier full-SO and partial-SO plans are superseded for integration, not historical evidence. Preserve one active role and native authorization.

**Tech Stack:** Existing app TypeScript, React and Vitest.

**Spec:** Approved separate modules, single login, contextual shortcuts only where the source and destination can both verify the exact case.

## Global Constraints

Paths relative to app/src. Use existing UI, translations and native session APIs. No new grants, server changes, writes, impersonation, persistent case IDs, URL or history state. No automatic pick or payment. Parent owns broad tests, review and commit; writers run focused RED/GREEN and report exact commands, paths and exits. No further delegation or site access.

## Review Focus

Revoked roles; wrong session; same SKU on different orders; hidden tabs; no false links from unpriced or unpaid snapshots.

### Task 1: Direct session transition

**Files:** app/SessionProvider.tsx and new app/workspace-switch.test.tsx only.

**Interfaces:** Add optional SessionContextValue.switchWorkspace(role: RoleCode, prescription?: {request:string;version:string}): Promise<void> and optional pharmacyTarget?: {request:string;version:string}, clearPharmacyTarget?: () => void.

- [ ] Test authenticated live eligible cross-workspace changes, exact confirmed role and same identity/epoch only, stale/denied selection, no-op inactive or same/unavailable. Test target only DOC→PHA, discard on identity/context change, hidden tab including during transition, and explicit clear.
- [ ] Run focused Vitest RED. Reuse chooseWorkspace selection internals, generation, loading, preferences (role only) and role home. No target persistence. Do not weaken chooser. Repeat GREEN.

### Task 2: Module navigation

**Files:** features/shell/Topbar.tsx, its focused test, scoped shell CSS and i18n/catalog/{en,th}.json only.

**Interfaces:** useSession().switchWorkspace?.(role) from Task 1. Other tasks own contextual links and use local bilingual copy.

- [ ] Test single-role unchanged, multi-role named direct destinations in workspace profile menu without duplicates, keep existing switch chooser and logout, no auto selection. Exercise accessible keyboard interaction.
- [ ] Run Vitest RED. Implement compact, responsive TH/EN menu matching existing shell. Repeat GREEN.

### Task 3: Verified prescription shortcut

**Files:** features/clinical/DoctorDispensingReview.tsx, features/pharmacy/{PharmacyPage,NativeAuthorizedOrders}.tsx, transport/native/authorizedOrders.ts and corresponding focused tests only.

**Interfaces:** Task 1 session fields. Use existing `review_order` POST request/version after successful PHA switch; compare exact identity/version and clear target. No new endpoint.

- [ ] Test recorded Doctor authorization and eligible PHA only, use fresh recorded version. PHA destination opens exact order through native review without loading lists, never falls back on mismatch. Cover denial, hide and close and no write.
- [ ] Run Vitest RED. Implement localized shortcut and targeted review using existing review path, hidden-tab clearing and session context. Avoid retaining identifiers beyond the review. Repeat GREEN. Do not infer payment or match by SKU.

### Task 4: Integration verification

- [ ] Verify direct selection and shortcut together, single-role behavior, offline browser at narrow and desktop widths, types, frontend suite and native build. Independently review before push.
- [ ] Cashier may navigate directly to Pharmacy home; do not invent an exact paid-case shortcut until the actual payment receipt and scoped order link are available. Never grant permissions or open the user's tester case to demonstrate navigation.

## Confirmed payment boundary

Both the bank-transfer slip and the payment-evidence photo are optional.
Neither is a prerequisite for recording a payment, printing its receipt or
determining settlement. A file alone is not proof of settlement. Keep native
payment references where required. Physical handover still requires verified
full settlement. Never re-submit a payment to attach a file. The existing
payment screen does not upload these files; a future attachment action must
be private, separately authorized and bound to the confirmed Payment Entry.

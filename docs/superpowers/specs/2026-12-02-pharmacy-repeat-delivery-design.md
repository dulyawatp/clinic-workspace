# Pharmacy repeat delivery posting

Status: revised with approval to rely on ERPNext’s native posting rules. This supersedes the independent stock-history proof in the original plan. UAT stays read-only; no actual posting, site setup, or release is authorized.

## Goal

An enrolled Pharmacy operator can receive the same item into the same warehouse again through the React **Receive stock** flow. A saved, eligible native Purchase Receipt shows **Review for posting**, including warehouse, per-item quantities and lot splits. It remains a draft until **Post receipt** is explicitly confirmed. Prior active stock history alone is not a blocker. Draft `MAT-PRE-2026-00010` is the read-only UAT witness of the missing capability, not a test fixture to change or post.

## Approaches

- **Use the existing guarded review and one native submit (selected).** Clinic UI checks the reviewed draft and its authority; ERPNext owns inventory, valuation, accounting, concurrent posting, and native validation.
- **Prove the stock history independently (superseded).** The earlier candidate reconstructs FIFO and requires transaction isolation it cannot establish through supported request hooks. Do not patch Frappe or bypass the safety gate while keeping that design.
- **Use the legacy Post action (rejected).** It does not implement the multi-item Purchase Receipt contract.

## Design and scope

- Keep the supported same-day, standalone native receipt shape: one supplier delivery note, one warehouse, complete allocations, multiple items and native lot splits. Preserve the native controller compatibility check, permissions, existing document scope, and attached-bundle edit limits. Do not add other document types, manual backdating, storage, settings, roles, or a second posting route.
- Bind the signed posting token to the reviewed receipt, line and bundle facts. Under existing receipt locks, check permission, uniqueness and token freshness before calling native submit once. Confirm the same submitted receipt and allocations before acknowledging success. Let native exceptions and post-readback mismatches abort the request; never retry a write automatically.
- Stock history alone neither blocks review nor changes the token. The app does not predict stock values, lock stock history, or promise that related stock stayed unchanged after review. ERPNext applies its ordinary stock, accounting, and concurrency rules, including any native repost behavior.
- After an uncertain result, allow only an exact, authorized read. A matching native submitted receipt may settle the duplicate-posting guard; this confirms document status, not independent Stock Ledger or GL reconciliation. Missing, cancelled, mismatched, or unauthorized results do not settle it. Keep posted receipts and **Batches & expiry** read-only.

## Acceptance and release boundary

- Verify locally with backend doubles and mocked Chromium. Do not start or configure a site, deploy, submit a receipt, post stock, change UAT configuration, or use rollback as a substitute for permission to write.
- Do not claim production verification from mock tests. Before release, seek separate authorization for a representative repeat receipt with the target ERPNext/Frappe versions, configuration and Pharmacy role in an approved environment. Check its receipt status, quantities, batches and ledger entries. Native concurrency and durable rollback are not established by mocks.

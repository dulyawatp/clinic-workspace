# Native Cashier invoice discount

**Superseded — do not implement this design.** See the [Doctor-issued invoice discount design](2026-11-26-doctor-issued-invoice-discount-design.md). The sections below describe the previous proposal.

## Goal

Let an authorized Cashier enter a fixed additional discount and see the reduced total calculated by ERPNext. Keep the existing `clinic_ui_invoice_discount_enabled` setting, including default-off behavior. Off or missing native support must not prevent ordinary undiscounted invoicing.

## Approach

Use stock ERPNext 16.52.1 Sales Invoice with `apply_discount_on = "Grand Total"` and `discount_amount`. Let the controller calculate totals and rounding on an unsaved invoice. Preview and submit use the same native inputs and calculation. Keep the current invoice preview response and discount control. Do not use a custom deductions child or implement tax, rounding, or ledger math independently.

Net Total would change the basis of the existing fixed deduction. Turning on the flag alone leaves discounts disabled because the current path expects a non-stock child table.

## Boundaries and evidence

- Preserve native authority, permission checks, pricing, validation, and accounting. Missing native configuration, metadata, or authority must not produce a discounted preview or dispatch.
- Verify local preview and submit parity, including native posted-fact checks, before presenting a candidate for rollout. If the installed contract cannot be met, stop rather than removing a postcondition or weakening authorization.
- `18089` means the synthetic loopback site only. After verifying the candidate, actor, and prerequisites and confirming the rollout scope, enable the existing setting and test one unsaved preview through Playwright MCP. No invoice or payment posting or permission widening. Do not touch production, `18088`, or existing SIT.
- Independently verify no Sales Invoice, Payment Entry, GL Entry, Payment Ledger Entry, Stock Ledger Entry, or Email Queue changes from preview, and verify the existing five appointments and linked patients remain unchanged. Keep evidence private. This is not installed posting acceptance.

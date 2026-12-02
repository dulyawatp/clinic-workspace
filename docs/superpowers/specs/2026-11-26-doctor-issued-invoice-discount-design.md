# Doctor-issued invoice discount

## Workflow

The Doctor sets the discount and issues the invoice through the existing linked-visit billing flow. ERPNext calculates the discount, taxes, rounding, and payable amount. The Cashier reviews the posted invoice and discount, then collects payment against the native outstanding balance. The Cashier cannot enter, replace, or remove the Doctor's discount. Cashier payment does not recreate the invoice.

## Approaches

- **Preserve Doctor issuance (recommended):** Reuse the linked-visit invoice flow and the posted invoice as the accounting source. No new draft handoff or duplicate discount record.
- **Cashier finalizes the Doctor's draft:** Would require a new handoff and an authoritative check that the draft still matches what the Doctor authorized. Out of scope for this design.

## Authority and validation

- Keep native Sales Invoice permissions, CSRF, linked-service validation, and uncertain-write handling. Do not widen Doctor or Cashier permissions. If the installed Doctor lacks native authority, report the blocker rather than impersonating another role.
- Verify the Doctor preview and issuance paths use the same discount and preserve the existing native amount/rounding comparison. Test that Cashier-facing Clinic invoice writes cannot supply a positive discount, including direct requests that bypass the UI. Verify the Cashier can read the posted discount where native field permissions allow it, without exposing clinical notes or changing the invoice.
- Trace the existing discount setting across the separate Doctor and Cashier paths before changing its meaning. Do not enable the obsolete Cashier discount path.

## UAT boundary

Verify locally first. The current `18089` scope remains an unsaved preview only; no invoice issuance or payment posting there. Reviewing a discounted posted invoice requires an already-authorized synthetic record or separate approval for an isolated write test. Keep evidence private and verify existing synthetic appointments and patients did not change.

# Doctor Encounter and Visit Charges

## Intent

Help doctors in aesthetic and beauty clinics focus on the visit while giving them a clear place to review what is estimated and what Cashier has actually billed.

## Doctor encounter

Keep the Clinic visual identity and both Thai and English. Use a short patient and visit header with Patient History and Visit Charges links. Organize the clinical workspace into Assessment (symptoms, diagnoses, notes), Treatment Plan (medications, procedures), and Photos & Labs. Make Save draft easy to reach and give Review & submit its own explicit confirmation, with the orders being issued visible before confirmation.

Preserve unsaved work when viewing charges or moving between sections. Keep existing server authorization, draft and submit semantics, encounter status, locks, ambiguous-outcome recovery, and photo privacy. A redesign must not introduce new clinical, billing, or dispensing effects.

## Visit Charges

Move the existing consultation charge off the encounter to a separate, read-only, visit-scoped page. Show itemized estimated consultation, medications, and procedures only from authorized verified sources. Distinguish unit price from extended amounts, non-billable items from unpriced items, and estimates from posted charges. Never substitute zero for a missing price, assume the prescribed quantity is the billed quantity, or total different currencies. Show a posted invoice only when the server can establish exact linkage to this visit and existing authorization. Otherwise report the appropriate unavailable or not-yet-invoiced state instead of guessing. Cashier continues to own posting and settlement.

## Alternatives

An in-encounter billing panel kept clinical and financial tasks mixed. A posted-only page omitted price visibility before invoicing. The selected design separates the tasks and labels supported estimates without treating them as a bill.

## Verification

Exercise desktop, tablet and narrow layouts, keyboard interaction, draft preservation, explicit and uncertain submit, unavailable pricing, denied invoice access, and accurate estimates versus posted amounts. New synthetic examples must be fictional and relevant to aesthetic and beauty clinics. Do not change role grants, site data, or deploy as part of implementation.

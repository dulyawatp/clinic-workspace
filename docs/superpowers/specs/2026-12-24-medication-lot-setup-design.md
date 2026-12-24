# Pharmacy: create a medication with native lot tracking

## Approaches

Pharmacy chose to configure tracking when creating a new medication. This
keeps the existing Item, Medication, linked item and selling price transaction
intact. Linking an existing Item instead would need separate checks for
existing medication links, prices and stock history; it is out of scope.

## Staff workflow

In the existing TH/EN medication form, offer **Track by lot** when permitted
by native Item field access and Stock Settings. With lot tracking on, offer
**Track expiry** and, when applicable, **Shelf life (days)**. Respect native
field dependencies and validation. Do not prefill a guessed shelf life.
Do not send hidden choices. Existing ordinary medication creation stays usable.

These controls configure the Item, not a physical batch. Staff enter the
actual lot at receipt and verify its expiry when applicable. Do not create
a Batch, opening stock, stock posting, or external payment during setup.

## Boundaries and verification

Use `has_batch_no`, `has_expiry_date` and `shelf_life_in_days` via the
existing authorized product setup transaction. Do not enable automatic batch
creation, change Stock Settings, invent a date formula, grant rights or
modify existing items. Verify persisted tracking and linkage before success.
Never automatically resubmit after an uncertain result.

Test ordinary, lot-only and expiring medication, unavailable configuration,
permission loss, invalid inputs, duplicate code, rollback and uncertain writes.
Verify Thai and English on desktop/mobile. Use only new synthetic data on
the approved private UAT after backup, preserving the original race drafts.

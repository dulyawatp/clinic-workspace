# Purchase Order receiving with manual lots

Pharmacy selects a submitted order and its exact row in Clinic UI. Preview
uses ERPNext's Purchase Receipt mapper restricted to that child. For an
eligible manual-batch item, show the mapped quantity, price, stock unit
and warehouse, then allocate the received quantity across selectable lots.
Review and save a draft before the separate posting confirmation.

## Approaches

Use the existing PO selector, ERPNext mapper and lot editor. Merely removing
the standalone checks would allow a hand-built document to claim PO links
without proving the mapping. A second receipt editor would duplicate the
allocation and recovery flows. The automatic-batch route remains separate:
its existing submit switch is approved only on private UAT.

## Boundaries

- Bind order, child and native revision. Never infer a line from SKU alone.
  Derive prices, units and upstream identity from the authorized mapping.
  Recheck native permissions, remaining quantity and the reviewed identity
  at mutations. Keep native validation responsible for posting.
- Preserve standalone receipt behavior, delivery uniqueness, signed
  review, version checks, exact bundle readback, transaction rollback and
  read-only recovery. No implicit submit, automatic retry, custom lock,
  new staff rights, core edits or site-specific business rules.
- Use the existing synthetic UAT only. Create new synthetic orders and
  batches through Pharmacy in Clinic UI; do not repurpose existing drafts.
  A draft must not post. On confirmation reconcile PO progress, selected
  batches, warehouse balance, Stock Ledger and balanced GL with no payment.
  No production enablement or concurrency claim.

# PO batch receiving — private UAT

On selective tree `66971def`, the Pharmacy account could read both
open orders and their exact children through the parent. Both rows were
automatic-batch items. One already had two linked receipt drafts; neither
draft was used. The enabled manual-batch stock item had one visible,
enabled, unexpired batch. The native over-receipt allowance was zero
on the site and on the observed items.

The installed ERPNext `make_purchase_receipt` implementation accepts
`args.filtered_children`, maps the selected child to `purchase_order_item`
and derives pending quantity from the order and prior receipts. This was
source inspection, not an acceptance test of manual-lot mapping.

Before changing configuration, in-memory substitution of the earlier
invoice and payment `idx` values reproduced both table digests. Of 90 GL
rows, the prior 84 matched exactly and the six invoice and payment entries
reconciled by document, account, supplier and amount. The other 25 baseline
fields and 16 supplemental datasets matched.

After verifying a new online database and site backup, the operator set
only `clinic_ui_po_receipt_submit_enabled` to JSON `true` via Frappe
site configuration. The exact expected configuration digest, owner and
mode, worker and scheduler copies, read-only web socket configuration,
Pharmacy batch permissions and all 44 monitored fields matched on a
separate check. Three private routes returned HTTP 200.

This enabled the automatic-batch submit path, not manual lot allocation.
No receipt was submitted, role changed or stock posted by this step.

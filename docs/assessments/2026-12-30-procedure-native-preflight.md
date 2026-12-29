# A10 — Clinical procedure and material issue preflight

Read-only inspection on private UAT, release tree
`cd98ffb842075d1fed65d0a00f72dc1420e47380`. No clinical procedure,
template, prescription or procedure Service Request existed. No clinical
or stock action was attempted.

## Distinct native operations

The linked visit picker reads enabled Clinical Procedure Templates using
`frappe.get_list` (`clinic_ui/runtime/frappe_gateway.py:2730–2745`).
Ordering a service is not evidence of completion or of a Material Issue.

In the installed Marley controller `clinical_procedure.py:146–211`,
`complete_procedure` calls `make_stock_entry` for a consuming procedure
with items, then updates completion fields and the linked Service Request.
The helper at lines 300–342 copies item quantities, conversion factor,
UOM and batch into Stock Entry items, uses the procedure warehouse, saves
with `ignore_permissions=True`, submits, and returns the entry name.
This is installed behavior, not permission to bypass access in Clinic UI.
The procedure metadata has no direct Stock Entry link, and Stock Entry
has no direct Clinical Procedure link. A returned name alone would not
establish safe recovery after a lost response.

## Why writes remain unqualified

- The selected physician had general Clinical Procedure read, create,
  write and submit permissions, but none of those permissions for Stock
  Entry. The selected Pharmacy account had the reverse combination and
  no general Patient read. Neither the selected physician nor the
  selected admin account had Clinical Procedure Template create.
- The production session capability path does not enable the older
  procedure creation/completion or admin master writes. The older site
  gates in `clinic_ui/core/config.py:474–508` are not a UAT deployment
  path. No site pin or permission was changed.
- `clinic_ui/endpoints/procedures_write.py:255–258,296` rejects stock
  consumption. The Cashier posted-charge path also requires a non-consuming
  template (`runtime/cashier_posted_charges.py:233–238`).

Native stock consumption, actual lot selection, order-to-issue linkage,
ledger effects and recovery therefore remain unverified. Do not enable
the legacy gates or issue materials manually as a substitute for a
permission-checked workflow.

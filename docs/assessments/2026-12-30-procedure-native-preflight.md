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

## Permission overlap on the A8–A9 release

On `69f10d7f1f4e1064d310e51d9dec24cc8b6f4dd1`, a read-only check
across enabled System Users (excluding Administrator and Guest) found
five with general Clinical Procedure Template create. Four lacked read
on Item, Item Group and Item Price. One had all three reads and could
list five enabled non-stock sales Items and read their Item Groups.
Four Items had a visible positive THB selling price, without checking
applicability to a particular patient, date or price list. The same
account had general Item write but not Item Price write.
This does not establish that
any Item is appropriate for a procedure or that the user can create a
template through Clinic UI. The active clinical master forms support
practitioner edits and lab creation, not procedure template creation.

The installed Marley `clinical_procedure_template.py:15–51` reads the
latest Item Price by `valid_from` for a linked Item, without selecting a
specific selling price list. Validation of a billable template sets the
linked Item's disabled flag. Non-linked creation can insert an Item and
Item Price using `ignore_permissions=True` (lines 77–117). Subsequent
template edits can also change Item details and pricing (lines 132–155).
Linking an existing Item therefore does not make this a read-only
catalog operation. No template, Item, price or permission was changed.

## Ordering does not establish a billable visit

Both linked draft and issue settings were enabled. Under the selected
physician, Patient Encounter read/write/submit, general template read
and the gateway's parent-aware procedure schema checks for read and
write passed. No template existed, so no actual template selection or
procedure order was tested.

The picker and save path (`runtime/frappe_gateway.py:2730–2765,2865–2879`)
check access and disabled state, not stock consumption or price. Save
appends a one-session prescription. Native Encounter submission is
separate from performing a procedure or issuing material.

Even a non-consuming procedure prescription currently excludes the
visit from Doctor billing handoff (`runtime/doctor_billing_handoff_source.py:233`)
and Cashier estimate (`runtime/cashier_estimate_sources.py:48–56`).
Separately, the appointment billing review returns unavailable regardless
of prescription because the native price lookup can write Item Price
(`endpoints/cashier_appointment_billing.py:102–119`).
Reading a procedure line on an existing invoice does not create that
invoice. Provisioning a template alone could leave staff unable to bill
the visit through Clinic UI. No restriction was removed.

The installed Marley `healthcare/healthcare/utils.py:34–51,349–369,814–844`
collects Clinical Procedures and Service Requests separately. The former
query requires an empty service request and skips appointment-linked
procedures. The latter reads submitted, not fully invoiced requests and
uses the template Item, billable flag and remaining quantity. The selected
Cashier had general Sales Invoice read but not general Service Request,
Clinical Procedure or Clinical Procedure Template read. This does not
rule out document-specific shares. No procedure-specific share or native
invoice result was tested.

## A10 implementation checks: native invoice lifecycle

Installed Marley `hooks.py:125–129` registers `manage_invoice_submit_cancel`
on Sales Invoice submission and cancellation. In `healthcare/healthcare/utils.py:1034–1043,1190–1194,1221–1227,1239–1271`
the handler requires a patient and both line references. On submit it
rejects a referenced Service Request whose billing status is `Invoiced`.
It passes the quantity to `update_invoice_details` on submit and the
negative quantity on cancellation. This is not a general check against
two new invoices without references, simultaneous submissions or an
excess quantity against a partially billed order.

`service_request.py:101–125` updates quantity and billing state and looks
for a linked Clinical Procedure. When the lookup returns `None`, installed
Frappe `database/database.py:961–963` returns without updating a non-single
DocType. A performed procedure need not be fabricated before invoicing.
Frappe `model/document.py:1330–1347` checks freshness of the same document;
it does not establish uniqueness across two new invoice documents.

The installed Sales Invoice mixin passes quantity and selling price list
to `get_item_details` and assigns reference fields from the checked
service (`healthcare/custom_doctype/sales_invoice.py:14–56`). UAT had
automatic insertion of missing rates enabled and updating existing rates
disabled. ERPNext `stock/get_item_details.py:1204–1216` also requires a
rate and Item Price write for that insertion path. Neither checked
Cashier account had that write permission. This does not prove every
preview path is side-effect free; compare Item and Item Price before
and after any live preview. No setting was changed.

The account with overlapping template and catalog permissions had
document-level Item write on all five synthetic candidates. Installed
template naming uses `field:template`; existing-item mode requires the
Item link, not a new Item code or manually entered rate. No template
was created during this read-only inspection.

Linked mode is not permission-neutral. The installed controller uses
`frappe.db.get_all` to select a rate without row permissions and
`frappe.db.set_value` to set the linked Item's disabled field even when
enabling an already enabled Item. General price read alone is insufficient
evidence of access to the copied rate. For the overlapping test account,
four candidate Items each had one visible price and one total price; one
had none. This observation is not an application rule. Check authorized
price evidence and actual stored values in the creation transaction,
return only the template identity, and roll back on mismatch. Do not
require a positive price merely to create a template.

Frappe `model/document.py:714–742` runs the controller's validation
before the template database insert. Rollback therefore matters even
on a late duplicate-name failure. A concurrent Item disable between the
eligibility read and Marley's unconditional enable could be overwritten;
a later read of an enabled Item would not detect that intervening edit.
No new lock was introduced. Test this race separately before production
qualification; sequential UAT evidence cannot certify it.

## Active issue path and release dependencies

`endpoints/cashier_billing_handoff.py:271–283` calls
`runtime/cashier_visit_issue.py:161–201`. It already reads the exact
Service Request under the existing native transaction, compares a fresh
review and checks submitted line identities. The source lookup requires
an unbilled, pending order and exact quantity. A10 uses one session per
new order and does not relax this check. The existing reference checks
do not by themselves prove procedure eligibility. Validate that through
the active handoff and estimate sources, not the separate unwired
`cashier_source_locks.py` path. No new duplicate guard is proposed.

The feature branch includes `dc63bea` (Customer-resolved selling price
list bound through preview, issue and status); the deployed A8–A9 tree
does not. Qualify the pricing dependency explicitly before deployment.
Branch tests alone cannot certify the running UAT price selection.

## Multiple orders for one Item

On the existing UAT site, `Selling Settings.allow_multiple_items` was
`1` on readback. In the installed ERPNext `selling_controller.py:845–905`,
this setting permits repeated Item lines. With the setting off, the
non-stock Sales Invoice check compares Item, description and Sales Order
or Delivery Note, not the Service Request. Do not merge orders, change
descriptions or alter the setting to force submission. This check is
separate from Marley's validation of an already invoiced request.

Installed metadata defines `Procedure Prescription.no_of_sessions` and
`Service Request.quantity` as Int (default 1), `qty_invoiced` as Float
(default 0), and `billing_status` as Select (default Pending). The
prescription stores `service_request` as Data, not a Link. Defaults do
not establish actual order identity or remaining quantity. Verify both
from persisted records; these read-only checks are not an invoice test.

## Procedure names at the billing boundary

The installed Frappe `validate_name` preserved `Wound care + dressing`,
`Wound care / 10%`, Thai text and a 140-character name. It also accepted
141 characters in isolation; the actual limit comes from the columns.
Read-only schema inspection showed `varchar(140)` for the template name,
`Clinical Procedure Template.template`, `Procedure Prescription.procedure`
and `Service Request.template_dn`. The validator rejects angle brackets.

Use the exact authorized template name for this request, not the shorter
generic catalogue label policy. Do not truncate or replace it with the
description, an Item alias or clinical notes. Other charge kinds retain
their existing display rules. The naming and schema checks made no
database writes and do not replace a full native submission test.

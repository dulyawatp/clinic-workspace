# Clinic React: Pharmacy procure-to-pay

**Native-only decision:** The operator selected standard Frappe permissions after the native trade-offs were explained. Ship the agreed PO, supplier invoice and payment permissions as defaults in Clinic site and Pharmacy staff provisioning, not a one-off UAT change. Apply them to the dedicated Clinic Pharmacy purchasing role, not to the ERPNext `Stock Manager` or `Accounts User` role. Do not add permission hooks or a parallel workflow. The default shipping configuration is approved; an immediate change on a live production site is not.

## Agreed scope

- Manager and Pharmacy can both create, edit a draft and submit a Purchase Order (PO) in Clinic React. No new cancel, delete or amendment action or permission. The Clinic flow does not add a post-submit editor, but standard native `Write`/`Submit` still permits existing ERPNext fields marked editable after submit. Preserve Manager's existing native permissions.
- Pharmacy receives all or part of a submitted PO through a linked native Purchase Receipt. Preserve line identity, warehouse, batch, expiry, and remaining quantity. Keep the already requested React batch transfer and native reorder status; a transfer is not a receipt or payment.
- Pharmacy records and submits a supplier Purchase Invoice tied to a submitted receipt. It records a payment already made against that invoice, using a native Payment Entry of type `Pay` for the same Supplier. Read the current invoice outstanding; record either a partial payment or the full balance. The UI returns the refreshed native outstanding, not an optimistic calculation.
- Manager and Pharmacy do not use Frappe Desk for these steps. Keep the Cashier patient-billing flow and permissions separate. This work adds no bank integration, money movement, standalone supplier advances, or cancellation/amendment UI. `Payment Entry` native permissions are document-type-level; the Pharmacy form's Supplier/Pay shape is its workflow, not a restriction on standard Frappe permission.

## Approach

Use the existing React purchase and stock forms and Clinic's native transports where their contracts fit. Add supplier invoice and supplier payment as distinct, linked actions in Pharmacy; do not broaden or repurpose the Cashier flow. ERPNext owns documents, submit rules, stock and accounting effects. React displays available actions and captures the case inputs; it is not an authorization boundary.

The current PO forms can create and submit but do not offer an edit path for an existing draft; connect only a native-authorized draft edit, rather than a generic document editor. The installed ERPNext receipt-to-invoice mapper already enforces a submitted source and maps remaining invoiceable quantity by receipt line. Its Payment Entry controller validates Supplier allocations against current outstanding. Reuse those native rules; do not calculate ledger effects or the payable balance in React.

A Desk handoff would leave the required React actions missing. Use actual native document permissions and responses to guide Clinic actions. Never infer a native permission from the selected Clinic role or show a simulated success. Standard native role changes on the named UAT account do not alter Manager, Cashier, or the existing receipt and transfer actions.

## Document and transaction boundaries

```text
Purchasing:  Draft PO → Submitted PO → Receipt(s) with line and lot detail
Supplier:    Submitted receipt → Supplier invoice → Record payment → Updated balance
```

- Verify permissions, exact linked documents, company and supplier on the server. Use ERPNext's native receipt-to-invoice mapper and submission validation, including the native billed-amount and allowance rules. Preserve the receipt and its exact child link; do not add a universal Clinic-only invoice quantity limit or use the invoice to receive stock again. A payment applies only to one eligible submitted Purchase Invoice in the correct currency, for a positive amount within its current outstanding; the submit path rechecks that balance. No customer receipts, generic payment targets, or unallocated amount in the Pharmacy flow.
- Capture the date, payment method, approved company account, allocated amount and external reference when applicable. No actual transfer is initiated. Missing or uncertain submission never triggers an automatic second write; resolve the original operation before allowing further action.
- No changes to existing U1, Reception, Cashier or separate repeat-delivery paths. The interrupted UAT and Desk PO remain evidence only. Never use that PO as proof of React creation or replay the pending registration.

Clinic React is a client, not a second purchasing backend. Use the authenticated native ERPNext mappers and Frappe document operations directly wherever they fit the scoped workflow. Clinic owns data entry, review, exact document context, and presentation of native results. ERPNext/Frappe owns permissions, totals, stock/ledger changes, document lifecycle, and accounting validation. If an existing Clinic adapter is necessary for workspace or reference scoping, keep it thin and let the native controller perform the write; do not reproduce ERPNext rules or hide a native rejection.

## Verification

Pin focused positive and negative coverage to each native action and to rendered Clinic forms. Exercise native permission denial, Clinic draft workflow boundaries, mismatched links, stale purchase/payment amounts, and a lost response without replay. Verify the action paths for both Manager and Pharmacy and that Cashier remains unchanged. Run a browser pass only after the exact isolated release and named permissions are verified, using only `127.0.0.1:18093` and synthetic records. Distinguish readback from acceptance; verify actual submitted document links, quantities, warehouse/batch and accounting deltas, and the final supplier balance. No real payment or production change.

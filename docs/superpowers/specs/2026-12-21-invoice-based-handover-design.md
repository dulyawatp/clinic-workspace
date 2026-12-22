# Invoice-based outpatient handover

**Status: approved design direction; not an activation or evidence of native
feasibility.** This supersedes conflicting Sales Order, sequencing and
handover decisions in the earlier December 21 specifications and plans.
Their remaining historical content is not authority to activate this design.

## Boundaries and actors

There is no Sales Order. Doctor, Cashier and Pharmacy use separate workspaces;
one account may hold multiple roles only through native permissions. This
design grants no permissions, shares or broad Sales Invoice access. In
particular, an ordinary share grant cannot enforce access to paid invoices
only. Native access to the necessary invoice and payment evidence must be
proved without broadening access before activation.

**Decision, 22 December:** If a separate Pharmacy account cannot read the
required paid invoice under existing native permissions, it can still prepare
the medication. Only the actual dispenser, signed in with their own account
and already holding all required permissions, may confirm handover. That
person may hold several roles. No automatic grants, proxy confirmations,
generic sharing authority or permission overrides.

## Explicit no-charge items

Show every confirmed line in order and charge only billable lines. A missing
price, inaccessible source or unknown billing state is not a free item.
For a medication, match the Doctor's `no_charge` snapshot with the current
Medication Linked Item's exact integer `is_billable=0` and the same revision.
Retain its reference, quantity and stock unit; verify a zero amount on the
native free row. Omission is not a valid substitute for a zero-value row.
The installed Marley mapper may select a selling rate even for a nonbillable
linked item. Never rewrite that mapped row to force a free invoice. Keep
the verified estimate separate and withhold a mismatched native preview.

A positive invoice still requires full settlement before handover, including
any free lines. A wholly free visit must not generate a zero Payment Entry.
It requires separate proof of an explicitly free visit, native document
status and stock reconciliation; zero outstanding by itself is not proof.
Do not enable issue or delivery from the unsaved preview. These decisions
do not authorize a standalone Delivery Note or bypass the SI-row checks.

## Visit publication

The Doctor authorizes each exact Medication Request (MR) and independently
publishes the complete authorized visit snapshot for billing, including
service and medication charges. Publication does not depend on a Pick List
or Bin. Pharmacy preparation and Cashier billing proceed in parallel; a pick
is preparation, not a stock issue or proof of payment.

## Payment and physical handover

Cashier submits a Sales Invoice (SI) with `update_stock=0`. For a positive
invoice, before handover the entire SI balance must be settled in full, verified by submitted
Customer Receive Payment Entry (PE) allocation evidence covering the full
amount due, with no reversal or return. Fully allocating one PE alone does not
necessarily settle the SI; its outstanding amount alone is not payment proof.
Issue a receipt. An optional private slip or photo is supporting material only,
never proof of payment.

Only after the payment condition is verified may Pharmacy hand over medication
and submit the physical-handover Delivery Note (DN). Create the DN through the
SI mapper, preserving the exact authorized MR identity, invoice-row
`si_detail`, `against_sales_invoice`, and applicable Pick List links.
Those links must identify the intended rows even when item codes repeat.
The DN is the stock-issue event; neither preparation nor the non-stock SI
may issue stock.

## Partial handover: Option A

Hand over only whole ready medication lines. A line is not split across DNs;
unready lines remain for a later handover. Multiple DNs may reference one SI
without billing or issuing stock twice. Exact MR and SI-row identity, not item
code alone, distinguishes lines. No medication may be handed over merely
because a different line is ready.

## Safety and release gates

After an ambiguous write outcome, read back authoritative state; do not
blindly replay the write. The design does not establish safe concurrent
handover or payment races merely by stating this rule.

Before any activation, prove in the target native environment: end-to-end
UAT; concurrency and race handling; release or change handling after billing;
appropriately scoped native access to invoice and payment evidence; correct
accounting and stock ledgers across multiple DNs without repeat billing or
stock issue; and the no-charge visit or medication case. These are unresolved,
not implied by approval of this direction. Any failure or unproven condition
blocks activation.

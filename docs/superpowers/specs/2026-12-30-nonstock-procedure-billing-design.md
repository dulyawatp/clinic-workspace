# A10 — Bill a non-stock procedure order after Doctor submission

## Decision and alternatives

The clinic chose billing eligibility when the Doctor submits the order,
not after treatment. Use Marley's submitted Service Request. Waiting for
a completed Clinical Procedure would reduce exposure to cancelled services
but requires a separate performance workflow. Charging both documents
would risk duplicate billing. Neither a draft nor a Closed appointment is
an order, and neither handoff nor submission creates a Sales Invoice.

## Proposed staff workflow

1. Clinic Admin selects an existing enabled non-stock service Item and
   Item Group by authorized search, enters the template name and description,
   and reviews the native billing settings before creating a billable,
   non-consuming Clinical Procedure Template. Use the active clinical master
   path, not the dormant generic master form. No implicit role grants,
   new Item, Item Price maintenance or bulk edits. Marley validation can
   update the linked Item, so require native write authority on that
   specific Item as well as template create permission. Verify native validation
   effects on the linked Item and price before enabling this operation.
   If permissions or native side effects preclude it, report the gap
   rather than substituting a privileged write.
2. The assigned Doctor selects the template in the existing linked visit.
   Save keeps a one-session prescription in the draft. At both draft save
   and submission, re-read the selected template and linked Item under
   existing permissions. Confirm the template remains enabled, billable
   and non-consuming and the Item remains enabled, eligible for sale and
   non-stock. Explain any mismatch before proceeding; never silently
   remove a prescription or rewrite an unrelated draft. Submit uses native
   Encounter submission; verify the resulting Service Request corresponds
   to the same patient, company, encounter, prescription and template.
   The Doctor reviews the service alongside other charges and explicitly
   publishes the existing private billing handoff.
3. Cashier opens the handoff, checks the full estimate and explicitly
   issues one Sales Invoice using the current billing workflow. Show the
   service name and charge in Thai and English without clinical notes or
   internal-ID entry. Payment remains a separate Cashier action. A billed
   service is not proof of treatment.

## Native boundaries and proposed integration

- Extend the existing lab Service Request path to distinguish procedure
  and lab sources by exact template type and linked child, not by Item
  alone. Keep labels and quantities bound to each request through handoff,
  estimate, invoice and readback. If two requests use one Item, never
  merge them or overwrite one label with another. If the mapping cannot
  uniquely identify each charge, require review before issue.
  Keep consultation, medication and lab identities intact, including
  mixed visits. Preserve current access checks and minimize shared data.
  No general Cashier clinical read, new permission bypass or broad sharing.
- Use installed Marley billability and remaining quantity and ERPNext
  pricing and invoice validation. Trace `cashier_billing_handoff.issue`
  through `cashier_visit_issue.issue_visit` to native invoice submission.
  The existing handoff limits order kinds to lab and medication; never
  disguise a procedure as a lab. Check the stored handoff, projections,
  review, issue and readback together. If existing lab-only locking code
  would require a new lock or a protection bypass, stop and report the
  gap before allowing issue. Do not use the unavailable appointment
  billing preview, which can write prices. Preview must not persist changes.
  A missing price is not free. Do not infer a free or discounted service.
- Bind invoice lines to the original Service Request. Recheck authorization,
  source identity, price and outstanding quantity at issue. Use native
  transactions and existing duplicate controls. On stale, ambiguous or
  unsupported sources, do not silently drop a charge or issue a partial
  invoice. For uncertain outcomes, read back first; no automatic retry.
- No stock-consuming procedures, material issues, completion, refund
  automation or changes to native cancellation policy in this pass. If an
  invoiced service is not performed, staff must reconcile the invoice and
  any receipt through the authorized accounting process. A cancellation
  is not itself a refund.

## Acceptance and release

Test first: draft vs submitted, mixed visit, distinct requests for the same
Item, wrong workspace, revoked access, invalid links, cancelled or already
billed requests, stale pricing, consuming templates and uncertain results.
Confirm existing lab-only and medication workflows remain valid. No new
SQL, custom locks, site pins, core changes or silent expansion of scope.

After independent review and fresh validated backup, exercise the same
private UAT through Clinic UI with synthetic data and normal staff. Check
Thai mobile and English desktop, authorized and denied actions, one linked
request per prescribed row, exact invoice references, totals, native
billing status and GL. Confirm no unexpected Item, price, stock, ledger,
payment or permission changes. Reopening must not bill again. No real
funds, production deployment or concurrency certification.

Reference: `docs/assessments/2026-12-30-procedure-native-preflight.md`.

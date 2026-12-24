# Native First across the six Clinic workspaces

Baseline: 4540543. Reduce local refusals that contradict native authority or
document behavior without changing who can see patient or financial data.
Keep Clinic UI as the staff interface. Do not modify core, bypass permissions,
add SQL, locks, retries or approval steps, or treat missing functionality as
a validation that can simply be deleted.

## Approaches

The requested system-wide refactor replaces redundant decisions in place,
one verified workflow at a time. Removing all checks at once risks partial
reports, disclosure and duplicate postings. Fixing just the observed 403
would leave the same class of problems elsewhere. Keep each working path
until its replacement passes the same positive and negative cases.

## First release: finance scope

Keep the coverage and privacy contract in
`2026-12-22-manager-finance-design.md:29-31`. Only change the publisher's
scope decision. Preserve ordinary non-owner, non-share source read, field
access and existing hook checks. Re-evaluate authority for publication
independently of preview. Preview stays status-only. Its revision tracks
publication generation, not invoice values. Reject a stale generation;
collect current source values on POST. Do not change Manager reader access.

`runtime/manager_finance.py:_prove_scope` currently rejects unrelated
permissions by key. Use installed Frappe permission semantics for the actual
company, invoice, payment, child rows and summary. A Bank Account permission
explicitly scoped only to Bank Account must not prevent collection when it
cannot filter any source. Keep existing company coverage checks. Do not
accept global or source-targeted bank restrictions, unknown or malformed
rules, other non-Company permission types, or incomplete required source
access. Preserve unavailable optional breakdowns as null, not zero or
empty. Never infer complete coverage merely
from nonempty lists. Exercise preview and publication, including refusals
before any insert. Preserve account selection, reader/publisher separation,
append-only generations and aggregate-only output. No accounting grants.

On the existing private UAT, check preview status and independently reconcile
24 December 2026 against the submitted consultation and West transfer
(THB 500 invoiced and received, zero outstanding). If already covered,
inspect only; do not append a correction. Stop on an unresolved intent or
unexpected baseline. Otherwise publish once only when authorized. Verify
generation 2, the Manager West account label and totals (a missing breakdown
does not pass this scenario),
unchanged 22 December generation, and no 23 December publication or
replay of either outstanding payment. Real-time reporting and receipt
ownership changes are separate policy decisions, not part of this fix.

## Remaining passes and acceptance

For each restriction trace UI → endpoint → runtime → installed native
method. Record whether active, legacy, or unconnected; classify as native,
approved clinic rule, redundant, or missing capability. Require evidence
of equivalent authorization, data integrity and failure behavior before
removal. Leave unresolved risks visible rather than widening access.

1. **Finance and Pharmacy.** Compare pricing with native price resolution,
   purchase quantities with configured tolerances, and multi-line receipt,
   invoice and settlement mappings with native documents. Replace single
   record assumptions only with verified allocation and balance evidence.
   Use native batch bundles for lot and expiry; reconcile stock and ledger
   by line. Keep whole prescription lines, full payment before handover,
   and no second billing or stock deduction. Explicitly free is distinct
   from missing price; never submit zero payments. Keep supplier payments
   separate from customer receipts.
2. **Templates and certificates.** Compare layout constraints with native
   Print Format and issuance. Preserve issued PDFs, integrity checks,
   private files and named recipient boundaries. Test a misconfigured
   recipient without silently dropping recipients or widening a share.
3. **Reception and Doctor.** Distinguish dedicated test booking and legacy
   photo endpoints from live visit paths. Verify date, status, schedule,
   consent and practitioner rules against Marley and Clinic requirements.
   Never enable test-only writes on a production path. Preserve existing
   appointments and Doctor publication before downstream work.
4. **Management and staff.** Test combined roles and revocation in each
   selected workspace. Separate workspace navigation from document access;
   neither deny solely for unrelated roles nor allow solely for System
   Manager. Preserve explicit supplemental roles, company isolation,
   aggregate-only Manager access and verified Contact identity.
5. **Across all passes.** Trace custom SQL, locks, write fences, site pins
   and source fingerprints. Replace with supported ORM, native transaction
   and site configuration only where concurrent writes, stale sessions,
   upgrade and new-site permission provisioning remain safe. No automated
   replay after uncertain results. No changes to disabled hooks or workers.

## Verification and delivery

Use focused failing regressions before implementation, independent review
and a reconciled suite gate per milestone. Commit and push reviewed changes
by path; no merge or production activation. Before authorized UAT changes
verify backup checksums, release and current state. Use only the existing
private 18093 site, synthetic data and staff UI for business evidence.
Check affected TH/EN desktop/mobile flows, denied access and native ledger,
stock and document deltas. Stop ambiguous writes for readback. Separate
test-only inspection from application logic. A blocked test is not a pass.

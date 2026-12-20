# Outpatient dispensing — native feasibility, 20 December 2026

Task 1 of [the plan](2026-12-20-outpatient-dispensing.md). **Blocked before
queue implementation.** Read-only observations on the existing 18093 site,
Clinic `8ab67bb`, Frappe 16.54.0, ERPNext 16.52.1, Marley 16.6.1.
Supported below means a field or controller path exists, not that a posting
has succeeded. The subsequent approved metadata change is recorded separately
below. The `8ab67bb` baseline created no grant, share, business transaction
or test visit. See the `a77478a` preflight below for the later submitted order.

## Doctor → Pharmacy

- **Supported (source):** Marley `patient_encounter.py:35–52,268–345`
  creates and submits Medication Requests and writes the request name to
  `Drug Prescription.medication_request` (Data). `order_group` points back
  to the encounter. `submit_orders_on_save` can issue before encounter
  submission. A request alone does not prove Doctor release. The native
  controller's internal permission bypass is not authority for Clinic UI.
- **Unverified (clinical meaning):** `drug_prescription.py:10–34` derives
  quantity from dosage strengths, period and interval, falling back to one.
  `service_request_controller.py:10–12,55–89` recalculates quantity when
  dosage is present, multiplying summed strengths by duration days without
  the prescription's interval divisor, then accounts for repeats. For example,
  one unit over six days at a two-day interval can yield three at prescription
  calculation and six at validation. This is a source-derived discrepancy,
  not an observed patient result. Clinic currently rejects nonzero intervals
  (`runtime/frappe_gateway.py:2351–2354`), so this example concerns orders
  outside that path. With dosage and period but no interval, the first
  calculation skips the duration multiplier; validation can still apply it.
  Never silently choose either quantity.
  The installed request has integer quantity, dosage, form and
  period, not a stock UOM or `patient_instruction` field. Interval unit is
  on the prescription. Do not treat a default quantity as proof of a pack
  conversion or copy a free-text clinical comment into a Pharmacy queue.
  Require explicit evidence that the linked item's stock unit, the prescribed
  unit and the intended full quantity agree on the independent fixture.
- **Blocked (scope):** `runtime/doctor_billing_handoff_source.py:241–282,821`
  projects consultation and Lab, not a pharmacy release. The company-scoped
  `CAS_SHARED` audience does not grant access to underlying records.
  `runtime/cashier_posted_charges.py:242–268` checks request/encounter/item
  provenance, not delivery.
- **Supported (metadata only):** `Patient Encounter.patient` and
  `Medication Request.patient` link to Patient; match `Patient.customer`
  to `Delivery Note.customer`. `patient_name` is display data, not proof
  of the recipient. Match `Drug Prescription.medication` and `drug_code`
  to `Medication Request.medication` and `medication_item` and the
  `Medication.linked_items` child `item` (Item Link), `item_code` (Data)
  and `stock_uom` (UOM Link). Prescription and request expose `dosage`,
  `dosage_form`, `period`, `comment`. Delivery Note `instructions` is
  free text, not a verified instruction source. Recipient verification
  and an authorized instruction projection remain unverified.

## Delivery identity and recovery

- **Initial state:** No Link to Medication Request or Dynamic Link on Delivery
  Note Item. `dn_detail` is not a request ID. The request's reason link and
  amendment chain do not represent fulfillment. Two orders for the same
  item are indistinguishable by SKU. The separately approved
  `Delivery Note Item.custom_medication_request` Link supplies a place for identity
  only. Check link search, direct reads, exports, print formats and returned
  rows. Do not enable blanket request access to make a Link selectable.
  A Link neither serializes simultaneous writers nor proves physical receipt.
  **Approved and installed on UAT only (20 December 2026):** added that
  optional Link without grants or backfill. If enabled, Delivery Note readers may see
  the request ID on rows even without request read permission. Pharmacy must
  be able to persist the authorized reference; Cashier needs to map only the
  relevant delivery. Whether field permissions can hide IDs from unrelated
  readers while preserving mapping is unresolved. Approval does not permit
  automatic sharing, broader search access or live fulfillment.

### Metadata installation readback

After a five-archive cold backup and checksum verification, one native Custom
Field insert added `Delivery Note Item.custom_medication_request` on 18093.
Fresh metadata and the nullable database column agreed. The optional Link
has no default or fetch source. It is hidden, excluded from print and report
views by field flags, and marked no-copy. Native permission level 2 had no
Delivery Note grants before or after installation. Existing Custom Fields,
roles, permissions, memberships, user restrictions and shares compared equal
by digest. No Delivery Note, Delivery Note Item or Medication Request existed.

With Delivery Note as parent, native permitted-field checks excluded the Link
for both read and write for the Pharmacy, Cashier and Doctor test users.
Pharmacy retained read/write on `item_code` as a positive control. This is
metadata evidence, not a browser, export, print or direct record test. **The
field is inactive for staff**; no permission or workflow change is implied.
Do not repeat the insert. Operator readback: `bash "$d/dispense-field.sh" after`.

### Recovery and assignment
- **Blocked:** Frappe `desk/form/assign_to.py:106–118` can share the full
  referenced document when assigning it. `desk/doctype/todo/todo.py:149–172`
  has user/role-dependent visibility; general ToDo access is not a shared
  company queue. Do not test assignment on a real order. A draft Delivery
  Note can exist before handover and is not proof of delivery. Logout recovery
  is untested; the native mechanism is unresolved. A durable way to distinguish
  preparation from uncertain handover and supervisor resolution is required.

## Pharmacy → Cashier

- **Supported (source):** ERPNext `delivery_note.py:1001–1084` maps the
  parent and row to `delivery_note` and `dn_detail`, with `update_stock=0`.
  Sales Invoice Item also has `reference_dt/reference_dn`. The native
  delivery mapping alone does not establish both pairs on one invoice row.
- **Blocked for Cashier today:** `delivery_note.py:1071–1108` calls
  `get_mapped_doc` with its default permissions. Frappe `model/mapper.py:89–98`
  checks read on the actual source. Invoice create rights are insufficient;
  prove exact document access without opening unrelated delivery notes.
- **Blocked for automatic drug discovery:** Marley `healthcare/utils.py:1308–1311`
  requests `Medication.is_billable`; installed metadata exposes that flag
  on Medication Linked Item instead. This is a source/schema mismatch, not
  evidence that every invoice path calls this helper. Do not append a second
  drug line or patch Core.
- `runtime/frappe_gateway.py:1997–2008` starts a fresh unsaved invoice
  and passes all reviewed lines to `set_healthcare_services`. Marley
  `custom_doctype/sales_invoice.py:14–16` appends one child per input.
  Passing a drug there after delivery mapping risks a second row. No
  combined path exists in this preview; actual drug re-addition, retention
  of delivery links and deduplication remain unverified.
- **Unverified:** `utils.py:1221–1227,1248–1251` checks billing status and
  adjusts request quantity on submission/cancellation. `medication_request.py:61–90`
  increments the loaded counter and checks the dispensable limit. This is
  not evidence of concurrent safety. Combined consultation/Lab delivery
  mapping, one counter increment, stock, GL and payment behavior require
  separate native acceptance.

## Named Pharmacy roster and release constraints

The approved UAT User Group `Clinic Pharmacy` has one synthetic member.
The similarly named Role Profile is not the group. The Doctor can read
this group and select the member's User but not read the User profile.
The member has Company Select, not Company Read. Fresh workspace mapping
includes PHA. The private resolver at `1a101a4` requires an explicit
company binding; none was configured at the time of this check. No other
Stock Manager is implicitly included.

Native `share.py:add_docshare` checks share permission, then calls
`get_share_name` and saves either an existing or a new DocShare. An
existing share can be modified. On this site the only unique index on
DocShare is `name`, not the order/recipient combination. The Doctor does
not have direct DocShare Create. Do not grant it or bypass permissions.
With REPEATABLE READ, preview and ordinary reads alone do not establish
exclusive creation. No concurrent share proof exists. Do not enable a
write RPC or automatically repeat a confirmation.

`service_request_controller.py:before_submit` can preserve on-hold or
unknown states. `active-Medication Request Status` exists as a Code Value,
not a separate DocType. Doctor field metadata permits reading the order,
encounter and prescription linkage fields. A successful review would
describe one share candidate only, not release, delivery or billing.
The [retained access design](../specs/2026-12-20-dispensing-docshare-design.md)
keeps Pharmacy reads after completion. Neither continued access nor a
share row establishes that delivery is pending.

### Concurrent sharing: what the index does not prove

UAT `8ab67bb` has an InnoDB nonunique BTREE
`share_doctype_share_name_index` on `(share_doctype, share_name)`. A
nonlocking `EXPLAIN SELECT name` with those two equalities for a missing
synthetic request chose `ref` on that index. The read-only transaction
rejected `EXPLAIN … FOR UPDATE` (1792). This is not a locking-plan or
concurrency test. There were 15 DocShare rows, none for Medication Request.

Test two separate properties before activation:

1. **Clinic does not update an existing grant.** Native `get_share_name`
   uses an ordinary read. A current locking read alone cannot exclude a
   row still visible in the writer's earlier snapshot after deletion or
   reassignment. Check both views and prove the native insert branch
   without altering any existing recipient's rights.
2. **Detect conflicts and reconcile manually (decision B).** Even if a range
   lock delays another insert, a native writer that already decided to
   insert may resume after commit with a different row name. Check both
   arrival orders and fresh readback after both transactions finish.
   Do not retry, deduplicate or revoke on an ambiguous outcome. Global
   uniqueness is not required or promised. Verify that identical and
   conflicting duplicates never count as a single confirmed grant.

## Submitted synthetic order and release preflight (18093, a77478a)

The Doctor UI submitted one saved prescription. The submit acknowledgement
arrived, but the browser harness failed on a subsequent appointment-view
request. No retry. Independent readback matched one Closed appointment,
submitted Encounter and prescription child, and an active submitted
Medication Request for the linked Item. The order quantity was one, invoiced
quantity zero, and the Patient had a Customer link. The form was Tablet,
the strength unit Milligram and the stock unit Nos. These are distinct;
the trace does not establish a general pack conversion. Neither comment
contained instructions and the request has no `patient_instruction` field.
The Item had no stock. No handover or billing was attempted.

On that exact request the Doctor had native Read and Share; Pharmacy and
Cashier had neither. Authenticated Doctor preview showed the sole intended
recipient, disclosure and retention warning. Fresh checks still found no
Medication Request shares. This is **not** Pharmacy access proof.

The named recipient had following disabled. `share.py:69–88,218–226` can
select an existing row or construct a new one before saving. The installed
`DocShare` validation hook protects photo targets, not Medication Requests
(`clinic_photos/access/share.py:25–41,76–85`). The native `after_insert`
adds a Shared comment even with `notify=0`. Check comments separately from
email, notifications and followers. Only `name` was unique on `tabDocShare`;
no existing duplicate named groups were observed. This is a snapshot, not
a cross-writer guarantee. Neither a competing share nor a release write was
run. Keep confirmation unavailable until preservation and handling of
observed conflicts are proven, not pending a database uniqueness change.

### Native share fields and side effects

On this installation `DocShare.user`, `share_doctype` and `share_name`
use `utf8mb4_unicode_ci`. A Python string comparison alone can miss a
prior grant that the native SQL lookup would update. Use the database's
matching semantics when checking both views and verify exact identities
on the result. The installed `impersonate` permission must not be granted.
Read-only preflight on the existing site returned no rows for the exact
order. The same `user IN (...)` expression matched a synthetic account's
own User share with the recipient uppercased. This verifies the ordinary
query and collation only, not the locking query or a grant.

The standard DocShare field `notify_by_email` defaults to 1. It is not
the `notify` argument to `share.py:add_docshare`. The latter is passed to
`notify_assignment`, which returns early for zero. Do not change the site
default or mistake a stored default for proof that mail was sent or
suppressed. The dedicated test recipient had following disabled, and the
exact request had zero Document Follow, Shared comments, Notification Log
and Communication rows before any release. Compare these separately after
commit, including the expected native Shared comment per new grant.

## Pharmacy history: document versus field access

On UAT `8ab67bb` the test Pharmacy user's ordinary Medication Request
read levels are empty. `company`, `medication`, `medication_item` and
`status` are unmasked level-0 fields. These facts alone neither authorize
nor rule out reading an individually shared document.

In the installed Frappe source, `model/meta.py:687–729` checks for **any**
read share on the DocType when computing permitted field names. This can
include level 0 even without an ordinary read level. It does not establish
access to a particular order. `share.py:get_shared` also considers
`everyone` shares. For a named history read, verify the actual actor's
document Read and the specific recipient row on that order separately
from permitted fields and masking. `share.py:get_users` checks document
Read but returns all recipient rows; do not return the roster to Pharmacy.

No Medication Requests existed at this check. The positive shared read,
unrelated-order denial and retained access after sign-in still require
synthetic UAT records. A named share does not identify who initiated the
clinical workflow or prove that an order is ready to dispense.

## Access evidence and reproducibility

Native `has_permission` with explicit test users (no session change):
Pharmacy has Delivery Note read/select/create/write/submit and Customer
read/select, not Patient, Medication Request or Sales Invoice. Cashier has
Sales Invoice read/select/create/write/submit and Customer select, not
Delivery Note, Medication Request or Patient. Both have ToDo read/create/write.
These are DocType checks, **not** authenticated row-level or field-level proof.
At the `8ab67bb` baseline, one company, zero Medication Requests, Delivery Notes and Sales Invoices:
no eligible positive/negative fixture. `unrelated_records_visible == 0` is
**untested**, not a pass. Do not open unrelated records or widen permissions.

Operator-local commands from repository root, each exit 0:

```sh
d=.superpowers/sdd/2026-12-16-native-guard-remediation
bash "$d/rx-site.sh" 8ab67bb product
bash "$d/rx-readback.sh"
bash "$d/dispense-check.sh"
```

Private probes stay outside Git. Reproduce by checking fresh metadata for
the fields above, matching installed controller lines, checking the five
native rights for the two test actors and comparing the same pre/post
baseline. Operator checks `rx-site.sh` and `rx-readback.sh` separately
reported unchanged grants, practitioner scope, catalog and ledger readback;
the metadata probe alone cannot prove these. Do not start Tasks 2–5 until the dependent access, identity,
recovery and mapping issues have approved, testable resolutions.

# Native receiving and cashier checks — 1 January 2027

## Starting state

Private UAT still served `523cbc94`. The site date was 1 January 2027,
with one applicable fiscal year ending 31 December 2027. Neither the
accounting nor the stock freeze date blocked the test date. Both synthetic
lots were enabled and unexpired. Pharmacy had native read, write, create
and submit permission on Purchase Order, Purchase Receipt and Serial and
Batch Bundle. The tested clinic admin had no Purchase Receipt read, create
or submit permission. These checks alone do not prove a UI or RPC denial.

In a separate Chrome session, the synthetic admin selected the Administrator
workspace and opened `/clinic/pharmacy/receive` directly. The PHA-05 guard
displayed “Permission denied” and the receiving surface was absent. The
browser allowed only login, session bootstrap and pinned page assets, not
business RPCs. This proves navigation denial, not server-side submit denial.

## Sequential stale receipt submission

Pharmacy created a fresh five-unit PO at THB 5 per unit and a linked manual
receipt draft split 2 + 3 across two existing lots. Session A held the
posting confirmation. A second session for the same operator saved 1 + 4
on that draft. After independent native readback and a fresh verified
backup, A submitted the original version once. The server returned HTTP
409 `STALE_VERSION`. Session C reopened the 1 + 4 draft; its signed version
matched the edited document, not the version A submitted.

All 45 monitored checks matched immediately before and after the stale
attempt. The order remained 0% received. No stock movement, invoice or
ledger posting resulted. Five backup manifests and 20 file checksums were
verified. An initial login check stopped before any order request, and a
queue check stopped one backup preparation before stale submission. Neither
caused a business retry. This was sequential, not a concurrent posting test.

Of 45 monitored checks, 38 were unchanged since the last allowance restore.
The seven remaining digests matched after substituting prior values in
memory only: name, modified and to_rename on four GL and two stock ledger
entries; modified on three appointments; and idx on one each of Purchase
Order, Batch, Item and Serial and Batch Bundle. No balance, appointment
status or lot quantity change was needed to reproduce the earlier digests.
This comparison does not identify the process that changed the metadata.

## Cashier handover prerequisites

The original synthetic cashier and a different dual-role operator could
both list one specified settled THB 500 patient transfer. Each had native
non-share Payment Entry write and linked invoice, company and customer
read. The invoice was Paid with zero outstanding and one exact appointment
link. A pharmacy-only operator could also see the Payment Entry and had
write on it, but lacked the linked invoice and company reads. Clinic UI
filtering does not establish native Payment Entry isolation.

Explicit Payment Entry print was false. The installed Frappe
`frappe.www.printview.validate_print_permission` accepts document read
or print. No role change is justified by that flag alone. These were
read-only checks, not proof of history search, printing, attachment,
collector deactivation or interrupted-payment recovery.

Offline candidate `abb1eb97` applies only the 21-file `dadaeba` change to
`523cbc94` (matching stable patch ID), including `runtime/visit_settlement.py`
and the whitelist test. Typecheck and native build passed. App: 5,172 passed;
Clinic and site template: 11,624 passed, 41 skipped; Photos: 2,352 passed,
14 skipped. Independent review found no blocker to synthetic UAT. This was
not a deployment.

## Cashier history deployment

The same private UAT subsequently switched from `523cbc94` to `abb1eb97`.
The offline backup verified 15 files, 895 tables, six sequences and 70
site members. The relay was interrupted for about 147 seconds. The 45
monitored checks matched before shutdown, before reopening and after
reopening. All ten services ran, with all four prior containers stopped.
The private, host and backend checks each returned HTTP 200 for three
routes and matched seven asset hashes. These are service and integrity
checks, not proof of a successful cashier transaction or a restore drill.

## Two-operator receipt lookup

The original cashier opened Payments from the role home. The different
dual-role operator selected Cashier and opened Payments from the cashier
workspace. Each searched once by the same synthetic payment number in a
fresh Chrome session, selected the matching row, and saw the original
invoice, THB 500 transfer and enabled receipt and file-selection controls.
The operator blocked unrelated card requests, so this does not validate
the unpaid invoice list, appointment queue or finance preview.

Before the first search, two Batch indices and one PO index changed.
Restoring only those values in memory reproduced the prior hashes. A fresh
baseline then matched after both searches across all 45 checks and the
separate receipt, File and Access Log evidence. The invoice and payment
each had two balanced GL entries; the payment ledger amounts were +500
and −500, with no stock entries for either document. No payment, receipt
print or upload was requested by these search runs.

## Cross-shift receipt and private evidence

In two subsequent sessions the dual-role operator selected Cashier and
found that same transfer. The first opened the receipt once and verified
all six rendered rows in the popup. This was a browser receipt, not a
physical print or a PDF download. The second attached a PNG clearly marked
as a synthetic test, not a bank document. The original collector remained
the payment owner. Each action had its own verified four-file backup.

Immediate readback matched all 45 monitored checks after opening the
receipt. After attachment, only File changed (24 → 25). The new private
File belonged to the second operator, was linked to the exact Payment Entry
and matched the synthetic bytes. Excluding it reproduced the original File
digest. The original invoice, payment, GL, payment ledger and stock checks
were unchanged. The print audit was pending on both immediate readbacks.
A later read-only check found exactly one persisted `Print` Access Log for
that Payment Entry and `Clinic Payment Receipt`, attributed to the second
operator. Excluding it reproduced the original Access Log digest. No
manual flush, repeat print or repeat upload was used. Both staff accounts
were active; this is not a former-employee test.

## Account lifecycle boundary before the activation release

At this stage the staff directory displayed enabled state but had no
public activation action. The tested admin's User write permission alone
did not qualify a write path.

In the installed Frappe version, `Document._save` checks freshness at
`document.py:825`, runs validation at 831 and writes the User at 845.
`User.validate` calls `check_enable_disable` (`user.py:244,382–393`).
With a login manager, disabling another user invokes logout. When it
deletes an active session, `sessions.py:97–100` commits before the User
write. That can release the earlier lock and leave the account enabled
but logged out if saving subsequently fails. Disabling also clears three
notification preferences; re-enabling does not restore them.

No account was disabled or re-enabled in that earlier test. See the
controlled handover on `819b874` below for the subsequent write and
independent post-commit reconciliation.

## Outstanding invoices in Cashier

In separate Chrome sessions, the original cashier and the dual-role
operator in Cashier each opened Payments and made one invoice-list
request. Both saw all five outstanding THB invoices on the first page.
Invoice numbers, order, posting dates and outstanding amounts matched
each user's permission-filtered ERPNext list. The settled THB 500 invoice
was absent from both the response and the table.

Both lists and all 45 monitored checks plus the receipt audit matched
before and after. Neither operator selected an invoice or collected money.
This does not test pagination, customer labels or denial in other roles.
The native resource request uses the signed-in user's permissions, not a
Cashier workspace header.

## New consultation for the payment recovery test

Reception searched by practitioner name and selected the exact synthetic
practitioner for 18:00–18:30 on January 1. Native link search succeeded,
but the optional Healthcare Practitioner resource lookup returned 403.
The browser displayed only the practitioner ID in the dropdown. The
operator knew the expected ID from the fixture; this does **not** establish
that staff can distinguish similarly named practitioners. The installed
DocType uses `practitioner_name` as its title but has
`show_title_field_in_link` off. No permissions or site settings changed.

The first backup preflight stopped while the queue was nonempty, before
creating a backup or sending a booking. After confirming unchanged state
and an idle worker, the new backup passed four checksum checks. One
booking request produced an Open appointment and a private Event with
the patient and practitioner as participants. The native Event also had
one linked Communication with medium Event, not an email. The appointment
Version recorded the Event link and changes from zero to null for paid
amount and queue position. Neither change represented a payment.

After a separate verified backup, Reception confirmed check-in. The
browser verifier stopped at submission without a success receipt. In the
window from 10 seconds before to 30 seconds after the recorded intent,
the web service logged one check-in POST (HTTP 200) and two appointment
views (both HTTP 200). No second check-in was attempted.

Independent readback found the same appointment Checked In at position
1, one new transition Version and one matching check-in witness. The
appointment's `_seen` changed from null to a list containing only the
Reception actor. The other appointments, calendar links and all other
monitored datasets, including invoices, payments and ledgers, matched.
This verifies the saved check-in, not the original confirmation screen.

A fresh Reception session opened that appointment once. The visible
identity, date, time and Checked In status matched the independently
verified revision. The recovery run sent no business write and recorded a
separate readback result, leaving the missing original receipt untouched.

### Consultation and handoff

The assigned doctor saved an empty consultation draft, submitted that
same encounter, then published it to the shared billing queue. Each
action used a separate backup and a single confirmed request. All 12
backup file checksums matched. Marley marked the appointment Closed on
draft save, before the encounter was submitted. The encounter became
Completed on submission. Its native print defaults were symptoms off and
diagnosis on; neither flag indicated that clinical content was present.
The encounter's seen list changed from null to the assigned doctor only.

Publication created one shared handoff for one consultation, with no
medication, lab or procedure orders. The active non-stock consultation
item had a THB 500 selling price. This was not an invoice or a payment:
the 45 monitored checks and settled-receipt evidence matched immediately
before and after publication, and there was no invoice line for this visit.

### Consultation invoice

The cashier reviewed one consultation in the shared queue. The estimate
and native invoice preview each showed THB 500. The review issued no
invoice and changed none of the monitored records. A busy queue stopped
the initial backup before it created any output. After a fresh state
comparison and verified backup, the cashier issued once. The resulting
submitted invoice was Unpaid, with THB 500 outstanding, one appointment
line and `update_stock=0`. GL debited receivables and credited income
THB 500 each. The payment ledger recorded THB 500 due.

The invoice line's `price_list_rate` and `base_price_list_rate` were zero,
not its selling price. In the installed Marley `set_healthcare_services`
(`healthcare/healthcare/custom_doctype/sales_invoice.py:44–47,86`), the
mapper assigns `rate` and calculates `amount`. Here the rate, amount,
net and base values were all THB 500, with no discount. The same field
pattern was present on the prior paid consultation. No price was edited.

### Cash collection with a lost response

The first browser stopped before confirmation because its payment method
selector did not match. No receive request reached the web service and
the native records matched the unpaid baseline. Before collection, five
rows changed only in `idx`. Substituting their backed-up indices in memory
reproduced the original digests across 89 tables. No site data was edited.
The operator used a fresh verified backup and separate browser profile.

The cashier confirmed Cash once. The relay received a genuine HTTP 200
with the matching invoice, payment and zero balance, then withheld that
response from the browser. The page showed the uncertain-result alert,
disabled confirmation and payment method selection, and retained the
pending marker. Web logs showed one receive POST. The original browser
profile was preserved, not reopened or cleared.

Native readback found one submitted THB 500 Payment Entry allocated to
the new invoice. Its balance was zero and its status Paid. Cash was
debited THB 500 and receivables credited THB 500. The payment ledger
offset the invoice with THB −500. The five prior outstanding invoices
retained their balances. This does not prove server-side idempotency or
that a second submission would be safe.

The first reconciliation stopped because the history observer also
mirrors the global Payment Entry Reference digest. Both copies matched
their respective before/after tables. Exactly one allocation was added;
all other references and the earlier receipt were unchanged. The
read-only reconciliation passed without another payment request.

A different active staff account selected Cashier and searched by invoice
and posting date in a fresh session. Exactly one receipt matched the
payment, invoice, customer name, date, Cash method and THB 500 amount.
Selecting it did not print or attach a file. The post-search native
snapshot matched the settled state. History confirms the payment; the
zero balance was verified in ERPNext, not inferred from the search.

### Pharmacy-only navigation

An enabled Stock Manager with only the PHA workspace opened
`/clinic/payments` directly. The CAS-03 guard showed Permission denied.
The payment page and its forms were absent. The browser forwarded no
business RPC. Before navigation, one Account, one Customer and the paid
invoice had changed only in `idx` since the peer search. Substituting the
backed-up indices in memory reproduced the earlier table digests. The
fresh, unmodified native snapshots matched exactly across navigation.

This proves UI denial only. The account had native non-share Payment
Entry read permission but lacked Sales Invoice and Company read. No
history, print or attachment endpoint denial was exercised.

## Medication without charge

Both installed Medication Linked Item rows were billable. In the installed
Marley `medication.py`, `update_item_and_item_price` disables an existing
linked Item when it is non-billable (lines 95–122); `insert_item` also
initializes a newly created non-billable Item as disabled (line 145).
The installed `patient_encounter.py:541–550` linked-item search excludes
disabled Items. Clinic's `runtime/cashier_estimate.py:443–451` separately
withholds issue when the handoff contains a no-charge medication.
Switching an existing medication to non-billable is therefore not a safe
way to test free dispensing. No medication was changed. Mixed and wholly
free native posting remain unverified; a missing price is not a free line.

## Staff activation — controlled private UAT cutover

Selective tree `6124e5b` applied only 17 files from `5b42bfc` and
`44b63d4` to `abb1eb9`. Typecheck and native build passed (chunk size
warning). App: 5,187 passed; Clinic: 11,699 passed, 41 skipped; Photos:
2,352 passed, 14 skipped.

All 15 backup hashes matched before detaching the previous backend.
The relay was unavailable for about 160 seconds. The four replacement
services started on the same site. The worker was idle and the scheduler
running. Private, host and backend checks returned HTTP 200 for four
routes including staff management, with seven asset hashes matching.
All 45 business comparisons matched before and after reopening. No restore
was performed.

The synthetic admin opened the exact disable review in Clinic UI.
The first operator confirmation failed local JSON format validation
before dispatch. No intent or activation POST was observed. Independent
readback matched the pre-action snapshot, including the enabled account
and 34 sessions. The abandoned review and backup are not reusable.

After independent review, a new isolated run used a fresh UI review
and a four-file backup bound to the complete pre-action evidence.
The exact account review returned HTTP 200. The only activation POST
returned HTTP 403. The native before and after snapshots were identical:
the collector remained enabled with 34 sessions, no additional logout
records, and unchanged permissions, preferences, Contact and ledgers.
No new Contact job was observed. This is a failed acceptance case, not
a successful disable or proof of a particular permission failure.
No replay, inverse action or disabled-collector handover was attempted.

### Native authority follow-up (pre-deployment evaluation)

An isolated read-only evaluation of the two proposed gateway methods on
the installed site changed activation eligibility for the other synthetic
collector (Pharmacy and Cashier) from denied to allowed. The same account
remained ineligible for profile editing and for an already-enabled
transition. No account, role or receipt was modified. This was not a
browser write test and does not explain the earlier collector's HTTP 403.

The installed `get_sessions_to_clear` selected 100 of 184 session rows.
At the last observation 175 were newer than the native expiry threshold.
`User.on_update` only performs its extra forced clear on a user type
change, not an enabled-only change. Do not assume the remaining sessions
would be unusable, or classify the handover as accepted. Recheck after
natural expiry or qualify a separate synthetic case. Do not replay the
previous action or change site session policy to make the test pass.

### Former cashier handover — controlled UAT, 819b874

The selective release added the runtime changes from `8c979bd` and
`2ae6dd8` to `6124e5b`, with unchanged browser assets. All 15 cutover
backup files matched their hashes. The relay stop-to-start interval was
123 seconds. All 45 monitored datasets matched before reopening and
afterward. This was not a restore drill.

The new case used the original single-role cashier, not the dual-role
account above. Each action had its own fresh Clinic Admin review, online
backup (four verified files), confirmation and independent status GET.

- Disable: one POST and one status GET, both HTTP 200. Native User was
  disabled; all 34 sessions disappeared and 34 logout records were added.
- While disabled, another cashier used their own login and found the
  exact settled THB 570 cash receipt in Clinic UI. A separate native read
  confirmed the Payment Entry owner remained the disabled cashier.
  All 45 datasets matched across the lookup.
  No payment, printing or attachment action was attempted.
- Enable: one POST and one status GET, both HTTP 200. Native User and
  Notification Settings were enabled with zero sessions. A fresh Chrome
  login reached the Cashier workspace and created one new active session
  distinct from the original 34. One successful login explained the
  activity difference. The User payload digest changed on login; last
  login advanced, but the digest alone cannot isolate every changed field.

Within the 45 monitored datasets, both account changes affected only
Contact, Contact Email, DocShare and Has Role. User, Notification Settings,
sessions and audit records were checked separately. Contact data, role
membership, business documents and GL, payment and stock ledgers remained
unchanged. Each window had one finished site/actor-matched `create_contact`
job and no new failed jobs in the observed default queue. The job description alone does not identify
the target. Contact audit metadata changed. Native re-enabling did not
restore `allowed_in_mentions` or `thread_notify`. No preferences were
manually reset.

The previous 403 did not recur. This does not identify its exact cause,
establish session revocation above the native selection limit, or certify
concurrent use or production readiness.

### Receipt permission and free-item checks — 819b874

Native document permission checks on the same synthetic THB 570 payment,
ignoring shares, gave the following results. These are permission checks,
not requests to print or attach anything.

| Actor | Payment Entry read / write | Sales Invoice read | Company read | Customer read |
| --- | --- | --- | --- | --- |
| Pharmacy only | yes / yes | no | no | yes |
| Cashier | yes / yes | yes | yes | yes |
| Pharmacy + Cashier | yes / yes | yes | yes | yes |

The shared receipt logic requires a Cashier session and readable linked
documents. Pharmacy alone lacks two of those document permissions, but the
workspace restriction does not remove its native Payment Entry rights.
The five receipt/history/evidence test files passed 217 checks on this
release. The earlier browser denial stopped before any business RPC;
neither that result nor these checks establish live RPC denial for
history, printing or upload.

To look for a genuine negative case without changing access, both
credentialed Cashier actors were checked against all seven submitted
customer receipts owned by those two accounts in the test company. All
five permissions above passed for every pair, and both actors could
create File. These predicates alone do not authorize every receipt
operation. They did not provide a case with a denied linked document.
No permission was withdrawn to manufacture one.

An aggregate check also found one other enabled account mapped only to
CAS without general non-share Payment Entry read. It was not among the
authorized test logins used here. Role mapping does not prove a usable
browser session or permission on a particular document. No login, reset,
grant or account change was attempted for it.

Both linked medication Items were enabled and billable. The installed
Sales Invoice Item has `is_free_item`, but the site had no Pricing Rules,
zero-rate Item Prices, free or zero-rate Sales Invoice Items, or zero-total
Sales Invoices. The parent Medication lacks `is_billable`; it is a linked
row field here. No medication, price or billing policy was changed. A
free-item field alone does not demonstrate a supported path from a
prescription to invoicing and stock delivery.

The installed ERPNext Product Discount path is not equivalent to marking
a prescribed medication free. `erpnext/accounts/doctype/pricing_rule/utils.py`
sets `pricing_rules` and `is_free_item` on the free item (762–765), then
matches or appends a rule-specific line (787–806). Clinic's
`runtime/cashier_estimate.py:32–47` rejects nonempty pricing-rule provenance
on an explicitly free medication, and the issue path at 443–451 does not
issue a no-charge medication handoff. A promotion may add a different
quantity than the doctor ordered. No Pricing Rule was created and no
prescription or stock mapping was changed.

An alternative, discounting the original medication row by 100%, would
avoid adding a second line but does not supply the Doctor's no-charge
authorization. The installed Pricing Rule has a percentage field; there
were no active rules or promotional schemes and no submitted Sales Invoice
Items with a 100% discount. In this release, mapped billable rows must
retain the positive source price (`cashier_estimate.py:349–364`) and
posting rejects a nonzero line discount (`cashier_posting_guard.py:488–489`).
No discount was applied. Supporting this option would require an approved
decision about who authorizes the exact medication and quantity, plus
invoice and stock reconciliation. This is not a configuration-only fix.

### Supplier payment reconciliation — 819b874

A read-only native check identified one submitted, paid THB 31 supplier
invoice for the synthetic Pharmacy operator, linked to two lines of a
single receipt. Its two submitted supplier payments allocated THB 10 and
THB 21. The six GL entries balanced per voucher; the payable ledger had
+31, −10 and −21 against the same invoice. Neither the invoice nor the
payments generated a Stock Ledger Entry. The receipt's own stock effects
are outside this three-voucher check.

In a fresh Chrome session the dual-role operator selected Pharmacy and
used Find purchase invoice. The exact submitted invoice showed zero
outstanding. Find was the only button in the settlement panel; neither
Submit nor Pay was available. The web log showed one successful login
and one successful `supplier_settlement.detail` request, with no other
POSTs in the observation window. The initial receipt list request was
blocked locally to isolate the lookup. All 45 monitored datasets and
the native invoice projection matched before and after.

The release's supplier and selected cashier tests passed 360 checks; the
supplier settlement UI and transport passed 55. `payment_status` needs
the original review and exactly one qualifying later payment. A fresh
invoice lookup can confirm the current balance, not recover that review
or prove that a particular interrupted payment succeeded. Do not repost
based on a missing or ambiguous status.

### Lost supplier payment response — controlled UAT, 819b874

This was a new synthetic transaction, not a retry of either settled
invoice. The Pharmacy + Cashier operator explicitly selected Pharmacy.
The native preview of one standalone, unbilled receipt (1 × THB 5)
left all 45 monitored datasets unchanged. Save, Submit and partial
payment each had a separate confirmation and a separate four-file
backup with verified hashes. No money was transferred.

1. One Save created one linked Purchase Invoice draft and one line.
   One Submit completed billing of the receipt, left THB 5 outstanding,
   posted two balanced GL entries and one payable ledger entry of +5,
   and made no stock movement.
2. Pharmacy recorded THB 2 Cash once. The test relay retained the
   genuine, validated HTTP 200 result and dropped delivery to the browser.
   Clinic UI showed uncertainty. In the same tab, **Check payment status** sent
   the original reviewed values to `payment_status` once. Web logs showed
   one `pay` and one `payment_status`, both HTTP 200. No second payment
   was sent.
3. The upstream message, recovered message and independent ERPNext
   readback identified the same submitted Payment Entry and exact THB 2
   allocation. GL debited supplier payables and credited Cash by THB 2.
   One payable ledger entry of −2 left THB 3 due, matching the Partly
   Paid invoice. No stock or unrelated ledger change was observed.
4. A fresh Chrome login and one invoice detail request showed THB 5
   total and THB 3 outstanding. The action to record another payment
   was available for the remaining balance and was not used. All 45
   datasets matched the post-payment snapshot before and after lookup.
   Leave the remaining THB 3 unpaid; do not replay this case.

This establishes same-tab recovery after loss of a successful response,
not a server-side idempotency guarantee. The fresh session confirmed the
balance only, after recovery. It did not recover an interrupted request
from a closed tab or prove the identity of a payment from balance alone.

### Supplier payment excluded from patient receipt history — 819b874

The dual-role actor owned the submitted THB 2 supplier payment above and
had native non-share read access to it. On the same posting date, one
customer receipt was eligible for this actor and did not match the
supplier payment identifier. In a fresh Chrome session the actor explicitly
selected Cashier and searched History once by the exact supplier Payment
Entry identifier and date. The live history endpoint returned HTTP 200,
an empty list and `has_more: false`. The UI showed no matches and offered
no receipt selection, printing or file upload. The web log contained one
login POST and one history POST, with no print or attachment request.
All 45 monitored datasets matched; the observer recorded only a new
login and session. No additional payment was made.

This is a negative result for the Customer/Receive filter on an otherwise
readable Supplier/Pay document, not a denied session or a 403 test.

### Restricted Cashier: receipt history denied — 819b874

Clinic Admin used Add Staff once to create a new synthetic System User
with only the direct `Clinic Cashier` role. The native Contact matched
the user and primary email. No welcome email was sent. The native Forgot
Password form produced one message addressed only to the new account in
internal Mailpit. Password setup cleared the reset key and started one
session. A fresh Chrome login started a second session.

The account could open the Cashier workspace but lacked Payment Entry
read permission, both generally and on the known THB 570 Customer/Receive
receipt, with and without shares. Searching by its exact identifier and
posting date through the normal History form produced one genuine
`payment_receipt.history` HTTP 403. No receipt or print/upload controls
were offered. The web log showed only login and history POSTs in the
lookup window. All 45 monitored datasets matched across that window.

Clinic Admin disabled the account once through Clinic UI. Independent
readback confirmed disabled User and Notification Settings, two logout
records and zero remaining sessions. No existing account's roles were
changed. Four separate pre-action backups passed 16 artifact checksum
checks. Across the four actions, only Contact, Contact Email, DocShare
and Has Role changed within the 45 monitored datasets. No stock or
accounting movement was recorded.

This proves denial of history for a Cashier lacking Payment Entry read.
It does not establish which permission check returned the 403, denial of
print or attachment RPCs, or loss of access to a single linked document
for a Cashier who otherwise has Payment Entry read.

### Remaining receipt and no-charge cases — 819b874

History renders print only for a selected result and attachment only
when that result has `can_attach` (`ReceiptHistory.tsx:197–206`). The
other controls require a confirmed collection and ready receipt
(`NativeCashierPaymentPage.tsx:630–663`). The two authorized test
Cashiers who could read the THB 570 receipt both passed the native
non-share Payment Entry write and File create checks. Switching
workspaces is not revocation. No payment was made to expose controls.
The receipt, scope and evidence suites passed 163 tests on the release
tree, including revoked and share-only cases. These are automated checks,
not live print or attachment denials.

On Marley 16.6.1, the Medication update path can disable the linked Item
when non-billable (`medication.py:95–124`); the encounter query selects
enabled Items (`patient_encounter.py:549`). Both UAT links were billable.
The Clinic estimate can represent an explicitly non-billable medication
at zero (`cashier_estimate.py:116–118`), but issue review rejects that
state (`cashier_estimate.py:450`, `cashier_visit_review.py:137`). This
affects mixed visits too. Wholly free visits have a second obstacle:
`dispensing_settlement.py:49–116` requires a positive invoice and an
allocated receipt. No zero payment, price override or change to a
medication master was attempted.

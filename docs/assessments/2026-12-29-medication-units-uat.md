# A8 — Medication units and order comments

## Native evidence

Read-only inspection of the existing private UAT (Marley Health 16.6.1,
deployed Clinic tree `cd98ffb842075d1fed65d0a00f72dc1420e47380`) found
14 Drug Prescription rows pointing to 14 distinct Medication Requests.
All 14 matched on Encounter, medication, Item, dosage, dosage form and
period. Each had one matching Medication Linked Item with the same stock
unit as the Item. Both comment fields were empty on all 14 pairs.

| Evidence | Observed | Meaning |
|---|---|---|
| Medication strength unit | Milligram | Unit of the recorded strength |
| Dosage form | Tablet | Pharmaceutical form, not a conversion factor |
| Linked Item and Item stock UOM | Nos | Inventory quantity unit |
| Item UOM rows | Nos × 1 only | No pack conversion established |

The site had no UOM Conversion Factor rows between those three labels.
Neither Drug Prescription nor Medication Request had `stock_uom` or
`patient_instruction` in native metadata. The installed service request
controller calculates quantity from dosage strengths and duration, then
accounts for repeats; this does not establish a stock conversion. No
quantity calculation, unit mapping or prescription was changed.

## Why an empty comment is not an instruction check

Both DocTypes have a singular `comment` field labelled Comment. Neither
has `comments` nor `lab_test_comment`. In the installed
`patient_encounter.py:268–280,304–315`, medication creation calls
`get_order_details`, which populates the request comment from `comments`
or `lab_test_comment`, not the singular prescription field.

In a read-only transaction, the installed mapper received an unnamed
in-memory Drug Prescription with a nonempty synthetic `comment`. The
resulting unnamed Medication Request had an empty comment. This was a
mapper check with no medication template, no insert, no submit and zero
transaction writes, not a clinical workflow or a persistence test.
The 18 monitored entries matched the A7 post-upload baseline.

The linked prescription input in `clinic_ui/endpoints/linked_encounter.py`
does not accept a dedicated instruction. The doctor and pharmacy reviews
display the request comment, not the original prescription or a separate
patient instruction. A blank comment cannot establish that a doctor gave
no instructions. No clinical note should be copied into Pharmacy to fill
this gap.

## Branch change and limits

The two bilingual reviews now label the existing field “Medication
order comment” / “หมายเหตุในคำสั่งยา”. Empty text refers only to the
absence of a comment on that order. This is a catalogue-only change,
with component tests for both languages. It does not add a new field,
change access, send instructions, or change any stock or billing logic.
The new text was deployed on the same private UAT on 2026-12-30 in
`69f10d7f1f4e1064d310e51d9dec24cc8b6f4dd1`.

The native findings do not certify a complete patient-instruction flow.
That would require an approved source, a way to transfer the exact text
for each prescription and a permission-preserving readback by Pharmacy.

## Recorded-order readback, 2026-12-30

All 14 submitted Medication Requests had a release marker. Thirteen
had invoiced quantity and a linked Delivery Note Item. This link alone
does not establish completed delivery. An initial Doctor check on one
such order did not verify the recorded state. An initial Pharmacy run
stopped at login because it expected a single workspace. The local
diagnostic logs are `doc-med/live-1.log` and `pha-med/live-1.log`
under `.superpowers/sdd/2026-12-30-checkout/`.

One synthetic order remained uninvoiced with no linked Delivery Note
Item. Its release marker verified, and it had a named read-only Pharmacy
share. In English at 1440×960 and Thai at 390×844, the assigned Doctor
opened the submitted encounter from its Closed appointment, reviewed
pharmacy access, checked current access and saw the recorded authorization.
The preauthorization facts and confirmation action were absent, as expected.
The Doctor comment label appears only before authorization and was not
verified live. No authorization was reset or submitted.

In both layouts the multi-role user chose Pharmacy, not Cashier. The
authorized queue showed one selectable order alongside the manual review
notice. Opening that same synthetic order showed the localized medication
order comment label and empty fallback. The response had a blank comment.
Each session made two native read POSTs, with no business writes.
The notice is page-wide: the deployed `runtime/dispensing_orders.py:72–103`
can flag a candidate linked to a Delivery Note Item. It does not identify
the cause for each omitted candidate or certify a dispensing failure.

All 18 deployment baseline entries and seven additional record sets
(Patient Encounter, Drug Prescription, Medication Request, Delivery Note,
Pick List, Stock Entry and Bin) matched after the checks. The two focused
component suites passed 99 tests on the deployed candidate. These results
do not cover a nonempty comment on UAT, a new prescription, actual
dispensing or a physical mobile device.

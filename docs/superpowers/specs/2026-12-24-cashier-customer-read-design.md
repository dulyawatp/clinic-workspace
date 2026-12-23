# Customer access for the base Cashier role

ERPNext validates a customer payment against outstanding references during Payment Entry insertion. That validation checks Customer **Read**; Select alone cannot satisfy it. Earlier successful tests used a dual-role user with independent Customer Read. The two failed requests must not be replayed. The recorded insert failure does not establish the precise native exception.

## Approaches

The clinic selected **A**: grant Customer Read to the existing `Clinic Cashier` role for all current and future holders. This supersedes the two-read base definition in the [site portability design](2026-12-23-site-role-portability-design.md). Per-customer sharing would require maintaining individual grants. A separate reader role would leave some cashiers unable to perform ordinary settlement.

## Contract

- Base role: Company, Sales Invoice, Customer — each Read only, level 0, not owner-limited. No new writes, Patient, ledger, report, export, print, share or supplier permissions. Existing native user restrictions remain in effect.
- Keep the supplemental Customer Selector definition and the Owner catalog unchanged. No automatic role assignments, user edits, DocShare or configuration edits.
- New sites receive all three grants. On upgrade, only the exact former base is eligible for an additive Customer grant. A site already at the new definition needs no writes. Other drift requires review, not repair.
- Deploy the compatible backend before the metadata change so existing roles remain usable during the transition. Verify effective permissions after apply. Reverting application code alone does not reverse a permission grant.
- Payment testing requires a fresh authorized scenario. No automatic retry, temporary application code, Core patch or Production rollout.

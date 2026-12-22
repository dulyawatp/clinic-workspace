# Assisted search across Clinic UI

Applies to existing and new screens in all six workspaces. People should be able to find a record using familiar information, without having to know a database key. Preserve exact ID lookup for users reading an identifier off a document.

## Approaches

Use a dropdown for a small, complete authorized set, a searchable list or autocomplete for larger sets, and filters for reports. Page-local filtering alone misses records. A global cross-role lookup would disclose data outside the selected workspace. Neither is a substitute for the native resource's permission-filtered search.

## Contracts

- Search accessible display fields before pagination. Keep existing company, status, date, currency and permission constraints. Do not add a field to search if the operator cannot see it.
- Search patients by name, surname, HN or phone where authorized; use visible identifiers to distinguish namesakes. Staff directories search display names and account IDs. Exact-account-only access does not grant directory discovery.
- Products and suppliers use names as well as codes. Cashier invoice search uses invoice number and billing customer name or ID, not an extra Patient read. Manager finance remains aggregate only.
- Provide Thai and English labels describing actual search keys. Keep the current term when paging; a changed term starts at the first page. Ignore superseded responses and clear stale results on loss of access. Keyboard and touch actions must work without selecting the first match automatically.
- Selecting a result retains its canonical native ID for subsequent operations. Searching must never submit a business write or replay an uncertain write.

## Verification

For each surface check familiar terms, namesakes, literal wildcards, empty results, page boundaries and loss of permission. Use synthetic records for UAT, verify identity and absence of unintended writes, and record unsupported search keys separately. Screenshots with offline examples are layout evidence only.

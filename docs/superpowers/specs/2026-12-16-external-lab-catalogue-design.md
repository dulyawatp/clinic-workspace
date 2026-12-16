# External Lab catalogue search

## Intent and approach

Staff need to find existing lab masters before creating duplicates and inspect records after a submission with an uncertain outcome. The user chose explicit partial search by test name or item code with paginated results over exact-name-only lookup. Exact lookup discloses fewer results but requires staff to remember the complete name. No initial catalogue dump or live typeahead.

## Proposed workflow

Provide a Thai/English search section in the existing clinical master workflow, independently accessible to authorized workspaces without exposing unrelated Admin controls. A staff member enters part of a test name or item code and presses Search or Enter. Show up to 20 authorized matches per page in stable order with previous/next controls. Select one to load its current details: test name, department, item code, active/disabled state, and reference price with currency when verified. Identify a reference price as distinct from a patient charge. Never infer a free service from missing pricing.

Only include templates satisfying the supported external lab configuration (billable No Result template with verified linked non-stock sales Item and consistent code). This describes configuration, not proof that Clinic UI created a record. No patient, order or result data. Do not silently substitute a different item, price list or currency. If no unambiguous applicable selling price can be verified, report price unavailable rather than choosing a row.

Distinguish invalid input, no accessible matches, access lost and temporary failure. Clear old results and discard late replies on query, account, workspace or permission changes. After uncertain create, allow a separate explicit search without replaying the write. A matching record neither proves which request created it nor releases the existing write lock.

## Boundaries and acceptance

Clinic app only. No Frappe Core patches, new permissions, write-switch changes, catalogue mutations or live deployment. Use server-discovered read availability and recheck current native document, list, field and company scope per request. Neither a workspace label nor a named role is sufficient. Enforce session, workspace and CSRF checks. Use a fixed projection, literal text search, bounded pagination and no hidden-field search or unauthorized counts. Existing write restrictions remain unchanged.

Verify offline using synthetic permitted, denied, revoked, duplicate, ambiguous-price and stale-response cases, including custom-role access with writes disabled. Check keyboard and mobile operation in both languages. Installed acceptance remains separate on the existing UAT only.

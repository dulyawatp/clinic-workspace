# Open an existing Doctor visit from Patient History

## Intent

Doctors should be able to return to a specific linked encounter, including
its existing orders, even when they did not arrive from that visit. Browser
Back alone cannot do this. See the [UAT baseline](../../assessments/2026-12-30-submitted-visit-history-uat.md).

## Approaches

1. **Approved:** use the native Patient Encounter `appointment` Link and
   the existing linked workspace. This restores the full visit, provided
   the Doctor can access that exact appointment and encounter.
2. Opening the saved Encounter summary by ID alone needs less information
   but omits procedure orders. It does not meet the intended workflow.

## Boundaries

Show a localized open-visit action on eligible native history cards for
the Doctor workspace. Do not infer links from patient, date or practitioner
alone. Preserve current summaries and paging when no authorized link can
be established. Reuse existing linked-visit authorization and identity
checks on navigation; do not create a visit or modify records by opening one.
No new DocType, permissions, role grants or clinical data in the timeline.
Verify both successful and unavailable paths, then use the existing
submitted synthetic encounter on private UAT in Thai and English.

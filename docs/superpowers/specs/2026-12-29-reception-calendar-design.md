# A4 — Native appointment calendar

## Intent

At `/clinic/appointments`, Reception needs to find real bookings by day,
week, practitioner and appointment type. Doctors need the same date views
for their own assignments. The live route currently renders a list, while
the richer `CalendarView` uses fixture availability. Keep fixture data and
dates out of the native path.

## Approaches

Use the approved permission-filtered Frappe ORM approach. On private UAT
for December 29–January 4, Marley `get_events` returned three Doctor rows
outside the requested dates; a same-user `frappe.get_list` returned none.
The Reception sets agreed. This observation does not establish the cause.
Do not change core or use raw event results as the Clinic authorization
boundary. Filtering the old all-date list in the browser would still hit
the 200-row detector before date and workspace scoping.

## Calendar experience

Start on the site's current date. Day shows that date; Week displays seven
consecutive dates from the selected date; List shows the same seven dates
as a chronological agenda, consistent with the existing calendar. Provide
previous, next, today and a date input. Show the actual range. Week groups
appointments by date, stacking days on small screens. Keep simultaneous
bookings distinct, show time and status, and open the existing detail page.
Preserve cancelled status in the list without presenting it as occupancy.

Provide searchable doctor and appointment-type choices from authorized
calendar rows, with clear/reset controls. Distinguish doctors with equal
labels without requiring typed IDs. Never list another doctor's schedule
in DOC. Loading, unavailable, empty and filtered-empty are distinct.
Use Thai and English, keyboard navigation and responsive layouts.

An empty calendar cell does not prove availability. Reuse the existing
Reception booking flow with the selected date, not any patient identity
in the URL. Only request Marley availability once the user selects an
authorized patient and the required booking context. The installed
`get_availability_data` calls `validate_visit_access` before resolving slots.
Do not infer slots from gaps, bypass leave or capacity rules, or add writes
to the calendar. A3 controls remain on detail.

## Data boundaries

Use a dedicated native read for an authorized REC or DOC workspace, bound
to the browser session and epoch. Derive the date window on the server
from the chosen view and optional ISO date. Use the branch's complete
date-filtered ORM approach; no all-date fetch or fixed appointment count.
Keep the queue's site-today contract separate. Scope REC by the existing
company and service-unit profile and DOC by current practitioner. Recheck
document, patient, field and mask access before projection. Keep the
existing role-specific patient representation; no new contact details,
clinical content, raw Patient keys or practitioner master access.
Only expose authorized appointment practitioner and type labels. Do not
guess missing labels. A failed read must not appear to be an empty day.

Preserve existing non-enrolled and proxy paths. No new grants, custom
locks, business restrictions, SQL, migration, core edits or new dependency.
Validate completeness above 200 in automated tests. On UAT use existing
authorized synthetic appointments and record actual counts. Never seed
bulk visits by direct API or claim live high-volume acceptance from fixtures.

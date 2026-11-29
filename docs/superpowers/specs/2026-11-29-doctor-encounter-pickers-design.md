# Doctor encounter pickers and multiple medication rows

On the native linked Doctor encounter, opening a Diagnosis, Symptom, or Medication picker should show up to 20 authorized Frappe options before typing. Typing filters via server search, not just the first page. Use the same interaction for the associated medication fields. Support keyboard opening and dismissal and preserve loading, empty and denied states. Do not query locked or unopened controls.

Doctors can add multiple new medication rows before one **Save draft**, and remove unsaved rows without affecting the others. Keep each row's choices independent. Do not save incomplete rows or imply that saving a draft issues a prescription. Keep existing saved-row edit and uncertain-save protections.

Use the existing permission-filtered lookups and medication `add` array rather than hardcoded options, a full catalog download, or one save per row. No API authorization, site configuration or deployment changes.

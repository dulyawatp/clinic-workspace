# Marley prescribing workflow in Clinic

Keep the Clinic Doctor encounter layout and controls, but follow Marley's prescribing sequence:

**Medication → Drug Code → Dosage → Period → Dosage Form**

Open Medication to browse up to 20 orderable choices from Frappe; typing searches the permitted catalog. After selection, show only eligible linked stock Items. Auto-select a sole eligible Item only when the server confirms the eligible list is complete. With no eligible Item, explain why the row cannot be saved. Changing Medication clears Drug Code. Keep each unsaved row independent, add or remove rows, and save them together. Preserve existing edits and issued records, including older rows that have only a Drug Code.

Use the existing linked encounter authorization and native document/field permissions. Revalidate each new Medication–Item pair on draft save and before issuing linked draft rows; do not rely on lookup results. Never reveal inaccessible names or use privileged fallback. Save draft does not issue orders; Submit continues to use Marley. No permissions, production configuration, real records, or live deployment changes in implementation.

**Alternatives:** A visual-only change keeps the wrong stock-item-first behavior. Sending doctors to Desk avoids duplicating the workflow but leaves the Clinic encounter. Use a Clinic interface backed by authorized Marley records instead.

## Clinical procedure ordering

In the same encounter, **Add procedure** opens a searchable picker of enabled, readable Clinical Procedure Templates. Stage several rows, remove unsaved rows, and save them with the rest of the encounter. A row represents one session; ordering multiple sessions is out of scope. Preserve existing native rows and issued requests. On submit, Marley creates the linked Service Requests; Clinic does not create a performed Clinical Procedure, post stock, or create an invoice. Do not overwrite any existing order, appointment, or billing linkage. All new synthetic fixtures must be fictional and relevant to aesthetic and beauty clinics.

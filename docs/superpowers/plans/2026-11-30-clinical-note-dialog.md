# Clinical Note dialog implementation plan

**Goal:** Let Doctor add or edit a native Clinical Note from a saved draft encounter without leaving Clinic or saving other work.

**Approved design:** Open Add note and Edit in the same accessible dialog. Show patient and visit context without link pickers. Save note closes the dialog and updates the list on success; a rejection preserves the text. A dialog rather than a separate page or inline composer keeps the encounter visible while distinguishing this action from Save draft.

**Architecture:** React sends only the existing `clinical.note` operation. The enrolled Python endpoint derives Marley’s native link fields from the visit, persists the note with ordinary Frappe permissions, and returns the visit projection. An encounter version mismatch cannot silently rebase unrelated edits.

## Delivery and verification

- [ ] In `production_linked_save.py`, test and implement note-only persistence without saving or inserting the encounter. Exercise native denial, mismatched visit, and stale edit behavior.
- [ ] In `LinkedVisitWorkspace.tsx`, implement the dialog and test keyboard dismissal and focus, dirty encounter preservation, note-only payload, read-only visits, note save failure and ambiguous outcome without replay. Preserve the existing text formatting and English/Thai support.
- [ ] Review both diffs together; verify in an isolated snapshot with no live note writes or permission changes. Do not equate local fixture results with installed UAT access.

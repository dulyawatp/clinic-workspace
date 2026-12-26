# Duplicate an applied layout from the template list

Clinic Admin selects **Duplicate** next to a saved layout in the template
list, never in the editor. Use the current applied `Print Format.format_data`
at click time, including the initial saved layout when no draft exists.
Never use `draft_data`, unsaved edits or the draft-first editor response.

## Approaches

The selected approach is applied-only (B). Copying the visible version
could include a shared draft; a chooser would let the user select it.
Neither meets the requirement. A focused read of the applied layout avoids
copying the entire native document, settings or permissions.

## Boundaries

Reuse the authorized list and native Read/Create checks. A user need not
be able to edit the source. Start a new form with a blank title and an
independent layout. Preview as a new format. Only explicit Create inserts
a new disabled format. Never change the original, apply a draft, select a
default, distribute to doctors, or touch issued certificates. Keep the
ordinary editor's shared-draft workflow and uncertain-write recovery intact.

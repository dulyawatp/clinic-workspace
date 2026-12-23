# Clinic Admin: native print layout editing

Clinic Admin should arrange a new Clinical Note print layout without opening
Desk or writing code. Frappe remains the only store, draft/publish service
and renderer. Use the existing ADM-03 page and the admin's own permissions.

## Approaches

The user chose a React editing surface using dnd-kit and native `format_data`
over sending staff to Desk. The installed Vue pages depend on Desk and can
fetch a real sample record. Do not embed them, clone the renderer, create a
custom DocType, or store a second layout format.

## First usable slice

Open the editor on demand. Search by template name or field label. Add and
move sections, static text and fields between one or two columns, including
empty columns. Support drag handles, keyboard operation and explicit move
buttons. Edit text, label, alignment, bold and size. Show Thai and English
with fictional examples. A layout canvas is not a PDF preview.

Use native sections, columns and fields, including `Static Text`, `patient`
and `practitioner` Link fields. A Link is not a verified display name.
Do not expose note text, raw HTML, executable Jinja or arbitrary CSS inputs.
Do not silently discard unsupported layout settings. Keep legacy Jinja
templates and issued PDFs unchanged. Never auto-convert or issue from the editor.

## Native boundaries

Use site-scoped permissions, fresh ADM session and native field authority.
Use the selected format's `modified` revision and native draft/apply behavior.
The native draft is shared by authorized editors. Require confirmation before
taking over an existing draft, including on reload. Do not infer draft ownership
from `modified_by`: unrelated settings edits also update it. Reject stale
revisions, show conflicts and let the operator reload.
Do not auto-retry uncertain writes. Publish is not distribution to doctors.

The pinned builder serializer and unsaved native HTML preview accepted a Thai
heading and two synthetic links, without DB writes. Persisted round-trip,
renderer setup and certificate-specific fields remain separate proofs.
The standard preview endpoint can select a persisted record when no name is
given; never rely on that fallback. Use only synthetic preview data.
The new builder defaults to Chromium, absent on UAT. Keep existing Jinja
printing operational. Do not install software, open outbound networking or
switch the site's default engine as a side effect of editing.

## Approved preview exception

Creating or applying a Print Format normally queues an automatic thumbnail
from a persisted record. Use Frappe's `extend_doctype_class` only to skip
that enqueue for the exact disabled Clinical Note layout being created or
applied by this editor. All unrelated saves retain native behavior. Without
the extension, withhold create and apply but allow native draft saves.
Applying a draft must preserve other print settings and leave the format
disabled. Activation and clinical distribution are not editor actions.

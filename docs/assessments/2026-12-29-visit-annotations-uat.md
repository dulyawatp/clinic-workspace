# A6 — Drawing activation on private UAT

## Scope

The operator enabled drawings on the existing private UAT only, after
approval. The deployed A4 release and the [A5 photo pair](2026-12-29-visit-after-uat.md)
were retained. This setting applies to the site, not just the test doctor.
No production setting, role, permission, consent or photo was changed by
activation.

## Configuration and recovery

Before activation the operator verified a fresh online backup: database
dump (894 tables and six sequences), site archive (65 members), separate
site configuration, owner marker and 18-entry baseline. Both original
photo hashes were present in the private archive. Manifest SHA-256:
`19426abf793a1b5facac410a5d1f5c52230a57bdbebae09eac142a56fcf5de58`.
This was not a restore test. Restoring bytes alone does not establish
the filesystem identity checks required for subsequent drawing reads.

The site key `clinic_visit_photo_annotations_enabled` was absent. Native
Bench `set-config` with `-p` and `True` added only that Boolean. The
operator checked the expected serialized bytes on the backend, worker,
scheduler and read-only websocket site mounts. Common configuration and
owner marker were unchanged. The 18 monitored entries matched immediately
after activation.

| Site configuration | SHA-256 |
|---|---|
| Previous | `268e848ac416c580ea5fde7b72e632c539f8ddce1c5fd92fff815781236d0f01` |
| Enabled | `ec99df12d89fb5c456ac68c0dda9fa7f628184f4606c99447af35f00496a8290` |

The A4 verification scripts retain their original configuration pins.
For an approved rollback, stop new drawing work, reconcile outstanding
operations while status is still enabled, and verify no configuration
drift. The controller inspected Frappe 16.54.0 in the running backend:
`frappe/commands/utils.py:952–970` parses the value only with `-p`,
and `frappe/installer.py:685–724` deletes the key for the string `"None"`.
For this version, pass literal `None` **without** `-p` to remove the key.
Verify the original bytes, other settings and live services afterward.
This was a source inspection, not a rollback test.

## Runtime checks

The backend and worker each matched the deployed tree for 21 selected
Python files covering annotations and publication. The registered worker
subscribed to `short` and shared the backend's sites volume. Fresh backend,
worker and scheduler contexts saw the enabled flag. The managed-share
check passed. These checks do not prove successful worker publication.

## Linked draft

The assigned physician reopened the rescheduled A5 visit in Clinic UI.
Both originals were visible, the native pair response advertised drawings,
and Save draft was available. The doctor saved one empty draft without
submitting it. The private pre-dispatch appointment record, acknowledged
Encounter ID and independent database readback agreed.

The installed Marley Health controller sets the appointment to `Closed`
in `PatientEncounter.on_update`. The appointment changed from `Checked In`
to `Closed`, but the single linked Encounter remained a draft (`docstatus`
0). The assigned physician retained native write permission on both
documents. No orders were submitted and neither original changed. Only
the Patient Appointment digest changed among the 18 monitored entries;
the new Encounter was verified separately. No annotation versions existed
at this checkpoint.

A second online backup captured the linked draft before drawing. Its
database dump contained 894 tables and six sequences. All 65 site archive
members matched the pre-activation archive by name; the only file content
change was the approved site setting. The five-artifact manifest SHA-256
was `ea7333a0d7228b0a68f6c16e4ad18647201769cb79275ac9ccf12a7056dbd820`.

## Reopening the linked draft

The first read-only operator stopped when the application replaced the
appointment launch URL with the existing Encounter URL. The operator now
requires a matching appointment and draft ID on both reads, including
the second read after navigation. No application change was needed.

The assigned physician reopened the draft from the Closed appointment.
The browser verified both originals in the grid and expanded comparison.
Both drawing dialogs reported version 0, write access and no pending key.
The rectangle tool was enabled. The independent observer matched the
pre-drawing state before and after this check. No drawing was submitted
during this step.

## Saving the two drawing layers

The physician drew one rectangle per image in separate browser sessions.
Before used a mouse in English at 1440×900. After used Chrome touch
emulation in Thai at 390×844, not a physical phone. The two marks were
offset deliberately: approximately 30–60% of each axis on Before and
40–70% on After.

Each slot was submitted once at expected version 0. Neither `pending`
response counted as a save. The observer verified publication against
the submitted drawing and author. In each browser session the operator
checked the original request key. Both status checks returned
`committed` at version 1. The editor loaded that exact version and showed
the saved status. Before was confirmed before starting After.

## Reopen and History

In a fresh English desktop session the author reopened both drawing
dialogs in the linked draft. The version labels and native version-one
rectangle data matched their respective slots. In Patient History, the
same Encounter showed both original images in the grid and comparison
dialog. This verifies original comparison in History, **not** an overlay
or an editor there. No pixel-level comparison of rendered marks was made.

The final independent check verified each author's binding, original
request key, canonical drawing bytes and published private File. There
were 17 published photo operations in total, two drawing drafts and two
versions. Only two File rows were added among the 18 monitored entries
since the linked draft checkpoint. Original images, appointment, Encounter
and monitored accounting and stock records were unchanged by drawing.
All ten services were running, the worker idle and the queues empty.

This verifies one authorized author on the deployed release. It does not
prove nonauthor isolation, revocation, concurrent edits, additional versions,
recovery from interrupted publication, or drawing behavior on a physical
phone. Annotation remains enabled on the approved UAT only.

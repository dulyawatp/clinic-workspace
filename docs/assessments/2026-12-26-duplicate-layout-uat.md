# Duplicate applied layout — existing private UAT, 26 December 2026

**Core scenario passed.** The deployed Git tree is
`61144bdfbf537d9476b6b53b2bfcf7b83ecedc7e`: `7450e70` plus just the
`9cce005` and `101fc84` changes. This is not acceptance of branch HEAD,
other refactors, or production readiness.

## Release and recovery

- The targeted build passed typecheck, native build, 4,631 app tests and
  10,911 Clinic tests (41 skipped). All 277 backend files were checked
  against Git; only the three print layout modules differed from UAT.
- Stopped ingress and quiesced the application. Scheduler exited 143 and
  web exited 137, not OOM; these were not clean exits. No remaining
  backend HTTP connections, active worker or queued jobs at capture.
  Same DB, site, queue and private ingress. Verified 894 database tables,
  six sequences, 58 site archive members, Redis RDB and ten checksums.
  Backup integrity is not a restore test.
- Preserved the previous containers stopped. Backend, web, worker and
  scheduler ran with zero restarts at final readback. Verified the
  restricted backend route, original TLS endpoint and seven asset hashes
  from host and backend. Scheduler held its lock; ten scheduled job types
  recorded execution after restart. One idle worker, queues empty.

## Clinic UI acceptance

1. An authorized Clinic Admin created a disabled synthetic source with
   applied text A, then saved shared draft B. Normal opening returned B.
2. Duplicate from the list opened a blank title with A. The native
   preview returned a one-page PDF (37,939 bytes) with A, the sample
   footer and no B. Closing without creating left no copy.
3. A second duplication followed by one explicit Create produced exactly
   one disabled copy with matching applied layout and no draft. A fresh
   login confirmed both records. The complete source row, including
   revision and draft, was unchanged from before the first duplication.
4. Read-only checks matched all 67 pre-existing formats, Clinical Note
   default, note types, notes, File records, DocShare, invoices, payments,
   GL, payment ledger and stock ledger. Both synthetic formats remain
   disabled. No issuance or live payment was performed.
5. A Reception-only account saw permission denied on ADM-03, no editor
   or Duplicate button and no layout RPC. This does not establish direct
   RPC denial or a read-without-Create case inside ADM. The installed
   Print Format permission rows grant Read and Create together to System
   Manager; no permissions were changed to manufacture a test account.

The preview check covers PDF content and UI readiness, not visual
inspection of the embedded viewer. The independent review passed the
core flow with the permission limitation above.

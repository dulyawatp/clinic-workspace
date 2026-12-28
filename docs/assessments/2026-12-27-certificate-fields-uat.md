# Certificate layouts — private UAT, 28 December 2026

**Partial acceptance.** This records the 27 December plan executed on the existing private UAT. It is not production approval. All business actions below used Clinic UI with synthetic accounts. Native readbacks are corroborating evidence, not substitute transactions.

## Release and recovery

- Release tree `cce0d5bec811efc0dea86739380c132bb988ef74`: deployed D2 tree `61144bdf` plus the `ae2c3fb` rollback test and the scoped certificate delta through `87b75bc`. This was not a deployment of branch HEAD. Independent release review passed. All 1,852 source blobs matched. Candidate tests: 11,090 Python passed, 41 skipped; 4,690 app tests passed across 239 files. Typecheck and native build passed. Scoped lint still has pre-existing diagnostics.
- Stopped ingress, scheduler, web and worker. Queue empty, no active web or database connections on the backend. The web process exited 137 and scheduler 143; neither had an OOM flag. The old backend exited 0 after backup. Retained the stopped originals.
- Backup covered 894 tables, six sequences, 58 site archive members and the queue RDB. Validated all 10 checksums before cutover; manifest SHA-256 `a9b9be2e12030a270a12dc396e7864f6911b945ee70f44906fff3ede9a2aa5f6`. No restore drill.
- Mounted payload inventory: 292 files, SHA-256 `3ec17c684d17917e82a62d89a8bb9186dd217800278658cba20b0ebc0d11df0e`. UI manifest SHA-256 `c0460b6a13e15fcebd9310fc2e906790a9f3c8e85ae97859dc184ceb4142ae67`. Checked route and controller before enabling traffic. Verified HTTP 200 and all seven asset hashes internally, through host TLS and through backend TLS. Ingress interruption: 167 seconds. Four replacement services running with zero restarts; one idle worker, empty queues, scheduler process marker present.

## Custom fields

Initial check-only from the bench root failed opening the native logger before database connection. Verified no metadata changes. Running from the `sites` directory with an explicit absolute `--sites-path` returned seven missing fields and no conflicts. Applied once with the approved native provisioning helper. Fresh-process check-only returned seven matching, zero missing, incompatible or created.

Read back four `date` columns, two `varchar(140)` columns and one `text` column. The original all-column digest for Clinical Note changed because seven columns were added. Verified all 14 new values on the two historical notes were NULL; removing only those columns reproduced the original digest. Other baseline digests, including private File, shares, default format, invoices, payments and stock/accounting ledgers, matched. No backfill or reissue.

## Clinic Admin

Created one disabled source with two name links, the seven certificate fields and synthetic marker A. Saved B as draft. Published a separate enabled format while B remained present. Verified the applied source and publication contained A, not B; the source retained draft B. Neither had a preview image or an implicit share. Native named resolution rejected the disabled source and rendered only the neutral message for the publication. This was a read-only native resolution check, not a direct HTTP print test.

Explicitly shared with the scheduled synthetic physician through Clinic UI. Verified exactly two new named read-only shares (Clinical Note Type and the publication), no write, submit, share, public or impersonation grant. The designated recipient group contained only the two expected enabled synthetic cashier accounts, including the dual-role account. The only baseline changes through this point were two Print Formats and two DocShares.

## Access checks

The Reception-only account opened the admin clinical settings and cashier payments routes in separate page loads through Clinic UI. Both showed permission denied (`ADM-03`, `CAS-03`); neither attempted a certificate or layout RPC. This proves workspace denial only, not direct RPC denial. Frappe's deferred insert scheduler was enabled and ran after the cutover; that alone is not proof of durable PDF access records.

## Reception and physician

Reception registered a fresh synthetic patient and booked the scheduled physician through Clinic UI. The appointment stored 30 minutes within the 20:00–21:00 availability window. The initial test driver expected a legacy fixture flag absent from the limited Reception response. The driver stopped before consent; native readback showed no consent audit, photo state or slot. Corrected the driver, not application permissions. Confirmed one consent audit, a published Before image linked to a private File, no After image, then checked in. The physician saved one consultation draft and reopened it. Native readback showed one closed appointment with one linked draft encounter, not a submitted encounter.

The physician searched for the published layout and previewed it. HTTP 200, `private, no-store`, matching encounter revision and a review token. The single page showed the linked names, applied A rather than draft B, Thai opinion in Sarabun, license, two correct dates, blank leave dates and a visible red preview watermark. Returning to details and editing the opinion removed the old preview and confirmation; review was available again. No certificate existed and tracked document digests remained unchanged. This tests the UI edit path, not server rejection of a stale token.

A fresh preview preceded a single successful issue. Native readback verified one new Clinical Note, the issuing physician as owner, all seven expected values including two empty leave dates, one private File with matching owner and valid HMAC, and two named read-only File shares. No invoice existed for the patient before issue. Invoice, payment, GL, payment ledger and stock ledger digests remained unchanged through reprints.

## Cashier and dual-role reprints

Both actors used the Cashier workspace to find the certificate by its exact number and open the print tab before payment. Admin disabled the publication, confirmed by native readback. The physician's exact search no longer listed it. Both actors then opened the original again. All four downloaded PDFs matched the stored file byte for byte (11,469 bytes), retained the Thai opinion and both dates, and contained no preview watermark. Only Print Format changed among tracked digests after the first two opens. No physical printer was tested.

All four queue responses carried `no-store` but not `private`, unlike the physician preview. The test driver recorded that difference rather than treating the queue as a preview. Four deferred access records were initially queued. After the native scheduled flush at 18:16 local time, the database contained two PDF Download records per expected actor for the exact file. No manual flush.

An independent review of the operators found no demonstrated blocker in the core flow. Separate readbacks confirmed Before publication, zero patient invoices through reprint and the four persisted access records. Visual inspection of rasterized preview and issued PDFs confirmed readable Thai, two dates and blank leave fields; only the preview had the watermark. The browser check established print-tab navigation, not physical output.

## Outstanding

Not established here: direct RPC denial, issue with revoked access or incomplete recipients, server-side stale review rejection, duplicate attempt rejection, failure rollback, multipage watermarking or recovery after an uncertain response. One successful issue does not prove duplicate prevention. No concurrency or production claim.

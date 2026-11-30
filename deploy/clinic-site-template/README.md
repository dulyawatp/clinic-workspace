# Clinic site-template evidence inventory

**Status: evidence inventory only.** This is not a runnable template, a site
configuration, a deployment, or a sign-off. The reference site remains
interactive and blockers remain open. No production parity is claimed.

## Default for every site: Physician clinical notes

For existing and new sites in every environment, including UAT and production,
grant `Physician` standard Frappe `Clinical Note` Read, Create and Write at
permission level 0. Add no other privileges (explicitly disable Export on a
new rule) and preserve existing rules and native user restrictions. Do not
add a custom encounter-assignment permission hook or claim the native grant
restricts all access to assigned visits.

Gate rollout beyond UAT on an ordinary Doctor adding, reopening and editing
a fictional note in Clinic on UAT. For each subsequent site, review existing
rules before applying the grant and verify the effective permissions for an
ordinary Doctor. Record results separately; this checklist does not apply
permissions or create clinical records.

## Reference identity and provenance

The existing isolated SIT instructions pin the base image
`frappe/erpnext:v16.52.1@sha256:88654c9f5fb8e47266b492932270239d4d7c3edd4af3966d0768616c0cd20a42`,
MariaDB `11.8@sha256:d36f18d65a0459510b8b0f643b226a6d299e3206486e2b64ff20754a6d291707`,
Redis `6.2-alpine@sha256:3f9c6e23ed6bea3b41d0ef709fc164c1a0b7c00d5a21a60e0e9c33ada5496881`,
and Marley Healthcare tag `v16.6.1`, enforced at commit
`dda107b26e3a0fe1dbd65c7257371235de054a04`. The running reference stack
reported Frappe **16.54.0**, ERPNext **16.52.1**, Healthcare **16.6.1**,
`clinic_ui` **0.0.1**, and `clinic_photos` **0.0.1**. The image tag alone does
not establish the Frappe version; the stack readback is the evidence.

For the later installed `18093` evidence described below, the current image
digest is
`sha256:738ae2f892caf1c0e448316dc5843e96dcc8b39ea2c57ad0f140b6f4fdb587c2`.
The reference lineage is layered: earlier installed observations use
`3c1332f` and `a3f438a`; the later queue/photo base uses `68be689` /
`d17bfd286…`; and Manager report evidence is on commit `5801976` over that
Reception queue/photo base. Do not collapse these into a claim that every
observation came from one identical build. Existing evidence is dated and
artifact-scoped; verify exact deployed identity before reusing it.

## Reusable, bounded evidence

| Area | Evidence and exact scope | Not established |
| --- | --- | --- |
| REC booking / queue | On installed synthetic `18093`, build `3c1332f`, one approved synthetic booking created one native appointment; later same-day check-in UI returned HTTP 200 and native readback confirmed `Checked In`. On the later queue candidate (`68be689`, image `d17bfd286…`), a guarded ordinary browser retest returned HTTP 200 and showed a truthful empty queue; no appointment was rewritten. | The 2026-11-29 empty queue is not a positive queue/workflow pass. The future-date booking and historical same-day check-in are separate dated checks. No complete six-role acceptance. |
| CAS settlement | On installed synthetic `18093`, later candidate described in the 2026-11-29 evidence update, an existing THB 100 invoice and THB 100 payment reconciled to native allocation/GL/PLE and zero outstanding. | The standard print format has mixed currency symbols. The private receipt route from `23ee0da` is packaged but not deployed or verified as the final route; receipt acceptance, print/download, and full CAS workflow remain open. |
| MGR report | Installed `18093`, image `738ae2f8…`, commit `5801976` on the Reception queue/photo base: one applicable non-default Company User Permission scoped to Patient Appointment plus the server-side served-company setting, with no role-level grant. Browser and independent native totals matched for 23–29 Nov (4: Scheduled 1, Open 2, Checked In 1), month (5: Scheduled 1, Open 2, Checked In 2), and Open filter (2 of 5); rows exposed reference/date/status only. Raw Appointment GET/report and Company report remained denied. | This is a bounded report slice, not all Manager reports or Manager/six-role sign-off. Other/unsupported Manager reports remain open. |
| ADM Warehouse read | Installed `18093`, candidate `a3f438a`: ordinary ADM received Warehouse GET HTTP 200 and saw four enabled native leaf Warehouses. | Presentation/read evidence only; no broader admin setup workflow or native authority claim. Other Administrator screens remain unavailable. |

Private run records and screenshots remain outside this repository. The
assessment is the public summary; do not copy private evidence or site data into
the template.

## Gaps and blockers

### Site setup and configuration

- Company and Warehouse choices, Practitioner/user links, required native
  settings, fresh site identity/secrets/enrollment, and clean-site
  apply/readback are unresolved operator/site decisions.
- Six observed native role mappings are evidence-backed **UAT assumptions
  only**, not assignments or entitlements: REC `Healthcare Administrator`,
  DOC `Physician`, PHA `Stock Manager`, CAS `Accounts User`, MGR `Purchase
  User`, ADM `Item Manager`. No Role Profiles or copied per-permission rows.
  Existing `Healthcare Administrator` provisioning fences still apply.
- For future explicit Pharmacy (PHA) enrollments, the manifest requires
  `Stock Manager` as the primary native role and `Purchase Master Manager`
  as an additional native role. Neither role, alone or together, establishes
  enrollment or workspace access. The manifest and offline validator do not
  provision users or grant roles.
- Owner is not provisioned. Do not conflate Owner with Manager or built-in
  Administrator.

### Code/deployment gaps and separately gated work

- Doctor candidate `4e791042` is not installed. Do not treat it as deployed or
  reuse its behavior as installed evidence.
- The private Cashier receipt route is a separate unverified deliverable; it is
  not final-route acceptance.
- Unsupported Manager reports remain unsupported/open. A bounded report pass
  does not imply that remaining reports exist or work.
- The REC mapping is not authority to provision an REC user through a generic
  path. No bypass of existing site/write gates.

### Workflow evidence still open

- PHA Batch was empty; Stock Ledger had positive rows. These are read-only
  observations, not batch workflow, stock mutation, procurement, or write
  acceptance.
- DOC encounter/charge handoff remains blocked by the missing genuine native
  check-in witness: zero matching `Clinic Visit Checkin Witness` rows were
  found for the checked appointment, and `production_linked.read_context`
  returned `LinkedEncounterError` / HTTP 417. No witness was fabricated.
  Isolated charge/read evidence does not close clinical handoff.
- Owner workflows/provisioning, unsupported reports, full ordinary-role
  workflows, clinical handoff, and Cashier receipt acceptance remain open.
  No six-role sign-off is established.

## Boundary

This inventory records historical evidence and gaps; it does not authorize site
access, role/permission changes, deployment, writes, or evidence collection.
Keep optional fictional data generation separate and fresh. Do not copy records,
users, sessions, queues, secrets, or permission rows from the reference site.
The next template stages must retain closed-world configuration validation,
fresh identities/secrets, exact build matching, and independent native
readback. Stop on drift or an unresolved selector.

## Sources

- [`deploy/local-sit/README.md`](../local-sit/README.md) — pinned stack,
  installed versions, synthetic-only boundary, and what verification means.
- [`deploy/local-sit/provision.py`](../local-sit/provision.py) — explicit
  synthetic site configuration and role map; SIT-only, not production
  authority.
- [`docs/assessments/2026-11-25-seven-role-native-uat-matrix.md`](../../docs/assessments/2026-11-25-seven-role-native-uat-matrix.md)
  — dated evidence classes, provenance, bounded results, and open workflows.
- [`docs/superpowers/specs/2026-11-29-clinic-site-template-design.md`](../../docs/superpowers/specs/2026-11-29-clinic-site-template-design.md)
  — intended boundaries and stage gates.

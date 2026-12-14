# Isolated System User UAT Profile Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Establish a fresh synthetic System User and a no-Creator control for the ordinary Reception permission profile, with registration closed.

**Architecture:** Provision a new loopback-only synthetic site; use the Phase 1 site's evidence as text only, never its database or identities. First verify exact native role metadata, then prepare one dedicated Creator grant and two named synthetic actors through a reviewed operator procedure. A later plan runs transaction and browser cases on an exact candidate.

**Tech Stack:** Reviewed installed Frappe/ERPNext/Marley image, pinned MariaDB and Redis, existing native site tooling.

**Spec:** `docs/superpowers/specs/2026-12-06-add-patient-ordinary-reception-design.md`

## Global constraints

- This plan does not authorize a Patient, Customer, Contact, registration attempt/receipt, Case/Call Log, billing or message write, or endpoint enablement. Synthetic operator setup is limited to the enrolled site and named role/ACL/account fixtures.
- No changes on `18093`, the Phase 1 site, another existing UAT, production, shared Docker resources, Git staging/push, external dependencies, or source deployment. Fresh distinct resources only, with explicit nonoverlap if the default Docker pool is exhausted. Keep app pins, rollback scope and private logs. The sole later mount exception is a separately reviewed single-file external enrollment marker, read-only on the new backend, never a shared or site-volume mount.
- Keep native `Healthcare Administrator` untouched, including its Desk access and ACLs. Use `Clinic Reception Patient Reader` Read-only and `Clinic Reception Patient Creator` Create-only with exactly one unconditional level-0 Patient grant each. Do not add desk access to them as a workaround, add a manager role, grant Customer rights, or assign any new right to the shared base role.
- User and site evidence is synthetic only. No sent welcome email, disclosed credential, DB import, per-Patient restriction or shared fixture. Keep registration write switch absent/off and historical U1 untouched.

## Review focus

- Native User save derives type from actual Desk role access; submitted `user_type` is not proof.
- Base or automatic permissive grants can invalidate the strict two-row profile even if designated supplemental grants look correct. Stop; do not remove shared grants.
- Stock-to-custom overlay replacement can accidentally remove or modify native rules. Compare full rule signature, and allow only the two reviewed added privileges.
- A successful native metadata snapshot is not proof of separate SQL session, row locks, HTTP authorization, or registration.

### Task 1: Plan and verify new project

- [ ] Prepare a private manifest and exact commands for a new project/site from local, pinned images; ensure private empty volumes, 127.0.0.1 only, no shared/external resources and no dependency pulls. Prove available port and nonoverlap with current Docker and host network routes. Pass manifest and IDs to parent review before start.
- [ ] After scope review, start exactly the isolated project and verify native versions and exercised profile flags. Review authoritative stock Patient ACL and exact enabled base Role/Desk access; candidates are `Healthcare Administrator`, `All`, `Guest`, `Desk User`. Stop if any supplies an applicable Patient grant or if exact configured role isn't Desk-enabled.

### Task 2: Establish bounded actor and negative control

- [ ] Review a separate private enrollment override: one newly generated site-bound marker outside sites and backups, exact UID/mode and trusted non-writable ancestry, one backend-only read-only bind and marker-path environment variable. Prove the rendered delta and retain old configuration; after separate scope approval only, apply to the exact isolated backend and verify current identity, `rw=false`, exact enrollment, unchanged other services and registration off. Do not copy an existing marker or accept a writable alternative.
- [ ] Review exact narrow operator procedure before apply: use reviewed Reader installation and add only Creator's unconditional Create-only native Patient rule on this disposable site. Preserve stock/effective overlay and all native unrelated permissions. Assign `Healthcare Administrator` + Reader to both synthetic actors, Creator only to the one intended registration actor; disable welcome emails and verify existing protections. Do not enable application writes.
- [ ] After native save, read direct User/Has Role, current effective automatic + direct roles and cached User type for both. Require enabled System User, legitimate `Desk User` from base Role; no privileged or substitute role. Verify cached/uncached applicable overlay is exactly Read + Create for actor and Read only for control, native Create denied to control, no general Customer CRUD for either. User Permission and Patient share counts for relevant scopes must be zero.
- [ ] Preserve exact artifact pins, commands/exits, independent settled comparison, controls and all unknowns. No application registration or rollback/commit case. In subsequent plans prove no-DML lock/session boundaries and re-establish native transaction effects with that valid System User before attempting real browser registration.

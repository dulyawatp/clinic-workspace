# Applied Clinical Note layouts for medical certificates

## Approved direction

Clinic Admin places certificate values in a native Print Format and previews
fictional data. The doctor reviews the selected applied version and encounter
values before issuing. Authorized cashiers open and reprint the original
private PDF even before payment. Reprinting never regenerates a certificate.

## Approaches

The user chose A: provision native Frappe Custom Fields on Clinical Note
for certificate values. B (a single note block) prevents independent placement.
C (only the existing canonical Jinja format) prevents visual editing.
Keep C working for existing users; do not migrate issued documents.

## Boundaries and proposed implementation

- Reuse the existing certificate number, issue date, visit date, license,
  opinion and optional leave dates. Preserve patient and practitioner Links.
  Prove human-readable names in actual PDFs; do not substitute internal IDs.
- Fields are optional on ordinary notes, read-only on forms, not copied, and
  subject to native Clinical Note permissions. No new grants. Read-only form
  metadata is not a security boundary. Check native visibility before rollout.
- Propose publishing the applied layout as a **separate native Print Format**
  with no draft. This keeps the editable source disabled and its shared draft
  out of doctor access. A new publication requires an explicit admin action;
  never silently change a doctor's reviewed version. Disable stops future
  issuance, not access to existing signed files. No DocType-wide default.
- Use Frappe rendering, not a custom template engine. Keep the existing
  transaction, named shares, private File and integrity checks. No new SQL,
  locks, automatic retries, or mass updates. No patient data in admin previews.
- Test via Clinic UI on the existing private UAT with synthetic staff and
  encounters. No production changes. A successful build is not acceptance.

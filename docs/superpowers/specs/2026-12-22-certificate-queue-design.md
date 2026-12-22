# Medical certificates: native clinical record and cashier queue

## Decisions

Use Marley Clinical Note linked to the treating practitioner's Patient Encounter, not a new certificate DocType. Clinic Admin manages types and templates from Clinic UI. On UAT the `Medical Certificate` type already exists. Do not seed it again.

The doctor issues to the clinic, not an individual cashier. A named operator might be unavailable. Every eligible member of the clinic's cashier group should be able to pick up the issued PDF, before or after payment, and reprint it. No payment or stock change follows from printing.

## Template catalogue

Use a nonstandard Clinical Note Print Format rather than enabling a medical template in Selling or Buying. Clinic Admin supplies plain text; only exact regenerated layouts belong in the catalogue. The A4 editor uses synthetic data. Ordinary native previews must render a neutral placeholder, even when Frappe selects a real note for its background preview.

Issuance is separate from creating a template. The server must verify the doctor, encounter, note type and approved format before supplying print-only values in document flags. Do not use either dynamic UAT letterhead for issuance. Test the actual native preview job before enabling workers.

The PDF renderer needs Thai glyphs even for an English form. Bundle [Sarabun Regular](https://github.com/google/fonts/tree/main/ofl/sarabun) under `clinic_ui/core/fonts` with its SIL OFL 1.1 license. Font SHA-256: `226d4f368fbc0457990ddef2692679badfd2c1a4e89e5ac4d43c10ba7743b2f1`. Supply the font at render time, not in the saved format or through a remote request.

## Access and delivery

- On a verified single-company site the Clinic Admin creates the native `Clinic Cashier` User Group from explicitly selected active cashiers. A cashier may also work in Pharmacy. Group creation does not share documents, replace an existing roster or confer cashier permissions.
- A separate Admin action grants one selected doctor named read access to the approved `Medical Certificate` Clinical Note Type and the selected generated Print Format. The two grants belong to one transaction. This does not grant access to other templates or any patient records. Recheck active practitioner linkage during issuance, not by expanding the Admin's access to practitioner records.
- Native shares are not unique per document and recipient. Inspect the existing grants and verify the result after commit. If the outcome is ambiguous or grants conflict, review them before proceeding; do not automatically resubmit or remove shares.
- The certificate is distinct from general notes. Do not expose it to generic note editing or count it as completion of the clinical documentation. Clinical Note has no native submit/amend lifecycle.
- Use approved text and print templates, a letterhead and a private PDF. Do not grant Cashier access to Clinical Note, Patient Encounter or other files to support printing. The note can contain information not included in the printout, such as blood group.
- Use an administrator-maintained native User Group bound to the clinic. Resolve eligible active cashiers under actual native permissions and company scope. A role assignment by itself is not the approved roster. No staff enumeration or recipient selection by the doctor.
- Share only the released private File with individual eligible accounts, read only. Never grant Everyone, Write or Share to recipients. The approved Physician `File` grant is Read + Share, If Owner. This affects **all** physician-owned files through native interfaces, not just this action. Preserve pre-existing grants.
- Group membership changes do not automatically rewrite existing individual shares. Removing a user must include identifying and revoking historical file access; new members need an explicit handoff for prior documents. Do not claim revocation until direct download is denied. No silent share deletion, replay or duplication.

## Recipient checks and document integrity (approved 2026-12-23)

The doctor can read the clinic's cashier group but not the individual User records or their roles. Resolve the group's exact members on the server. Check each against the existing cashier eligibility evidence for the encounter company, direct role and follow preferences. Do not return account details to the doctor, broaden User permissions or silently skip an ineligible member. Recheck eligibility at delivery. This does not replace the native File ACL.

Use independent opaque identifiers for the Clinical Note and File. The default note name embeds patient and encounter identifiers and would be exposed through attachment metadata. Bind the private PDF bytes, site, company, issuing account, note and File identities using a dedicated server-side HMAC. Check freshly loaded content, not just the filename or cached upload bytes. This authenticates the clinic's queue entry; it is **not** a portable digital signature on a downloaded PDF or a substitute for a physician's signature.

Keep `clinic_ui_certificate_signing` in protected site configuration only. `active` selects a key ID in `keys`. Generate a fresh 32-byte random secret per site and key ID, encoded as 64 lowercase hexadecimal characters. Never copy secrets from session or patient-reference settings. Do not emit keys in logs, browser responses, command arguments or Git. Back up configuration securely with the site. For rotation, add a new ID and secret, switch `active`, and retain previous verification keys for historical reprints. Never overwrite an existing ID. Missing or compromised keys require explicit review, not silent regeneration or re-signing.

The binding does not restrict native direct downloads. A readable parent or another accessible File with the same URL can expose the bytes independently of the queue. Check parent readers, URL uniqueness and direct-download behavior before release and after access changes.

## Proof required before release

Prove the template and file permission path on the pinned site. Validate two eligible cashier sessions, excluded and revoked users, and direct private file access. Confirm ordinary notes remain hidden and an unrelated file cannot appear in the queue. Validate a strict binding between released bytes, issuing practitioner, encounter and cashier-visible reference without placing patient names or diagnoses in public URLs. Confirm history and correction handling before enabling reissue.

All administrative and clinical operations must be available through Clinic UI. Use native ACLs, transactions and audit evidence. No Core change or bypass. No production activation from this worktree.

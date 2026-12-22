# Medical certificates: native clinical record and cashier queue

## Decisions

Use Marley Clinical Note linked to the treating practitioner's Patient Encounter, not a new certificate DocType. Clinic Admin manages types and templates from Clinic UI. On UAT the `Medical Certificate` type already exists. Do not seed it again.

The doctor issues to the clinic, not an individual cashier. A named operator might be unavailable. Every eligible member of the clinic's cashier group should be able to pick up the issued PDF, before or after payment, and reprint it. No payment or stock change follows from printing.

## Access and delivery

- The certificate is distinct from general notes. Do not expose it to generic note editing or count it as completion of the clinical documentation. Clinical Note has no native submit/amend lifecycle.
- Use approved text and print templates, a letterhead and a private PDF. Do not grant Cashier access to Clinical Note, Patient Encounter or other files to support printing. The note can contain information not included in the printout, such as blood group.
- Use an administrator-maintained native User Group bound to the clinic. Resolve eligible active cashiers under actual native permissions and company scope. A role assignment by itself is not the approved roster. No staff enumeration or recipient selection by the doctor.
- Share only the released private File with individual eligible accounts, read only. Never grant Everyone, Write or Share to recipients. The approved Physician `File` grant is Read + Share, If Owner. This affects **all** physician-owned files through native interfaces, not just this action. Preserve pre-existing grants.
- Group membership changes do not automatically rewrite existing individual shares. Removing a user must include identifying and revoking historical file access; new members need an explicit handoff for prior documents. Do not claim revocation until direct download is denied. No silent share deletion, replay or duplication.

## Proof required before release

Prove the template and file permission path on the pinned site. Validate two eligible cashier sessions, excluded and revoked users, and direct private file access. Confirm ordinary notes remain hidden and an unrelated file cannot appear in the queue. Validate a strict binding between released bytes, issuing practitioner, encounter and cashier-visible reference without placing patient names or diagnoses in public URLs. Confirm history and correction handling before enabling reissue.

All administrative and clinical operations must be available through Clinic UI. Use native ACLs, transactions and audit evidence. No Core change or bypass. No production activation from this worktree.

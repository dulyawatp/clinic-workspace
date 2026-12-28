# Reception contacts

Reception needs distinct mobile, telephone and email on registration, patient detail, edit and search. Use existing native Patient fields, not a second address book. Keep required mobile on registration; phone and email optional. Native Marley handles Contact links, primary values and other controller effects. Clearing a Patient field does not guarantee removal from Contact; disclose this during edits. Do not silently merge patients or rewrite Contacts.

## Approaches

Use the enrolled, authorized REC projection instead of broadening shared read DTOs. Return permitted Patient values only; omission is not an empty value. Search via permission-filtered native lists without exposing contact values in results. Bind changes to the original patient and revision. Preserve the existing duplicate policy (mobile/email) and operation identity for older requests. Use no added roles, schema, custom locks or direct Contact writes.

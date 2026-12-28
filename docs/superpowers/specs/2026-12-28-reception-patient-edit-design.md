# Reception patient editing

Reception may read, create and edit patients from Clinic UI. Keep the existing registration and duplicate review workflows. Add an independently assignable Editor alongside Reader and Creator; do not grant unrelated clinical or administrative roles. Provision roles separately from staff assignment on new and existing sites.

## Approaches

Use native Patient Write and `Patient.save()` rather than privileged writes or bypassing Marley hooks. The four-field form is not a security boundary: level-zero Write permits other fields through native APIs even without Desk. The installed controller may update or create Customer, copy commercial defaults, change or link Contact, and trigger native invitations. Do not suppress those effects or grant separate Customer/Contact permissions. Qualify with synthetic records only, internal mail only. Do not add a second duplicate policy.

Enrolled REC selects the existing profile, edits first/last name, sex and date of birth, and reviews fresh data after a conflict or uncertain result. Original patient generation and revision must stay bound to the form. Use native permissions, validation, transactions and field masking. Do not expose raw patient IDs, private linked records or native message channels. Keep development and fixture paths separate.

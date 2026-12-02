# Clinic Photos

Candidate native Frappe feature app for protected clinical photo drafts.

Status: **candidate only**. Not installed, migrated or activated. Local tests
cover the framework-independent access policy and the declared DocType
permissions; they do not prove installed-site behavior or HTTP routes.

Appointment-only After capture does not create an encounter. Once an encounter
is saved for the same appointment, its Same-visit photos reader resolves the
existing private originals through that appointment. This is not an explicit
persisted photo-to-encounter link (F03); no originals are copied or relinked.

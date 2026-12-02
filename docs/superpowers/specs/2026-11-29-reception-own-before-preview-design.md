# Reception own Before preview

On the enrolled Clinic site, the ordinary mapped Reception user can capture a Before photo but cannot preview the same upload because the reader also requires the legacy literal `Receptionist` role.

## Approaches

- Creating a legacy role or granting generic Photo/File read would disguise the mismatch or increase access.
- Removing the role predicate would weaken legacy callers. Instead, carry the existing server-verified enrolled `REC` decision into the own-upload reader; where production authorization is not active, keep the existing `Receptionist` requirement.

## Acceptance

Keep the existing site, POST/session, native Patient and Appointment read, enabled System User, no privileged native roles, uploader, journal/slot/private File, integrity, response headers, and second-proof checks. A request parameter must not select the enrolled path. An enrolled Reception user additionally needs the original attested consent grant still active. After byte verification, lock and recheck authorization, unchanged native roles, and current consent with no wait; do not hold locks during storage reads. A different uploader, unauthorized workspace, privileged actor, and unreadable visit remain denied. Legacy behavior stays unchanged.

Validate unit tests and a disposable two-connection MariaDB race before deploying to `18093`. Verify the existing synthetic photo in the ordinary Reception browser. The current checks cover role changes and consent changes, not a general replacement for Frappe ACL freshness. Make no new role or data grant for preview.

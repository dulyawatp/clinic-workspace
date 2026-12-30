# Reception: losing a successful Patient edit response

**Scoped pass on private UAT `64bc271`.** One authorized synthetic
Patient was edited through Clinic UI. Two Patients shared the same
mobile. The operator opened the enrolled reference, not the first
mobile match, and checked the displayed name, mobile and current
telephone. Only the telephone was changed. The new number differed
from both previous [stale edit](2026-12-30-reception-stale-and-follow-up-uat.md)
inputs. No previous request or registration was replayed.

The supplemental online backup covered 895 tables, six sequences and
70 site archive members. Four artifacts verified against manifest
`93b2bb54a04eacfeab301aa0c735c52ca78e778d64cf027693b84b8afb46c977`.
This was not a restore drill.

## Failure and recovery

Headless Chrome, English desktop, Reception. The fixed-origin relay
verified TLS with the private CA. It durably recorded intent before
forwarding the single UI Save. After the actual server returned HTTP
200 for the exact Patient with an advanced revision, the relay discarded
the response instead of delivering it to the page. No response was
fabricated. The UI indicated uncertainty and disabled Save. Clicking
**Reload patient record** once cleared the message and showed the new
telephone. A separate authenticated browser context confirmed the same
revision and telephone without another Save.

## Independent readback

The intended Patient gained exactly one Version. `phone` and `modified`
changed on that Patient and its Contact. The recorded modifier matched
the Reception account. The other Patient's full row hash was unchanged.
The linked Customer changed only `modified`. One new Contact Phone row
became primary; the previous primary lost that flag. The primary mobile
remained unchanged. The four existing Contact Phone rows, two Contact
Email rows and two Dynamic Links had updated timestamps, all on that
Contact. Only login/activity timestamps changed on the Reception User.

The other 35 of 43 monitored datasets were unchanged, including visits,
orders, external lab records, files, invoices, payments, inventory and
ledgers. All ten services were running; three HTTPS routes returned 200
and the seven served asset hashes matched. The successful edit was retained.

This checks response loss **after success**. It does not establish
recovery before server receipt, mid-edit revocation, shared Contact
behavior, or registration recovery. No production change.

# Clinic UI development approach

## Native Frappe/ERPNext first

- Before changing a workflow, check what the installed versions of Frappe,
  ERPNext and Marley Health already support through configuration, permissions
  and native APIs. Use Clinic UI to present and coordinate those workflows.
- Use native DocTypes, Document ORM, validation, transactions and the document
  lifecycle. Do not modify core, bypass permissions, duplicate business rules,
  or add raw SQL or custom locks to business workflows.
- Do not add unnecessary restrictions, guards or hardcoded limits in the UI
  or backend. Resolve sites, hosts, companies, users and master data from
  native configuration and authorized records. Keep test fixtures and UAT
  assumptions out of application logic.
- If native behavior cannot meet a requirement, explain the gap, affected
  users and alternatives. Obtain approval before adding a new custom rule.
  Scope it to the approved requirement and test both allowed and denied cases.
- Before removing an existing guard, verify that the replacement preserves
  access controls, patient privacy, accounting and stock accuracy, and
  protection against duplicate transactions.

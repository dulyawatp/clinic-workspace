# Visit payment failure diagnostics

Cashier must still see the existing safe status when a visit payment cannot be confirmed. Operators need to distinguish an insert failure from submit, verification, commit or response failure without learning anything about the patient or payment.

## Approaches

Use a permanent, dedicated native Frappe logger with request enrichment disabled. Temporary probes are excluded. A database Error Log or a raw exception traceback risks disclosing data and coupling diagnostics to the failing transaction.

Record only fixed stage and failure-category labels. Never include exception values, dynamic type names, stack traces, request context, identifiers, payment information or credentials. Logging is best effort, not evidence of payment or rollback. Keep native permissions, transaction ordering, response contracts and single-attempt behavior intact. No changes to Core, legacy payment behavior or user permissions. No live retries.

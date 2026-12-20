"""Private native DocShare persistence for a reviewed Medication Request."""

from clinic_ui.core import policy
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import production_linked


def add_reviewed_shares(gateway, request_name, recipients):
    """Add named reads once for a reviewed list or tuple of users.

    Caller owns verification, locks and transaction.
    This readback does not prove cross-writer uniqueness after commit.
    Reconcile uncertain outcomes without replaying this operation.
    """
    try:
        if (
            not production_linked._identity(request_name)
            or not isinstance(recipients, (list, tuple)) or not recipients
            or any(
                not production_linked._identity(user) or policy._is_denied_identity(user)
                for user in recipients
            )
            or len(set(recipients)) != len(recipients)
        ):
            raise ValueError()

        from frappe.share import add_docshare

        frappe = gateway.frappe
        doctype = "Medication Request"
        placeholders = ", ".join(["%s"] * len(recipients))
        # Match the native ordinary lookup's SQL collation, not Python's
        # exact spelling. Do not narrow the lock to matching users.
        query = (
            f"SELECT *, (user IN ({placeholders})) AS reviewed_user FROM `tabDocShare` "
            "WHERE share_doctype = %s AND share_name = %s"
        )
        params = (*recipients, doctype, request_name)
        snapshot = frappe.db.sql(query, params, as_dict=True)
        current = frappe.db.sql(query + " FOR UPDATE", params, as_dict=True)
        if any(row["reviewed_user"] or row["everyone"] != 0 for row in (*snapshot, *current)):
            raise ValueError()

        for user in recipients:
            accounts = frappe.db.sql(
                "SELECT name, follow_shared_documents FROM `tabUser` WHERE name = %s FOR UPDATE",
                (user,), as_dict=True,
            )
            if (
                len(accounts) != 1 or accounts[0]["name"] != user
                or accounts[0]["follow_shared_documents"] != 0
                or frappe.get_cached_value("User", user, "follow_shared_documents") != 0
            ):
                raise ValueError()

        created = {}
        for user in recipients:
            doc = add_docshare(
                doctype, request_name, user=user, read=1, write=0, submit=0,
                share=0, everyone=0, notify=0,
            )
            if not production_linked._identity(doc.name):
                raise ValueError()
            created[user] = doc.name

        rows = frappe.db.sql(query + " FOR UPDATE", params, as_dict=True)
        if any(row["everyone"] != 0 for row in rows):
            raise ValueError()
        confirmed = {}
        for row in rows:
            if not row["reviewed_user"]:
                continue
            user = row["user"]
            if (
                user in confirmed or row["name"] != created.get(user)
                or row["share_doctype"] != doctype or row["share_name"] != request_name
                or row["read"] != 1 or row.get("impersonate", 0) != 0
                or any(row[flag] != 0 for flag in ("write", "submit", "share"))
            ):
                raise ValueError()
            confirmed[user] = row["name"]
        if confirmed != created:
            raise ValueError()
        return tuple(created.values())
    except Exception:
        raise LinkedEncounterError("dispensing shares require manual review") from None

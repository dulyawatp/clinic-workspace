"""Private readback of Doctor-owned medication access, not release attribution."""

from clinic_ui.runtime import dispensing


def release_status(gateway, expected):
    preview = dispensing.review_release(gateway, expected["appointment_number"], expected["request"])
    recipients = tuple(expected["recipients"])
    if {key: preview[key] for key in expected} != {**expected, "recipients": recipients}:
        raise ValueError()

    frappe = gateway.frappe
    actor = frappe.session.user
    doctype = "Medication Request"
    request_name = preview["request"]
    placeholders = ", ".join(["%s"] * len(recipients))
    try:
        # Let native SQL find collation-equivalent matches before checking exact identities.
        rows = frappe.db.sql(
            "SELECT * FROM `tabDocShare` WHERE share_doctype = %s AND share_name = %s "
            f"AND (user IN ({placeholders}) OR everyone != 0)",
            (doctype, request_name, *recipients), as_dict=True,
        )
        remaining = set(recipients)
        for row in rows:
            user = row["user"]
            if (
                user not in remaining or row["share_doctype"] != doctype or row["share_name"] != request_name
                or row["owner"] != actor or row["read"] != 1 or row.get("impersonate", 0) != 0
                or any(row[flag] != 0 for flag in ("write", "submit", "share", "everyone"))
            ):
                return "manual_review"
            remaining.remove(user)
        return "manual_review" if remaining else "access_present"
    except Exception:
        return "manual_review"

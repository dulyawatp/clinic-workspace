"""Private read-only history of exactly shared Medication Requests."""

from clinic_ui.endpoints import production_read
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import production_linked

_PAGE_SIZE = 20


def _require_pharmacy_actor(gateway):
    selected = production_read.authorize_if_selected(
        gateway, frozenset({"PHA"}), strict_selection=True,
    )
    if selected is None or selected[2] != "PHA":
        raise ValueError()
    actor = selected[1].user
    session = gateway.frappe.session
    if actor != session.user or session.data.get("impersonated_by"):
        raise ValueError()
    return actor


def read_shared_request(gateway, request_name):
    """Read one retained share without asserting release, pending work or completion."""
    try:
        actor = _require_pharmacy_actor(gateway)
    except Exception:
        raise LinkedEncounterError("dispensing history unavailable") from None
    return _project_shared_request(gateway, request_name, actor)


def _project_shared_request(gateway, request_name, actor, *, with_evidence=False):
    """Project one exact share for the already authorized actor."""
    try:
        if not production_linked._identity(request_name):
            raise ValueError()
        frappe = gateway.frappe
        has_permission = frappe.permissions.has_permission
        doctype = "Medication Request"
        request = frappe.get_doc(doctype, request_name)
        if (
            request.name != request_name or request.docstatus != 1 or not request.modified
            or not has_permission(doctype, ptype="read", doc=request, user=actor, print_logs=False)
        ):
            raise ValueError()

        # Count native-collation matches before requiring the exact named row.
        shares = frappe.db.sql(
            "SELECT * FROM `tabDocShare` WHERE share_doctype = %s AND share_name = %s "
            "AND (user = %s OR everyone != 0) LIMIT 2",
            (doctype, request_name, actor), as_dict=True,
        )
        if len(shares) != 1:
            raise ValueError()
        share = shares[0]
        if (
            share.get("user") != actor or share.get("share_doctype") != doctype
            or share.get("share_name") != request_name
            or share.get("read") != 1 or share.get("impersonate", 0) != 0
            or any(share.get(flag) != 0 for flag in ("write", "submit", "share", "everyone"))
        ):
            raise ValueError()

        # Native permitted fields account for sharing; they cannot prove record access.
        meta = frappe.get_meta(doctype)
        permitted = set(meta.get_permitted_fieldnames(user=actor, permission_type="read"))
        masked = {field.fieldname for field in meta.get_masked_fields()}
        readable = permitted - masked
        if not {"company", "medication", "medication_item", "status"} <= readable:
            raise ValueError()

        company = request.company
        if not production_linked._identity(company):
            raise ValueError()
        bindings = gateway.setting("clinic_ui_dispensing_pharmacy_groups")
        group_name = bindings.get(company) if isinstance(bindings, dict) else None
        if (
            not isinstance(group_name, str) or not group_name.strip()
            or any(key != company and value == group_name for key, value in bindings.items())
        ):
            raise ValueError()
        company_doc = frappe.get_doc("Company", company)
        if company_doc.name != company or not has_permission(
            "Company", ptype="select", doc=company_doc, user=actor, print_logs=False,
        ):
            raise ValueError()
        item = {
            "request": request_name,
            "version": str(request.modified),
            "company": company,
            "medication": request.medication,
            "item_code": request.medication_item,
            "status": request.status,
        }
        if not all(isinstance(value, str) and value.strip() for value in item.values()):
            raise ValueError()
        if with_evidence:
            return item, request, share, readable, group_name
        return item
    except Exception:
        raise LinkedEncounterError("dispensing history unavailable") from None


def _named_candidates(gateway, actor, offset):
    return gateway.frappe.db.sql(
        "SELECT DISTINCT share_name FROM `tabDocShare` "
        "WHERE share_doctype = %s AND user = %s AND everyone = 0 "
        "ORDER BY share_name LIMIT %s OFFSET %s",
        ("Medication Request", actor, _PAGE_SIZE + 1, offset), as_dict=True,
    )


def shared_history(gateway, offset):
    """Page over named share candidates, never over only the readable items."""
    try:
        actor = _require_pharmacy_actor(gateway)
        candidates = _named_candidates(gateway, actor, offset)
        items = []
        manual_review = False
        for candidate in candidates[:_PAGE_SIZE]:
            try:
                items.append(_project_shared_request(gateway, candidate["share_name"], actor))
            except LinkedEncounterError:
                manual_review = True
        return {"items": items, "has_more": len(candidates) > _PAGE_SIZE, "manual_review": manual_review}
    except Exception:
        raise LinkedEncounterError("dispensing history unavailable") from None

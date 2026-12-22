"""Private, read-only Pharmacy projection of authorized Medication Requests."""

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing_history, production_linked
from clinic_ui.runtime.dispensing_billed_prep import matching_billed_invoice
from clinic_ui.runtime.dispensing_docinfo import release_docinfo
from clinic_ui.runtime.dispensing_release_facts import verify_release_marker


_QUEUE_FIELDS = ("request", "version", "company", "medication", "item_code")
_REVIEW_FIELDS = ("patient", "patient_name", "quantity", "dosage", "dosage_form", "period", "comment")
_MARKER = "custom_dispensing_release"
_FACT_FIELDS = {"patient", "practitioner", "order_group", "quantity", "dosage", "dosage_form", "period", "comment"}


def _is_current_member(gateway, group_name, actor):
    frappe = gateway.frappe
    group = frappe.get_doc("User Group", group_name)
    if (
        group.doctype != "User Group" or group.name != group_name
        or not frappe.permissions.has_permission(
            "User Group", ptype="read", doc=group, user=actor, print_logs=False,
        )
        or not gateway._fields_readable(frappe.get_meta("User Group"), ("user_group_members",))
        or not gateway._fields_readable(
            frappe.get_meta("User Group Member"), ("user",), parenttype="User Group",
        )
    ):
        raise ValueError()
    members = tuple(member.user for member in group.user_group_members)
    if not all(map(production_linked._identity, members)) or len(set(members)) != len(members):
        raise ValueError()
    return actor in members


def _verified_order(gateway, request_name, actor, *, version=None):
    item, request, named_share, readable, group_name = dispensing_history._project_shared_request(
        gateway, request_name, actor, with_evidence=True,
    )
    if (
        request.doctype != "Medication Request"
        or not all(production_linked._identity(item[key]) for key in _QUEUE_FIELDS)
        or (version is not None and version != item["version"])
    ):
        raise ValueError()
    if not _is_current_member(gateway, group_name, actor):
        return None
    if not {_MARKER, "qty_invoiced"} <= readable:
        raise ValueError()
    if type(request.qty_invoiced) not in (int, float):
        raise ValueError()
    if request.custom_dispensing_release in (None, ""):
        if request.qty_invoiced != 0:
            raise ValueError()
        return None
    if not _FACT_FIELDS <= readable or not all(
        production_linked._identity(getattr(request, key)) for key in ("dosage", "dosage_form", "period")
    ):
        raise ValueError()

    frappe = gateway.frappe
    invoice = None
    if request.qty_invoiced == 0:
        shares, versions = release_docinfo(frappe, request)
        verify_release_marker(request, shares, versions)
        if [row for row in shares if row["user"] == actor] != [named_share]:
            raise ValueError()
    else:
        invoice = matching_billed_invoice(gateway, request, actor)

    # All matching child rows count, including otherwise invisible notes,
    # and no parent status or name is read. Existence alone is unresolved.
    linked = frappe.db.sql(
        "SELECT 1 FROM `tabDelivery Note Item` WHERE custom_medication_request = %s LIMIT 1",
        (request.name,),
    )
    if not isinstance(linked, (tuple, list)) or linked:
        raise ValueError()
    return {key: item[key] for key in _QUEUE_FIELDS}, request, readable, invoice


def authorized_orders(gateway, offset):
    """Page over named candidates; distinguish unavailable evidence from no work."""
    try:
        if type(offset) is not int or offset < 0:
            raise ValueError()
        actor = dispensing_history._require_pharmacy_actor(gateway)
        candidates = dispensing_history._named_candidates(gateway, actor, offset)
        items = []
        manual_review = False
        for candidate in candidates[:dispensing_history._PAGE_SIZE]:
            try:
                result = _verified_order(gateway, candidate["share_name"], actor)
                if result is not None:
                    items.append(result[0])
            except Exception:
                manual_review = True
        return {
            "items": items, "has_more": len(candidates) > dispensing_history._PAGE_SIZE,
            "manual_review": manual_review,
        }
    except Exception:
        raise LinkedEncounterError("dispensing orders unavailable") from None


def review_order(gateway, request_name, version):
    """Repeat authorization for one exact version before returning clinical detail."""
    return review_order_source(gateway, request_name, version)[0]


def review_order_source(gateway, request_name, version):
    """Keep native source documents internal to the pick transaction."""
    try:
        if not production_linked._identity(version):
            raise ValueError()
        actor = dispensing_history._require_pharmacy_actor(gateway)
        result = _verified_order(gateway, request_name, actor, version=version)
        if result is None:
            raise ValueError()
        item, request, readable, invoice = result
        if not set(_REVIEW_FIELDS) <= readable or not all(
            production_linked._identity(getattr(request, key)) for key in ("patient", "patient_name")
        ):
            raise ValueError()
        frappe = gateway.frappe
        stock_item = frappe.get_doc("Item", item["item_code"])
        if (
            stock_item.doctype != "Item" or stock_item.name != item["item_code"]
            or not frappe.permissions.has_permission(
                "Item", ptype="read", doc=stock_item, user=actor, print_logs=False,
            )
            or not gateway._fields_readable(frappe.get_meta("Item"), ("stock_uom",))
            or not production_linked._identity(stock_item.stock_uom)
        ):
            raise ValueError()
        return {
            **item, **{key: getattr(request, key) for key in _REVIEW_FIELDS}, "stock_uom": stock_item.stock_uom,
        }, request, invoice
    except Exception:
        raise LinkedEncounterError("dispensing order unavailable") from None

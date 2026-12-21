"""Authenticated multipart upload for optional private payment evidence."""

import frappe

from clinic_ui.api.patients import _registration_header_csrf
from clinic_ui.endpoints import common, payment_evidence
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def attach():
    gateway = Gateway()
    common.begin(gateway)
    try:
        actor = payment_evidence.authorize(gateway, _registration_header_csrf())
        request = frappe.request
        fields = ("payment", "invoice", "kind")
        if (
            request.method != "POST" or request.mimetype != "multipart/form-data"
            or request.args or set(request.form) != set(fields)
            or any(len(request.form.getlist(field)) != 1 for field in fields)
            or set(request.files) != {"file"} or len(request.files.getlist("file")) != 1
            or request.form["kind"] not in ("slip", "photo")
        ):
            gateway.deny()
        from frappe.core.api.file import get_max_file_size

        maximum = min(payment_evidence.MAX_BYTES, get_max_file_size())
        if type(maximum) is not int or maximum <= 0:
            gateway.deny()
        content = request.files["file"].stream.read(maximum + 1)
        if not content or len(content) > maximum:
            gateway.deny()
        result = payment_evidence.attach(
            gateway, actor, *(request.form[field] for field in fields), content, maximum
        )
    except Exception:
        # A returned error mapping would allow the unsafe request to commit.
        pass
    else:
        gateway.suppress_traceback()
        return result
    gateway.deny()

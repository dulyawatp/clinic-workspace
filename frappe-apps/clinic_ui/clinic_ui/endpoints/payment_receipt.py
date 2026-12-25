"""Narrow native receipt for an enrolled cashier."""

from jinja2 import Environment, StrictUndefined

from clinic_ui.endpoints import common, production_read
from clinic_ui.endpoints.payment_receipt_scope import require_receipt_actor, settled_receipt
from clinic_ui.runtime import sit_payment_slot

TEMPLATE = """<h1>Payment receipt</h1>
<p>Payment: {{ payment }}</p>
<p>Invoice: {{ invoice }}</p>
<p>Date: {{ posting_date }}</p>
<p>Mode: {{ mode }}</p>
<p>Amount: {{ amount }} {{ currency }}</p>"""


def render_receipt(gateway, payment, validate_print_permission, audit):
    common.begin(gateway)
    headers = gateway.frappe.local.request.headers
    has_workspace = headers.get("X-Clinic-Workspace") is not None
    has_epoch = headers.get("X-Clinic-Session-Epoch") is not None
    if has_workspace != has_epoch:
        gateway.deny()
    production = production_read.authorize_if_selected(
        gateway, ("CAS",), begun=True, strict_selection=has_workspace, include_roles=True,
    )
    if production is None:
        gateway.deny()
    if getattr(gateway.frappe.flags, "ignore_print_permissions", False):
        gateway.deny()
    _, view, role, roles = production
    try:
        actor = require_receipt_actor(gateway, view, role, roles)
        pe, si = settled_receipt(gateway, actor, payment)
        if gateway.site == sit_payment_slot.SITE and gateway.frappe.has_permission(
            pe.doctype, ptype="print", doc=pe, user=actor, ignore_share_permissions=True,
        ) is not True:
            gateway.deny()
        validate_print_permission(pe)
        env = Environment(autoescape=True, undefined=StrictUndefined)
        env.globals.clear()
        html = env.from_string(TEMPLATE).render(
            payment=pe.name, invoice=si.name, posting_date=str(pe.posting_date),
            mode=pe.mode_of_payment, amount=str(pe.paid_amount), currency=pe.paid_from_account_currency,
        )
        session = gateway.frappe.session
        if not isinstance(html, str) or not html or session.user != actor or session.sid != view.sid:
            gateway.deny()
        # Frappe's native Access Log derives user from frappe.session.user.
        audit(doctype="Payment Entry", document=pe.name, file_type="PDF", method="Print",
              page="Clinic Payment Receipt")
    except Exception:
        # Native failures may include a receipt link or other document details.
        pass
    else:
        return html
    gateway.deny()

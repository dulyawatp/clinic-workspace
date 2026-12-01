"""Enrolled pharmacy's narrow native Batch master methods.

``POST /api/method/clinic_ui.api.receipt_batch_master.lots`` searches permitted
lots for one selected item and ``...lot_detail`` returns one lot's identity,
expiry and current version. ``...create_lot`` and ``...delete_lot`` are the
explicit master writes: native Batch create/delete permission, duplicate checks,
controller validation, links and the request transaction decide them. Nothing
here writes stock, grants a role, or creates a lot as a side effect of a receipt
assignment.
"""

import frappe

from clinic_ui.api.patients import _body, _csrf_token
from clinic_ui.endpoints import receipt_batch_master
from clinic_ui.runtime.frappe_gateway import Gateway


@frappe.whitelist(methods=["POST"])
def lots(**form):
    return receipt_batch_master.lots(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def lot_detail(**form):
    return receipt_batch_master.lot_detail(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def create_lot(**form):
    return receipt_batch_master.create_lot(Gateway(), _body(form), _csrf_token(form))


@frappe.whitelist(methods=["POST"])
def delete_lot(**form):
    return receipt_batch_master.delete_lot(Gateway(), _body(form), _csrf_token(form))

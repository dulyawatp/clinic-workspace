"""Static surface tests: the app exposes only its explicit whitelisted RPCs.

The package is scanned with ``ast`` so no Frappe import is needed. Any new
whitelisted method, a non-GET method, or a guest-enabled method fails here.
"""

import ast
import unittest
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = APP_ROOT / "clinic_ui"

EXPECTED_ENDPOINTS = {
    "clinic_ui.api.clinical_master_forms.practitioner",
    "clinic_ui.api.clinical_master_forms.save_practitioner",
    "clinic_ui.api.clinical_master_forms.create_lab",
    "clinic_ui.api.clinical_master_forms.search_procedure_items",
    "clinic_ui.api.clinical_master_forms.search_procedure_groups",
    "clinic_ui.api.clinical_master_forms.create_procedure_template",
    "clinic_ui.api.clinical_master_forms.search_labs",
    "clinic_ui.api.clinical_master_forms.lab_details",
    "clinic_ui.api.clinical_master_forms.list_note_types",
    "clinic_ui.api.clinical_master_forms.create_note_type",
    "clinic_ui.api.certificate_formats.list_formats",
    "clinic_ui.api.certificate_formats.create_format",
    "clinic_ui.api.print_layouts.list_layouts",
    "clinic_ui.api.print_layouts.load_layout",
    "clinic_ui.api.print_layouts.load_applied_layout",
    "clinic_ui.api.print_layouts.preview_pdf",
    "clinic_ui.api.print_layouts.create_layout",
    "clinic_ui.api.print_layouts.save_draft",
    "clinic_ui.api.print_layouts.apply_draft",
    "clinic_ui.api.print_layouts.publish_layout",
    "clinic_ui.api.print_layouts.disable_layout",
    "clinic_ui.api.certificate_access.share_format",
    "clinic_ui.api.certificate_access.create_cashier_group",
    "clinic_ui.api.doctor_certificates.options",
    "clinic_ui.api.doctor_certificates.preview",
    "clinic_ui.api.doctor_certificates.issue",
    "clinic_ui.api.certificate_queue.list_queue",
    "clinic_ui.api.certificate_queue.open_pdf",
    "clinic_ui.api.purchase_order_actions.form",
    "clinic_ui.api.purchase_order_actions.save",
    "clinic_ui.api.purchase_order_actions.submit",
    "clinic_ui.api.po_receipts.preview",
    "clinic_ui.api.po_receipts.save",
    "clinic_ui.api.po_receipts.status",
    "clinic_ui.api.po_receipts.submit",
    "clinic_ui.api.supplier_invoices.preview",
    "clinic_ui.api.supplier_invoices.save",
    "clinic_ui.api.supplier_invoices.status",
    "clinic_ui.api.supplier_settlement.detail",
    "clinic_ui.api.supplier_settlement.submit_invoice",
    "clinic_ui.api.supplier_settlement.methods",
    "clinic_ui.api.supplier_settlement.pay",
    "clinic_ui.api.supplier_settlement.payment_status",
    "clinic_ui.api.manager_appointments.report",
    "clinic_ui.api.manager_finance.report",
    "clinic_ui.api.manager_finance.preview",
    "clinic_ui.api.manager_finance.publish",
    "clinic_ui.api.manager_payables.report",
    "clinic_ui.api.payment_evidence.attach",
    "clinic_ui.api.payment_settings.options",
    "clinic_ui.api.payment_settings.save",
    "clinic_ui.api.payment_settings.save_transfer_setup",
    "clinic_ui.api.payment_settings.transfer_options",
    "clinic_ui.api.payment_settings.transfer_setup",
    "clinic_ui.api.payment_receipt.print_receipt",
    "clinic_ui.api.payment_receipt.history",
    "clinic_ui.api.payable_invoice.search",
    "clinic_ui.api.native_invoice.preview",
    "clinic_ui.api.inventory.product_setup_options",
    "clinic_ui.api.inventory.create_product",
    "clinic_ui.api.inventory.product_detail",
    "clinic_ui.api.inventory.update_product",
    "clinic_ui.api.inventory.stock_item_setup_options",
    "clinic_ui.api.inventory.create_stock_item",
    "clinic_ui.api.inventory.stock_item_setup_status",
    "clinic_ui.api.inventory.stock_item_price_options",
    "clinic_ui.api.inventory.create_stock_item_price",
    "clinic_ui.api.inventory.stock_item_price_status",
    "clinic_ui.api.purchase_receipts.options",
    "clinic_ui.api.purchase_receipts.list_receipts",
    "clinic_ui.api.purchase_receipts.receipt_detail",
    "clinic_ui.api.purchase_receipts.create_draft",
    "clinic_ui.api.purchase_receipts.create_supplier",
    "clinic_ui.api.purchase_receipts.search_suppliers",
    "clinic_ui.api.purchase_receipts.status",
    "clinic_ui.api.purchase_receipts.submit",
    "clinic_ui.api.purchase_receipts.lot_options",
    "clinic_ui.api.purchase_receipts.save_lot_draft",
    "clinic_ui.api.purchase_receipts.lot_status",
    "clinic_ui.api.purchase_receipts.submit_lot_draft",
    "clinic_ui.api.purchase_receipts.save_delivery_draft",
    "clinic_ui.api.purchase_receipts.delivery_status",
    "clinic_ui.api.purchase_receipts.submit_delivery_draft",
    "clinic_ui.api.receipt_batch_master.lots",
    "clinic_ui.api.receipt_batch_master.lot_detail",
    "clinic_ui.api.receipt_batch_master.create_lot",
    "clinic_ui.api.receipt_batch_master.delete_lot",
    "clinic_ui.api.session.bootstrap",
    "clinic_ui.api.directory.synthetic_patients",
    "clinic_ui.api.directory.search_patients",
    "clinic_ui.api.appointments.synthetic_appointments",
    "clinic_ui.api.appointments.calendar",
    "clinic_ui.api.appointments.view",
    "clinic_ui.api.appointments.book",
    "clinic_ui.api.appointments.reschedule",
    "clinic_ui.api.appointments.checkin",
    "clinic_ui.api.encounters.create_draft",
    "clinic_ui.api.encounters.list_for_patient",
    "clinic_ui.api.encounters.view",
    "clinic_ui.api.encounters.history_photo_appointment",
    "clinic_ui.api.encounters.history_notes",
    "clinic_ui.api.encounters.open_for_appointment",
    "clinic_ui.api.encounters.prescription_choices",
    "clinic_ui.api.encounters.procedure_choices",
    "clinic_ui.api.encounters.lab_choices",
    "clinic_ui.api.encounters.open_billing_for_appointment",
    "clinic_ui.api.encounters.billing_preview_for_appointment",
    "clinic_ui.api.encounters.charge_detail_for_appointment",
    "clinic_ui.api.encounters.save_linked",
    "clinic_ui.api.encounters.complete_linked",
    "clinic_ui.api.encounters.linked_status",
    "clinic_ui.api.lab_reports.list_for_appointment",
    "clinic_ui.api.lab_reports.list_for_encounter",
    "clinic_ui.api.lab_reports.upload",
    "clinic_ui.api.reception_checkin.eligibility",
    "clinic_ui.api.reception_checkin.submit",
    "clinic_ui.api.reception_appointment_changes.options",
    "clinic_ui.api.reception_appointment_changes.availability",
    "clinic_ui.api.reception_appointment_changes.reschedule",
    "clinic_ui.api.reception_appointment_changes.cancel",
    "clinic_ui.api.appointments_cancel_write.cancel",
    "clinic_ui.api.appointments_cancel_write.no_show",
    "clinic_ui.api.encounters_write.save_draft",
    "clinic_ui.api.encounters_write.complete",
    "clinic_ui.api.encounters_write.amend",
    "clinic_ui.api.encounters_write.ack",
    "clinic_ui.api.procedures_write.create",
    "clinic_ui.api.procedures_write.complete",
    "clinic_ui.api.procedures_write.view",
    "clinic_ui.api.procedures_write.by_service_request",
    "clinic_ui.api.admin_write.create_user",
    "clinic_ui.api.admin_write.edit_master",
    "clinic_ui.api.admin_write.ack",
    "clinic_ui.api.owner_staff.list_staff",
    "clinic_ui.api.owner_staff.role_options",
    "clinic_ui.api.owner_staff.update_roles",
    "clinic_ui.api.owner_staff.create_options",
    "clinic_ui.api.owner_staff.create_staff",
    "clinic_ui.api.owner_staff.cashier_create_options",
    "clinic_ui.api.owner_staff.create_cashier",
    "clinic_ui.api.owner_staff.role_assignment_options",
    "clinic_ui.api.owner_staff.confirm_role_assignment",
    "clinic_ui.api.owner_staff.reconcile_role_assignment",
    "clinic_ui.api.owner_staff.close_unused_role_assignment",
    "clinic_ui.api.owner_staff.activation_options",
    "clinic_ui.api.owner_staff.activation_status",
    "clinic_ui.api.owner_staff.update_activation",
    "clinic_ui.api.active_doctor_hours.search",
    "clinic_ui.api.active_doctor_hours.detail",
    "clinic_ui.api.active_doctor_hours.add_slot",
    "clinic_ui.api.owner_doctor_hours.lookup",
    "clinic_ui.api.owner_doctor_hours.stage",
    "clinic_ui.api.doctor_hours.get",
    "clinic_ui.api.owner_doctor_profile.lookup",
    "clinic_ui.api.owner_doctor_profile.create",
    "clinic_ui.api.owner_doctor_finish.options",
    "clinic_ui.api.owner_doctor_finish.reuse_options",
    "clinic_ui.api.owner_doctor_finish.reuse_review",
    "clinic_ui.api.owner_doctor_finish.finish",
    "clinic_ui.api.owner_doctor_invitation.status",
    "clinic_ui.api.owner_doctor_invitation.send",
    "clinic_ui.api.stock_write.receive",
    "clinic_ui.api.stock_write.transfer",
    "clinic_ui.api.stock_write.adjust",
    "clinic_ui.api.stock_write.ack",
    "clinic_ui.api.purchase_write.save_po_draft",
    "clinic_ui.api.purchase_write.submit_po",
    "clinic_ui.api.purchase_write.receive",
    "clinic_ui.api.purchase_write.ack",
    "clinic_ui.api.purchase_write.view",
    "clinic_ui.api.purchase_write.drafts",
    "clinic_ui.api.finance_write.save_invoice_draft",
    "clinic_ui.api.finance_write.submit_invoice",
    "clinic_ui.api.finance_write.receive_payment",
    "clinic_ui.api.finance_write.ack",
    "clinic_ui.api.finance_write.view",
    "clinic_ui.api.finance_write.invoices",
    "clinic_ui.api.cashier_appointment_billing.queue",
    "clinic_ui.api.cashier_appointment_billing.review",
    "clinic_ui.api.cashier_appointment_billing.source_review",
    "clinic_ui.api.cashier_appointment_billing.posted",
    "clinic_ui.api.cashier_billing_handoff.publish",
    "clinic_ui.api.cashier_billing_handoff.read",
    "clinic_ui.api.cashier_billing_handoff.estimate",
    "clinic_ui.api.cashier_billing_handoff.preview",
    "clinic_ui.api.cashier_billing_handoff.issue",
    "clinic_ui.api.cashier_billing_handoff.issue_status",
    "clinic_ui.api.cashier_billing_handoff.queue",
    "clinic_ui.api.dispensing.review_release",
    "clinic_ui.api.dispensing.confirm_release",
    "clinic_ui.api.dispensing.release_status",
    "clinic_ui.api.dispensing.shared_history",
    "clinic_ui.api.dispensing.review_authorization",
    "clinic_ui.api.dispensing.confirm_authorization",
    "clinic_ui.api.dispensing.authorized_orders",
    "clinic_ui.api.dispensing.review_order",
    "clinic_ui.api.dispensing.review_preparation",
    "clinic_ui.api.dispensing.review_pick",
    "clinic_ui.api.dispensing.confirm_pick",
    "clinic_ui.api.dispensing.review_pick_recovery",
    "clinic_ui.api.dispensing.confirm_pick_recovery",
    "clinic_ui.api.dispensing.review_handover",
    "clinic_ui.api.dispensing.confirm_handover",
    "clinic_ui.api.dispensing.handover_status",
    "clinic_ui.api.patients.view",
    "clinic_ui.api.patients.genders",
    "clinic_ui.api.patients.create",
    "clinic_ui.api.patients.update",
    "clinic_ui.api.patients.register",
    "clinic_ui.api.patients.registration_status",
    "clinic_ui.api.patients.registration_genders",
}

EXPECTED_METHODS = {
    "clinic_ui.api.clinical_master_forms.practitioner": ["POST"],
    "clinic_ui.api.clinical_master_forms.save_practitioner": ["POST"],
    "clinic_ui.api.clinical_master_forms.create_lab": ["POST"],
    "clinic_ui.api.clinical_master_forms.search_procedure_items": ["POST"],
    "clinic_ui.api.clinical_master_forms.search_procedure_groups": ["POST"],
    "clinic_ui.api.clinical_master_forms.create_procedure_template": ["POST"],
    "clinic_ui.api.clinical_master_forms.search_labs": ["POST"],
    "clinic_ui.api.clinical_master_forms.lab_details": ["POST"],
    "clinic_ui.api.clinical_master_forms.list_note_types": ["POST"],
    "clinic_ui.api.clinical_master_forms.create_note_type": ["POST"],
    "clinic_ui.api.certificate_formats.list_formats": ["POST"],
    "clinic_ui.api.certificate_formats.create_format": ["POST"],
    "clinic_ui.api.print_layouts.list_layouts": ["POST"],
    "clinic_ui.api.print_layouts.load_layout": ["POST"],
    "clinic_ui.api.print_layouts.load_applied_layout": ["POST"],
    "clinic_ui.api.print_layouts.preview_pdf": ["POST"],
    "clinic_ui.api.print_layouts.create_layout": ["POST"],
    "clinic_ui.api.print_layouts.save_draft": ["POST"],
    "clinic_ui.api.print_layouts.apply_draft": ["POST"],
    "clinic_ui.api.print_layouts.publish_layout": ["POST"],
    "clinic_ui.api.print_layouts.disable_layout": ["POST"],
    "clinic_ui.api.certificate_access.share_format": ["POST"],
    "clinic_ui.api.certificate_access.create_cashier_group": ["POST"],
    "clinic_ui.api.doctor_certificates.options": ["POST"],
    "clinic_ui.api.doctor_certificates.preview": ["POST"],
    "clinic_ui.api.doctor_certificates.issue": ["POST"],
    "clinic_ui.api.certificate_queue.list_queue": ["POST"],
    "clinic_ui.api.certificate_queue.open_pdf": ["POST"],
    "clinic_ui.api.purchase_order_actions.form": ["GET"],
    "clinic_ui.api.purchase_order_actions.save": ["POST"],
    "clinic_ui.api.purchase_order_actions.submit": ["POST"],
    "clinic_ui.api.po_receipts.preview": ["POST"],
    "clinic_ui.api.po_receipts.save": ["POST"],
    "clinic_ui.api.po_receipts.status": ["POST"],
    "clinic_ui.api.po_receipts.submit": ["POST"],
    "clinic_ui.api.supplier_invoices.preview": ["POST"],
    "clinic_ui.api.supplier_invoices.save": ["POST"],
    "clinic_ui.api.supplier_invoices.status": ["POST"],
    "clinic_ui.api.supplier_settlement.detail": ["POST"],
    "clinic_ui.api.supplier_settlement.submit_invoice": ["POST"],
    "clinic_ui.api.supplier_settlement.methods": ["POST"],
    "clinic_ui.api.supplier_settlement.pay": ["POST"],
    "clinic_ui.api.supplier_settlement.payment_status": ["POST"],
    "clinic_ui.api.manager_appointments.report": ["GET"],
    "clinic_ui.api.manager_finance.report": ["GET"],
    "clinic_ui.api.manager_finance.preview": ["GET"],
    "clinic_ui.api.manager_finance.publish": ["POST"],
    "clinic_ui.api.manager_payables.report": ["GET"],
    "clinic_ui.api.payment_evidence.attach": ["POST"],
    "clinic_ui.api.payment_settings.options": ["POST"],
    "clinic_ui.api.payment_settings.save": ["POST"],
    "clinic_ui.api.payment_settings.save_transfer_setup": ["POST"],
    "clinic_ui.api.payment_settings.transfer_options": ["POST"],
    "clinic_ui.api.payment_settings.transfer_setup": ["POST"],
    "clinic_ui.api.payment_receipt.print_receipt": ["GET"],
    "clinic_ui.api.payment_receipt.history": ["POST"],
    "clinic_ui.api.payable_invoice.search": ["POST"],
    "clinic_ui.api.native_invoice.preview": ["POST"],
    "clinic_ui.api.inventory.product_setup_options": ["GET"],
    "clinic_ui.api.inventory.create_product": ["POST"],
    "clinic_ui.api.inventory.product_detail": ["POST"],
    "clinic_ui.api.inventory.update_product": ["POST"],
    "clinic_ui.api.inventory.stock_item_setup_options": ["POST"],
    "clinic_ui.api.inventory.create_stock_item": ["POST"],
    "clinic_ui.api.inventory.stock_item_setup_status": ["POST"],
    "clinic_ui.api.inventory.stock_item_price_options": ["POST"],
    "clinic_ui.api.inventory.create_stock_item_price": ["POST"],
    "clinic_ui.api.inventory.stock_item_price_status": ["POST"],
    "clinic_ui.api.purchase_receipts.options": ["POST"],
    "clinic_ui.api.purchase_receipts.list_receipts": ["POST"],
    "clinic_ui.api.purchase_receipts.receipt_detail": ["POST"],
    "clinic_ui.api.purchase_receipts.create_draft": ["POST"],
    "clinic_ui.api.purchase_receipts.create_supplier": ["POST"],
    "clinic_ui.api.purchase_receipts.search_suppliers": ["POST"],
    "clinic_ui.api.purchase_receipts.status": ["POST"],
    "clinic_ui.api.purchase_receipts.submit": ["POST"],
    "clinic_ui.api.purchase_receipts.lot_options": ["POST"],
    "clinic_ui.api.purchase_receipts.save_lot_draft": ["POST"],
    "clinic_ui.api.purchase_receipts.lot_status": ["POST"],
    "clinic_ui.api.purchase_receipts.submit_lot_draft": ["POST"],
    "clinic_ui.api.purchase_receipts.save_delivery_draft": ["POST"],
    "clinic_ui.api.purchase_receipts.delivery_status": ["POST"],
    "clinic_ui.api.purchase_receipts.submit_delivery_draft": ["POST"],
    "clinic_ui.api.receipt_batch_master.lots": ["POST"],
    "clinic_ui.api.receipt_batch_master.lot_detail": ["POST"],
    "clinic_ui.api.receipt_batch_master.create_lot": ["POST"],
    "clinic_ui.api.receipt_batch_master.delete_lot": ["POST"],
    "clinic_ui.api.session.bootstrap": ["GET"],
    "clinic_ui.api.directory.synthetic_patients": ["GET"],
    "clinic_ui.api.directory.search_patients": ["POST"],
    "clinic_ui.api.appointments.synthetic_appointments": ["GET"],
    "clinic_ui.api.appointments.calendar": ["GET"],
    "clinic_ui.api.appointments.view": ["GET"],
    "clinic_ui.api.appointments.book": ["POST"],
    "clinic_ui.api.appointments.reschedule": ["POST"],
    "clinic_ui.api.appointments.checkin": ["POST"],
    "clinic_ui.api.encounters.create_draft": ["POST"],
    "clinic_ui.api.encounters.list_for_patient": ["GET"],
    "clinic_ui.api.encounters.view": ["GET"],
    "clinic_ui.api.encounters.history_photo_appointment": ["POST"],
    "clinic_ui.api.encounters.history_notes": ["POST"],
    "clinic_ui.api.encounters.open_for_appointment": ["GET"],
    "clinic_ui.api.encounters.prescription_choices": ["GET"],
    "clinic_ui.api.encounters.procedure_choices": ["GET"],
    "clinic_ui.api.encounters.lab_choices": ["GET"],
    "clinic_ui.api.encounters.open_billing_for_appointment": ["GET"],
    "clinic_ui.api.encounters.billing_preview_for_appointment": ["GET"],
    "clinic_ui.api.encounters.charge_detail_for_appointment": ["GET"],
    "clinic_ui.api.encounters.save_linked": ["POST"],
    "clinic_ui.api.encounters.complete_linked": ["POST"],
    "clinic_ui.api.encounters.linked_status": ["GET"],
    "clinic_ui.api.lab_reports.list_for_appointment": ["GET"],
    "clinic_ui.api.lab_reports.list_for_encounter": ["GET"],
    "clinic_ui.api.lab_reports.upload": ["POST"],
    "clinic_ui.api.reception_checkin.eligibility": ["GET"],
    "clinic_ui.api.reception_checkin.submit": ["POST"],
    "clinic_ui.api.reception_appointment_changes.options": ["POST"],
    "clinic_ui.api.reception_appointment_changes.availability": ["POST"],
    "clinic_ui.api.reception_appointment_changes.reschedule": ["POST"],
    "clinic_ui.api.reception_appointment_changes.cancel": ["POST"],
    "clinic_ui.api.appointments_cancel_write.cancel": ["POST"],
    "clinic_ui.api.appointments_cancel_write.no_show": ["POST"],
    "clinic_ui.api.encounters_write.save_draft": ["POST"],
    "clinic_ui.api.encounters_write.complete": ["POST"],
    "clinic_ui.api.encounters_write.amend": ["POST"],
    "clinic_ui.api.encounters_write.ack": ["POST"],
    "clinic_ui.api.procedures_write.create": ["POST"],
    "clinic_ui.api.procedures_write.complete": ["POST"],
    "clinic_ui.api.procedures_write.view": ["GET"],
    "clinic_ui.api.procedures_write.by_service_request": ["GET"],
    "clinic_ui.api.admin_write.create_user": ["POST"],
    "clinic_ui.api.admin_write.edit_master": ["POST"],
    "clinic_ui.api.admin_write.ack": ["POST"],
    "clinic_ui.api.owner_staff.list_staff": ["GET"],
    "clinic_ui.api.owner_staff.role_options": ["GET"],
    "clinic_ui.api.owner_staff.update_roles": ["POST"],
    "clinic_ui.api.owner_staff.create_options": ["GET"],
    "clinic_ui.api.owner_staff.create_staff": ["POST"],
    "clinic_ui.api.owner_staff.cashier_create_options": ["GET"],
    "clinic_ui.api.owner_staff.create_cashier": ["POST"],
    "clinic_ui.api.owner_staff.role_assignment_options": ["POST"],
    "clinic_ui.api.owner_staff.confirm_role_assignment": ["POST"],
    "clinic_ui.api.owner_staff.reconcile_role_assignment": ["GET"],
    "clinic_ui.api.owner_staff.close_unused_role_assignment": ["POST"],
    "clinic_ui.api.owner_staff.activation_options": ["GET"],
    "clinic_ui.api.owner_staff.activation_status": ["GET"],
    "clinic_ui.api.owner_staff.update_activation": ["POST"],
    "clinic_ui.api.active_doctor_hours.search": ["POST"],
    "clinic_ui.api.active_doctor_hours.detail": ["POST"],
    "clinic_ui.api.active_doctor_hours.add_slot": ["POST"],
    "clinic_ui.api.owner_doctor_hours.lookup": ["GET"],
    "clinic_ui.api.owner_doctor_hours.stage": ["POST"],
    "clinic_ui.api.doctor_hours.get": ["GET"],
    "clinic_ui.api.owner_doctor_profile.lookup": ["GET"],
    "clinic_ui.api.owner_doctor_profile.create": ["POST"],
    "clinic_ui.api.owner_doctor_finish.options": ["GET"],
    "clinic_ui.api.owner_doctor_finish.reuse_options": ["GET"],
    "clinic_ui.api.owner_doctor_finish.reuse_review": ["GET"],
    "clinic_ui.api.owner_doctor_finish.finish": ["POST"],
    "clinic_ui.api.owner_doctor_invitation.status": ["GET"],
    "clinic_ui.api.owner_doctor_invitation.send": ["POST"],
    "clinic_ui.api.stock_write.receive": ["POST"],
    "clinic_ui.api.stock_write.transfer": ["POST"],
    "clinic_ui.api.stock_write.adjust": ["POST"],
    "clinic_ui.api.stock_write.ack": ["POST"],
    "clinic_ui.api.purchase_write.save_po_draft": ["POST"],
    "clinic_ui.api.purchase_write.submit_po": ["POST"],
    "clinic_ui.api.purchase_write.receive": ["POST"],
    "clinic_ui.api.purchase_write.ack": ["POST"],
    "clinic_ui.api.purchase_write.view": ["GET"],
    "clinic_ui.api.purchase_write.drafts": ["GET"],
    "clinic_ui.api.finance_write.save_invoice_draft": ["POST"],
    "clinic_ui.api.finance_write.submit_invoice": ["POST"],
    "clinic_ui.api.finance_write.receive_payment": ["POST"],
    "clinic_ui.api.finance_write.ack": ["POST"],
    "clinic_ui.api.finance_write.view": ["GET"],
    "clinic_ui.api.finance_write.invoices": ["GET"],
    "clinic_ui.api.cashier_appointment_billing.queue": ["GET"],
    "clinic_ui.api.cashier_appointment_billing.review": ["POST"],
    "clinic_ui.api.cashier_appointment_billing.source_review": ["POST"],
    "clinic_ui.api.cashier_appointment_billing.posted": ["GET"],
    "clinic_ui.api.cashier_billing_handoff.publish": ["POST"],
    "clinic_ui.api.cashier_billing_handoff.read": ["POST"],
    "clinic_ui.api.cashier_billing_handoff.estimate": ["POST"],
    "clinic_ui.api.cashier_billing_handoff.preview": ["POST"],
    "clinic_ui.api.cashier_billing_handoff.issue": ["POST"],
    "clinic_ui.api.cashier_billing_handoff.issue_status": ["POST"],
    "clinic_ui.api.cashier_billing_handoff.queue": ["POST"],
    "clinic_ui.api.dispensing.review_release": ["POST"],
    "clinic_ui.api.dispensing.confirm_release": ["POST"],
    "clinic_ui.api.dispensing.release_status": ["POST"],
    "clinic_ui.api.dispensing.shared_history": ["POST"],
    "clinic_ui.api.dispensing.review_authorization": ["POST"],
    "clinic_ui.api.dispensing.confirm_authorization": ["POST"],
    "clinic_ui.api.dispensing.authorized_orders": ["POST"],
    "clinic_ui.api.dispensing.review_order": ["POST"],
    "clinic_ui.api.dispensing.review_preparation": ["POST"],
    "clinic_ui.api.dispensing.review_pick": ["POST"],
    "clinic_ui.api.dispensing.confirm_pick": ["POST"],
    "clinic_ui.api.dispensing.review_pick_recovery": ["POST"],
    "clinic_ui.api.dispensing.confirm_pick_recovery": ["POST"],
    "clinic_ui.api.dispensing.review_handover": ["POST"],
    "clinic_ui.api.dispensing.confirm_handover": ["POST"],
    "clinic_ui.api.dispensing.handover_status": ["POST"],
    "clinic_ui.api.patients.view": ["GET"],
    "clinic_ui.api.patients.genders": ["GET"],
    "clinic_ui.api.patients.create": ["POST"],
    "clinic_ui.api.patients.update": ["POST"],
    "clinic_ui.api.patients.register": ["POST"],
    "clinic_ui.api.patients.registration_status": ["POST"],
    "clinic_ui.api.patients.registration_genders": ["GET"],
}

# Guest dispatch exists only so an anonymous/expired caller receives an explicit
# 401 and can reach sign-in. The directory and patient view endpoints stay
# non-guest.
EXPECTED_GUEST_ENDPOINTS = {"clinic_ui.api.session.bootstrap"}


def module_name(path):
    relative = path.relative_to(APP_ROOT).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def whitelisted_functions(tree, path):
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for decorator in node.decorator_list:
            call = decorator if isinstance(decorator, ast.Call) else None
            target = call.func if call else decorator
            name = target.attr if isinstance(target, ast.Attribute) else None
            if name != "whitelist":
                continue
            methods = None
            allow_guest = None
            if call is not None:
                for keyword in call.keywords:
                    if keyword.arg == "methods":
                        methods = ast.literal_eval(keyword.value)
                    if keyword.arg == "allow_guest":
                        allow_guest = ast.literal_eval(keyword.value)
            found.append(
                {
                    "name": f"{module_name(path)}.{node.name}",
                    "methods": methods,
                    "allow_guest": allow_guest,
                }
            )
    return found


def app_whitelists():
    found = []
    for path in sorted(PACKAGE_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        found.extend(whitelisted_functions(tree, path))
    return found


class WhitelistSurfaceTests(unittest.TestCase):
    def test_exact_endpoint_set(self):
        found = app_whitelists()
        self.assertEqual({entry["name"] for entry in found}, EXPECTED_ENDPOINTS)

    def test_endpoint_methods_are_exact(self):
        for entry in app_whitelists():
            with self.subTest(endpoint=entry["name"]):
                self.assertEqual(entry["methods"], EXPECTED_METHODS[entry["name"]])

    def test_cashier_posted_get_accepts_only_the_selected_invoice(self):
        path = PACKAGE_ROOT / "api" / "cashier_appointment_billing.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        routes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "posted"]
        self.assertEqual(len(routes), 1)
        expected = ast.parse("def posted(invoice_id=None): pass").body[0]
        self.assertEqual(ast.dump(routes[0].args), ast.dump(expected.args))
        entry = next(entry for entry in whitelisted_functions(tree, path) if entry["name"].endswith(".posted"))
        self.assertEqual(entry["methods"], ["GET"])
        self.assertIsNot(entry["allow_guest"], True)

    def test_only_bootstrap_dispatches_guests(self):
        guests = {
            entry["name"]
            for entry in app_whitelists()
            if entry["allow_guest"] is True
        }
        self.assertEqual(guests, EXPECTED_GUEST_ENDPOINTS)

    def test_linked_status_uses_authenticated_frappe_get_signature(self):
        path = PACKAGE_ROOT / "api" / "encounters.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        routes = [node for node in tree.body
                  if isinstance(node, ast.FunctionDef) and node.name == "linked_status"]
        self.assertEqual(len(routes), 1)
        route = routes[0]
        expected = ast.parse("def linked_status(appointment_ref=None, encounter_id=None): pass").body[0]
        self.assertEqual(ast.dump(route.args), ast.dump(expected.args))
        self.assertTrue(any(
            isinstance(decorator, ast.Call) and ast.unparse(decorator.func) == "frappe.whitelist"
            for decorator in route.decorator_list
        ))
        entry = next(entry for entry in whitelisted_functions(tree, path)
                     if entry["name"] == "clinic_ui.api.encounters.linked_status")
        self.assertTrue(entry["allow_guest"] is None or entry["allow_guest"] is False)

    def test_directory_stays_non_guest(self):
        for entry in app_whitelists():
            if entry["name"] == "clinic_ui.api.directory.synthetic_patients":
                self.assertIn(entry["allow_guest"], (None, False))

    def test_patient_read_and_write_endpoints_stay_non_guest(self):
        for entry in app_whitelists():
            if entry["name"].startswith("clinic_ui.api.patients."):
                self.assertIn(entry["allow_guest"], (None, False))

    def test_guest_dispatch_is_declared_in_one_module(self):
        modules = [
            path.relative_to(PACKAGE_ROOT / "api").as_posix()
            for path in sorted((PACKAGE_ROOT / "api").rglob("*.py"))
            if "allow_guest=True" in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(modules, ["session.py"])

    def test_mutation_helpers_are_confined_to_runtime_adapter(self):
        adapter = PACKAGE_ROOT / "runtime" / "frappe_gateway.py"
        lab_role_setup = PACKAGE_ROOT / "setup_external_lab_roles.py"
        receipt_adapter = PACKAGE_ROOT / "runtime" / "purchase_receipts.py"
        dispensing_adapter = PACKAGE_ROOT / "runtime" / "dispensing_authorization.py"
        recovery_adapter = PACKAGE_ROOT / "runtime" / "dispensing_pick_recovery.py"
        payment_settings_adapter = PACKAGE_ROOT / "runtime" / "payment_settings.py"
        visit_issue_adapter = PACKAGE_ROOT / "runtime" / "cashier_visit_issue.py"
        delivery_adapter = PACKAGE_ROOT / "runtime" / "dispensing_delivery.py"
        finance_adapter = PACKAGE_ROOT / "runtime" / "finance_publication.py"
        certificate_adapter = PACKAGE_ROOT / "runtime" / "certificate_formats.py"
        print_layout_adapter = PACKAGE_ROOT / "runtime" / "print_layouts.py"
        certificate_access_adapter = PACKAGE_ROOT / "runtime" / "certificate_access.py"
        certificate_issue_adapter = PACKAGE_ROOT / "runtime" / "certificate_issue.py"
        certificate_release_adapter = PACKAGE_ROOT / "runtime" / "certificate_release.py"
        active_doctor_hours_adapter = PACKAGE_ROOT / "runtime" / "active_doctor_hours.py"
        procedure_template_adapter = PACKAGE_ROOT / "runtime" / "procedure_template_setup.py"
        reception_actions_adapter = PACKAGE_ROOT / "runtime" / "reception_appointment_actions.py"
        staff_activation_adapter = PACKAGE_ROOT / "runtime" / "staff_activation.py"
        for path in sorted(PACKAGE_ROOT.rglob("*.py")):
            tree = _tree_without_docstrings(path)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                for keyword in node.keywords:
                    if keyword.arg in ("ignore_permissions", "ignore_csrf"):
                        self.fail(f"{path}: forbidden keyword {keyword.arg}")
                if path == adapter:
                    continue
                func = node.func
                if isinstance(func, ast.Attribute):
                    if (
                        func.attr in ("set_value", "delete")
                        and isinstance(func.value, ast.Attribute)
                        and func.value.attr == "db"
                    ):
                        self.fail(f"{path}: forbidden mutation call frappe.db.{func.attr}")
                    if func.attr in ("insert", "save", "submit", "cancel", "delete"):
                        if path == lab_role_setup and ast.unparse(node) == "role.insert()":
                            continue
                        if (path == reception_actions_adapter and ast.unparse(node) == "doc.save()"):
                            continue
                        if (path == staff_activation_adapter and ast.unparse(node) == "doc.save()"
                                and not node.args and not node.keywords):
                            continue
                        if (path == recovery_adapter and ast.unparse(func) in ("pick.cancel", "pick.delete")
                                and not node.args and not node.keywords):
                            continue
                        if path == finance_adapter and ast.unparse(node) == "doc.insert(set_name=name)":
                            continue
                        if (path in (certificate_adapter, certificate_access_adapter, print_layout_adapter)
                                and ast.unparse(node) == "doc.insert()"):
                            continue
                        if path == print_layout_adapter and ast.unparse(node) == "publication.save()":
                            continue
                        if path == certificate_issue_adapter and ast.unparse(node) == "doc.insert(set_name=number)":
                            continue
                        if path == certificate_release_adapter and ast.unparse(node) == "doc.insert(set_name=file_id)":
                            continue
                        if (path == delivery_adapter and ast.unparse(func) in ("note.insert", "inserted.submit")
                                and not node.args and not node.keywords):
                            continue
                        if (path == visit_issue_adapter and ast.unparse(func) in ("invoice.insert", "invoice.submit")
                                and not node.args and not node.keywords):
                            continue
                        if (path == receipt_adapter and ast.unparse(func) in (
                                "doc.insert", "doc.save", "doc.submit", "bundle.save")
                                and not node.args and not node.keywords):
                            continue
                        if (path == dispensing_adapter and ast.unparse(func) == "request.save"
                                and not node.args and not node.keywords):
                            continue
                        if (path == payment_settings_adapter and ast.unparse(func) in (
                                "account.insert", "doc.save", "native.insert", "destination.save")
                                and not node.args and not node.keywords):
                            continue
                        if (path == procedure_template_adapter and ast.unparse(func) == "template.insert"
                                and not node.args and not node.keywords):
                            continue
                        if (path == active_doctor_hours_adapter and ast.unparse(func) == "schedule.save"
                                and not node.args and not node.keywords):
                            continue
                        self.fail(f"{path}: forbidden mutation call .{func.attr}")
                    if path in (
                        certificate_adapter, certificate_access_adapter, certificate_issue_adapter,
                        certificate_release_adapter,
                        print_layout_adapter,
                        recovery_adapter,
                        reception_actions_adapter,
                    ) and func.attr in ("sql", "commit"):
                        self.fail(f"{path}: forbidden raw SQL or commit")
                    if path in (certificate_access_adapter, certificate_release_adapter) and func.attr == "add_docshare":
                        self.assertFalse({arg.arg for arg in node.keywords} & {None, "flags"})
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr == "new_doc"
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "frappe"
                ):
                    if (path == receipt_adapter and len(node.args) == 1 and not node.keywords
                            and isinstance(node.args[0], ast.Constant) and node.args[0].value == "Supplier"):
                        continue
                    if path == print_layout_adapter and ast.unparse(node) == "frappe.new_doc('Print Format')":
                        continue
                    if path == lab_role_setup and ast.unparse(node) == "frappe.new_doc('Role')":
                        continue
                    self.fail(f"{path}: forbidden frappe.new_doc")

    def test_adapter_never_bypasses_permissions_or_csrf(self):
        adapter = PACKAGE_ROOT / "runtime" / "frappe_gateway.py"
        tree = _tree_without_docstrings(adapter)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg in ("ignore_permissions", "ignore_csrf"):
                    self.fail(f"adapter: forbidden keyword {keyword.arg}")


def _tree_without_docstrings(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            continue
        if (
            node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        ):
            node.body.pop(0)
    return tree


class ImportSafetyTests(unittest.TestCase):
    def test_core_and_endpoints_import_without_frappe(self):
        # Imported by the rest of this suite; assert the module really is absent
        # so the framework-independent claim is not accidentally satisfied by an
        # installed Frappe.
        import importlib.util

        self.assertIsNone(importlib.util.find_spec("frappe"))

    def test_policy_and_endpoint_layers_do_not_import_frappe(self):
        # Only ``clinic_ui.runtime.frappe_gateway`` may touch the framework.
        for directory in ("core", "endpoints"):
            for path in sorted((PACKAGE_ROOT / directory).rglob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                imported = set()
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        imported.update(alias.name for alias in node.names)
                    elif isinstance(node, ast.ImportFrom):
                        imported.add(node.module or "")
                with self.subTest(module=module_name(path)):
                    self.assertFalse(
                        [name for name in imported if name.split(".")[0] == "frappe"]
                    )


if __name__ == "__main__":
    unittest.main()

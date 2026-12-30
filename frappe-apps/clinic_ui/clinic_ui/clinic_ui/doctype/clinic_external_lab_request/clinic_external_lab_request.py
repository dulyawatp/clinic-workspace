import frappe
from frappe.model.document import Document


class ClinicExternalLabRequest(Document):
    def validate(self) -> None:
        previous = self.get_doc_before_save()
        if previous is not None and self.service_request != previous.service_request:
            frappe.throw("Service Request cannot be changed.")

        order = _read_exact("Service Request", self.service_request)
        if (
            order.docstatus != 1
            or order.template_dt != "Lab Test Template"
            or not order.template_dn
            or order.status != "active-Request Status"
            or order.source_doc != "Patient Encounter"
            or order.order_group_doctype != "Patient Encounter"
            or not order.order_group
            or not order.patient
            or not order.company
            or not order.practitioner
            or order.practitioner != self.practitioner
        ):
            frappe.throw("External lab request requires a submitted active lab order with matching practitioner.")

        if previous is not None and (
            self.workflow_state != "Reviewed" or previous.workflow_state == "Reviewed"
        ):
            return

        actor = frappe.session.user
        if "Clinic External Lab Doctor" not in frappe.get_roles(actor):
            frappe.throw("Only the assigned external lab doctor may create or review.", frappe.PermissionError)
        practitioner = _read_exact("Healthcare Practitioner", order.practitioner)
        if practitioner.status != "Active" or practitioner.user_id != actor:
            frappe.throw("Only the assigned active practitioner may create or review.")

        encounter = _read_exact("Patient Encounter", order.order_group)
        order_rows = [
            row for row in encounter.lab_test_prescription if row.service_request == order.name
        ]
        if (
            encounter.docstatus != 1
            or not encounter.appointment
            or encounter.patient != order.patient
            or encounter.company != order.company
            or encounter.practitioner != order.practitioner
            or len(order_rows) != 1
            or order_rows[0].lab_test_code != order.template_dn
        ):
            frappe.throw("Lab order does not match exactly one prescription on its submitted encounter.")


def _read_exact(doctype, name):
    if not name:
        frappe.throw(f"{doctype} link is required.")
    doc = frappe.get_doc(doctype, name)
    doc.check_permission("read")
    if doc.name != name:
        frappe.throw(f"{doctype} link must match the resolved document.")
    return doc
